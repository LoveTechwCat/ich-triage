"""Triage API (plan 2.5). The AI side writes job state to PostgreSQL; this service serves it to the viewer.

It carries UIDs and accession numbers only, never patient names or IDs: the viewer gets those from the PACS.
"""
import asyncio
import contextlib
import json
import logging
import time
from datetime import datetime

import psycopg
from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .models import Finding, Health, Metrics, Reason, ReviewRequest, State, StudyResult
from .store import CHANNEL, Store

log = logging.getLogger(__name__)
UID = r"^[0-9.]{1,64}$"


class Broadcaster:
    """Turns notifications on channel ai_events into StudyResult events for every open event stream."""

    def __init__(self, database_url, store):
        self.database_url = database_url
        self.store = store
        self.queues = set()

    def subscribe(self):
        queue = asyncio.Queue(maxsize=1000)
        self.queues.add(queue)
        return queue

    def unsubscribe(self, queue):
        self.queues.discard(queue)

    async def run(self):
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(self.database_url, autocommit=True) as conn:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    async for note in conn.notifies():
                        message = json.loads(note.payload)
                        result = await self.store.study(message["study"])
                        if result is not None:
                            self.publish(message["event"], result.model_dump_json())
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("event listener: error, reconnecting in 2 s")
                await asyncio.sleep(2)

    def publish(self, event, data):
        for queue in list(self.queues):
            try:
                queue.put_nowait((event, data))
            except asyncio.QueueFull:
                log.warning("event stream too slow, event dropped")


def sse(event, data):
    return f"event: {event}\ndata: {data}\n\n"


def create_app(database_url, heartbeat_seconds=15.0, worker_stale_seconds=30.0, critical_min_ml=30.0,
               critical_subtypes=("EDH",)):
    pool = AsyncConnectionPool(database_url, open=False, min_size=1, max_size=10,
                               kwargs={"autocommit": True, "row_factory": dict_row})
    store = Store(pool, worker_stale_seconds, critical_min_ml, critical_subtypes)
    broadcaster = Broadcaster(database_url, store)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        await pool.open(wait=False)
        listener = asyncio.create_task(broadcaster.run())
        yield
        listener.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listener
        await pool.close()

    app = FastAPI(title="ICH Triage API", version="1.0.0", lifespan=lifespan, description=(
        "AI state for the radiologist's worklist (implementation plan, section 2.5). A PACS study with no record "
        "here was never received by the AI. FAILED and SKIPPED mean no AI result, never a negative study."))

    @app.get("/api/v1/health", response_model=Health, responses={503: {"model": Health}})
    async def health():
        body = await store.health()
        return JSONResponse(body.model_dump(), status_code=503 if body.status == "down" else 200)

    @app.get("/api/v1/studies", response_model=list[StudyResult])
    async def studies(since: datetime | None = Query(None, description="Only studies whose AI record or review "
                                                                       "changed at or after this time"),
                      limit: int = Query(100, ge=1, le=500)):
        """Studies the AI received, newest first."""
        return await store.studies(since, limit)

    @app.get("/api/v1/studies/{studyUid}", response_model=StudyResult,
             responses={404: {"description": "The AI never received this study"}})
    async def study(studyUid: str = Path(pattern=UID)):  # noqa: N803
        result = await store.study(studyUid)
        if result is None:
            raise HTTPException(404, "the AI never received this study")
        return result

    @app.post("/api/v1/studies/{studyUid}/review", response_model=StudyResult,
              responses={404: {"description": "The AI never received this study"},
                         409: {"description": "The study has no AI result to review yet"}})
    async def review(body: ReviewRequest, studyUid: str = Path(pattern=UID)):  # noqa: N803
        """Record the radiologist's decision on the AI result. CORRECTED names the fix SEG series."""
        result = await store.study(studyUid)
        if result is None:
            raise HTTPException(404, "the AI never received this study")
        if result.state != State.DONE:
            raise HTTPException(409, f"the AI result is {result.state.value}, not DONE")
        expected = {Finding.POSITIVE: Reason.NO_HEMORRHAGE, Finding.NEGATIVE: Reason.MISSED_HEMORRHAGE}.get(result.finding)
        if body.reason is not None and body.reason != expected:
            raise HTTPException(409, f"{body.reason.value} does not apply to a {result.finding.value} result")
        return await store.review(studyUid, body)

    @app.get("/api/v1/metrics", response_model=Metrics)
    async def metrics(since: datetime | None = Query(None, description="Only studies the AI received at or after "
                                                                       "this time")):
        """How the system performs in practice: findings, review decisions and their rates, subtypes, latency."""
        return await store.metrics(since)

    @app.get("/api/v1/events", response_class=StreamingResponse, responses={200: {
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
        "description": ("Server-Sent Events. `result`: a StudyResult that just reached DONE. `state`: a StudyResult "
                        f"whose state or review changed. `heartbeat`: the health body, on connect and every "
                        f"{heartbeat_seconds:g} s.")}})
    async def events(request: Request):
        queue = broadcaster.subscribe()

        async def stream():
            try:
                yield sse("heartbeat", (await store.health()).model_dump_json())
                due = time.monotonic() + heartbeat_seconds
                while not await request.is_disconnected():
                    try:
                        event, data = await asyncio.wait_for(queue.get(), max(0.0, due - time.monotonic()))
                    except TimeoutError:
                        event, data = "heartbeat", (await store.health()).model_dump_json()
                        due = time.monotonic() + heartbeat_seconds
                    yield sse(event, data)
            finally:
                broadcaster.unsubscribe(queue)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app

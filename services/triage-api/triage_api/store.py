"""Reads of the job table written by the AI worker, and the review table this API writes."""
import json

from .models import Health, Review, StudyResult

CHANNEL = "ai_events"
# Which job speaks for a study with several series: a positive result first, then work in progress, then the rest.
RANK = {("DONE", "POSITIVE"): 0, ("RUNNING", None): 1, ("QUEUED", None): 1, ("DONE", "NEGATIVE"): 2,
        ("FAILED", None): 3, ("SKIPPED", None): 4}
TERMINAL = {"DONE", "FAILED", "SKIPPED"}


def representative(jobs):
    return min(jobs, key=lambda j: (RANK.get((j["state"], j["finding"]), 5), -j["received_at"].timestamp()))


def study_result(jobs, review):
    job = representative(jobs)
    done = job["state"] == "DONE"
    return StudyResult(
        studyInstanceUid=job["study_instance_uid"],
        seriesInstanceUid=job["series_instance_uid"],
        accessionNumber=job["accession_number"],
        state=job["state"],
        finding=job["finding"] if done else None,
        priority={"POSITIVE": "URGENT", "NEGATIVE": "ROUTINE"}.get(job["finding"]) if done else None,
        totalVolumeMl=job["total_volume_ml"] if done else None,
        volumesMl=job["volumes_ml"] if done else None,
        modelVersion=job["model_version"] if done else None,
        segSeriesInstanceUid=job["seg_series_instance_uid"] if done else None,
        srSeriesInstanceUid=job["sr_series_instance_uid"] if done else None,
        receivedAt=job["received_at"],
        finishedAt=job["finished_at"] if job["state"] in TERMINAL else None,
        error=job["error"],
        review=Review(decision=review["decision"], reader=review["reader"], at=review["at"],
                      fixSeriesUid=review["fix_series_uid"]) if review else None,
    )


class Store:
    def __init__(self, pool, worker_stale_seconds=30):
        self.pool = pool
        self.worker_stale_seconds = worker_stale_seconds

    async def _results(self, conn, studies):
        if not studies:
            return []
        jobs = await (await conn.execute(
            "SELECT * FROM jobs WHERE kind = 'AI' AND study_instance_uid = ANY(%s)", (studies,))).fetchall()
        reviews = await (await conn.execute(
            """SELECT DISTINCT ON (study_instance_uid) * FROM reviews WHERE study_instance_uid = ANY(%s)
               ORDER BY study_instance_uid, at DESC, id DESC""", (studies,))).fetchall()
        by_study = {}
        for job in jobs:
            by_study.setdefault(job["study_instance_uid"], []).append(job)
        latest = {r["study_instance_uid"]: r for r in reviews}
        return [study_result(by_study[s], latest.get(s)) for s in studies if s in by_study]

    async def studies(self, since, limit):
        async with self.pool.connection() as conn:
            rows = await (await conn.execute(
                """SELECT j.study_instance_uid, max(j.received_at) AS received
                   FROM jobs j WHERE j.kind = 'AI'
                   GROUP BY j.study_instance_uid
                   HAVING %(since)s::timestamptz IS NULL
                       OR greatest(max(j.updated_at), (SELECT max(r.at) FROM reviews r
                                                       WHERE r.study_instance_uid = j.study_instance_uid))
                          >= %(since)s::timestamptz
                   ORDER BY received DESC LIMIT %(limit)s""", {"since": since, "limit": limit})).fetchall()
            return await self._results(conn, [r["study_instance_uid"] for r in rows])

    async def study(self, study_uid):
        async with self.pool.connection() as conn:
            found = await self._results(conn, [study_uid])
            return found[0] if found else None

    async def review(self, study_uid, request):
        async with self.pool.connection() as conn:
            await conn.execute(
                """INSERT INTO reviews (study_instance_uid, decision, reader, fix_series_uid, comment)
                   VALUES (%s, %s, %s, %s, %s)""",
                (study_uid, request.decision.value, request.reader, request.fixSeriesUid, request.comment))
            await conn.execute("SELECT pg_notify(%s, %s)",
                               (CHANNEL, json.dumps({"event": "state", "study": study_uid})))
            return (await self._results(conn, [study_uid]))[0]

    async def health(self):
        try:
            async with self.pool.connection(timeout=5) as conn:
                row = await (await conn.execute(
                    """SELECT bool_or(updated_at > now() - make_interval(secs => %s)) AS worker,
                              (array_agg(inference_up ORDER BY updated_at DESC))[1] AS inference,
                              (array_agg(model_version ORDER BY updated_at DESC))[1] AS version
                       FROM worker_status""", (self.worker_stale_seconds,))).fetchone()
        except Exception:
            return Health(status="down", worker="down", inference="down", modelVersion=None)
        worker = bool(row["worker"])
        inference = worker and bool(row["inference"])
        return Health(status="ok" if inference else "degraded", worker="up" if worker else "down",
                      inference="up" if inference else "down", modelVersion=row["version"] if inference else None)

"""Fake Triage API for building the Slicer worklist before the real one exists (work item A6).

Serves the API of the Clinical + AI Inference plan, section 2.5, from memory. Results are pushed in by hand or by a
test through the /fake endpoints, so a "late mask" or an "AI paused" can be played on demand:

  POST /fake/studies   body: a StudyResult, or part of one with studyInstanceUid; merged into the stored one
  POST /fake/pause     stop the heartbeats (the module should show "AI paused" after 45 s)
  POST /fake/resume

Usage: fake_triage_api.py [--port 8090] [--heartbeat 15] [--seed results.json]
"""
import argparse
import json
import queue
import re
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

STATES = {"QUEUED", "RUNNING", "DONE", "FAILED", "SKIPPED"}
FINDINGS = {"POSITIVE", "NEGATIVE", None}
PRIORITIES = {"CRITICAL", "URGENT", "ROUTINE", None}
REASONS = {"NO_HEMORRHAGE", "MISSED_HEMORRHAGE"}
DECISIONS = {"CONFIRMED", "REJECTED", "CORRECTED"}
STUDY_PATH = re.compile(r"^/api/v1/studies/([0-9.]+)(/review)?$")


class BadRequest(ValueError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def check_result(result: dict) -> dict:
    """Shape check of a StudyResult (plan 2.5). Raises BadRequest with the first problem."""
    if not isinstance(result, dict) or not result.get("studyInstanceUid"):
        raise BadRequest("studyInstanceUid is required")
    if result.get("state") not in STATES:
        raise BadRequest(f"state must be one of {sorted(STATES)}")
    if result.get("finding") not in FINDINGS:
        raise BadRequest("finding must be POSITIVE, NEGATIVE or null")
    if result.get("priority") not in PRIORITIES:
        raise BadRequest("priority must be CRITICAL, URGENT, ROUTINE or null")
    volumes = result.get("volumesMl") or {}
    if not isinstance(volumes, dict) or not all(isinstance(v, (int, float)) for v in volumes.values()):
        raise BadRequest("volumesMl must map short codes to numbers")
    return result


class Store:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.results: dict[str, dict] = {}
        self.listeners: list[queue.Queue] = []
        self.paused = False
        self.model_version = "fake"

    def publish(self, event: str, data: dict) -> None:
        with self.lock:
            listeners = list(self.listeners)
        for listener in listeners:
            listener.put((event, data))

    def upsert(self, part: dict) -> dict:
        uid = part.get("studyInstanceUid") if isinstance(part, dict) else None
        if not uid:
            raise BadRequest("studyInstanceUid is required")
        with self.lock:
            merged = {"state": "QUEUED", "finding": None, "priority": None, "volumesMl": {}, "review": None,
                      "receivedAt": now(), **self.results.get(uid, {}), **part}
            check_result(merged)
            self.results[uid] = merged
        self.publish("result" if merged["state"] == "DONE" else "state", merged)
        return merged

    def review(self, uid: str, body: dict) -> dict:
        if not isinstance(body, dict) or body.get("decision") not in DECISIONS:
            raise BadRequest(f"decision must be one of {sorted(DECISIONS)}")
        if not body.get("reader"):
            raise BadRequest("reader is required")
        if body["decision"] == "CORRECTED" and not body.get("fixSeriesUid"):
            raise BadRequest("fixSeriesUid is required for CORRECTED")
        if (body["decision"] == "REJECTED") != (body.get("reason") in REASONS):
            raise BadRequest("reason (NO_HEMORRHAGE or MISSED_HEMORRHAGE) is required with REJECTED and only then")
        with self.lock:
            if uid not in self.results:
                raise KeyError(uid)
            review = {"decision": body["decision"], "reader": body["reader"], "at": now()}
            if body.get("fixSeriesUid"):
                review["fixSeriesUid"] = body["fixSeriesUid"]
            if body.get("reason"):
                review["reason"] = body["reason"]
            self.results[uid] = {**self.results[uid], "review": review}
            result = self.results[uid]
        self.publish("state", result)
        return result

    def health(self) -> dict:
        up = "down" if self.paused else "up"
        return {"status": "ok", "worker": up, "inference": up, "modelVersion": self.model_version}


class Handler(BaseHTTPRequestHandler):
    store: Store
    heartbeat: float

    def _json(self, status: int, payload) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(length) or b"null")
        except json.JSONDecodeError:
            raise BadRequest("body is not JSON") from None

    def do_GET(self):
        url = urlsplit(self.path)
        store = self.store
        if url.path == "/api/v1/health":
            return self._json(200, store.health())
        if url.path == "/api/v1/studies":
            query = parse_qs(url.query)
            since = (query.get("since") or [""])[0]
            limit = int((query.get("limit") or ["100"])[0])
            with store.lock:
                results = sorted(store.results.values(), key=lambda r: r["receivedAt"], reverse=True)
            return self._json(200, [r for r in results if r["receivedAt"] >= since][:limit])
        if url.path == "/api/v1/events":
            return self._events()
        match = STUDY_PATH.match(url.path)
        if match and not match.group(2):
            with store.lock:
                result = store.results.get(match.group(1))
            return self._json(200, result) if result else self._json(404, {"detail": "the AI never received this study"})
        self._json(404, {"detail": "not found"})

    def do_POST(self):
        store = self.store
        path = urlsplit(self.path).path
        try:
            if path == "/fake/studies":
                body = self._body()
                return self._json(200, [store.upsert(part) for part in body] if isinstance(body, list) else store.upsert(body))
            if path in ("/fake/pause", "/fake/resume"):
                store.paused = path == "/fake/pause"
                return self._json(200, store.health())
            match = STUDY_PATH.match(path)
            if match and match.group(2):
                return self._json(200, store.review(match.group(1), self._body()))
        except BadRequest as error:
            return self._json(400, {"detail": str(error)})
        except KeyError:
            return self._json(404, {"detail": "the AI never received this study"})
        self._json(404, {"detail": "not found"})

    def _events(self):
        listener = queue.Queue()
        with self.store.lock:
            self.store.listeners.append(listener)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            self._send("heartbeat", self.store.health())
            while True:
                try:
                    event, data = listener.get(timeout=self.heartbeat)
                except queue.Empty:
                    if not self.store.paused:
                        self._send("heartbeat", self.store.health())
                    continue
                self._send(event, data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            with self.store.lock:
                self.store.listeners.remove(listener)

    def _send(self, event: str, data: dict) -> None:
        self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
        self.wfile.flush()

    def log_message(self, format, *args):
        pass


def make_server(port: int = 8090, heartbeat: float = 15.0, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    store = Store()
    handler = type("BoundHandler", (Handler,), {"store": store, "heartbeat": heartbeat})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    server.store = store
    return server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--heartbeat", type=float, default=15.0, help="seconds between heartbeats")
    parser.add_argument("--seed", type=Path, help="JSON list of StudyResults to start with")
    args = parser.parse_args(argv)
    server = make_server(args.port, args.heartbeat, args.host)
    if args.seed:
        for result in json.loads(args.seed.read_text(encoding="utf-8")):
            server.store.upsert(result)
    print(f"fake Triage API on http://{args.host}:{server.server_address[1]}/api/v1", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

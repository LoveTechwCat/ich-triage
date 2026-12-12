"""Client of the Triage API (AI results service), plan section 2.5, and the worklist built on it.

Standard library only. The event stream runs in a background thread and only fills a queue; Qt widgets are
updated by the module from the main thread.
"""

from __future__ import annotations

import json
import queue
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from .dicomweb import StudySummary, UrlError, normalize_dicomweb_url

DEFAULT_TIMEOUT_SECONDS = 5.0
HEARTBEAT_TIMEOUT_SECONDS = 45.0
STATES = ("QUEUED", "RUNNING", "DONE", "FAILED", "SKIPPED")
DECISIONS = ("CONFIRMED", "REJECTED", "CORRECTED")
WHAT = "Triage API URL"


class TriageApiError(Exception):
    """The Triage API could not be used. The message is shown to the user."""


@dataclass(frozen=True)
class Review:
    decision: str
    reader: str = ""
    at: str = ""
    fix_series_uid: str = ""
    reason: str = ""


@dataclass(frozen=True)
class StudyResult:
    study_uid: str
    state: str
    finding: str | None = None
    priority: str | None = None
    total_volume_ml: float | None = None
    volumes_ml: dict = field(default_factory=dict)
    model_version: str = ""
    accession: str = ""
    seg_series_uid: str = ""
    sr_series_uid: str = ""
    received_at: str = ""
    finished_at: str = ""
    error: str = ""
    review: Review | None = None


def parse_result(data: object) -> StudyResult:
    if not isinstance(data, dict) or not data.get("studyInstanceUid"):
        raise TriageApiError("The Triage API sent a study result without studyInstanceUid.")
    state = data.get("state")
    if state not in STATES:
        raise TriageApiError(f"The Triage API sent an unknown AI state {state!r}.")
    review = data.get("review")
    if isinstance(review, dict) and review.get("decision") in DECISIONS:
        review = Review(review["decision"], str(review.get("reader") or ""), str(review.get("at") or ""),
                        str(review.get("fixSeriesUid") or ""), str(review.get("reason") or ""))
    else:
        review = None
    total = data.get("totalVolumeMl")
    volumes = data.get("volumesMl") or {}
    return StudyResult(
        study_uid=str(data["studyInstanceUid"]),
        state=state,
        finding=data.get("finding") if data.get("finding") in ("POSITIVE", "NEGATIVE") else None,
        priority=data.get("priority") if data.get("priority") in ("CRITICAL", "URGENT", "ROUTINE") else None,
        total_volume_ml=float(total) if isinstance(total, (int, float)) else None,
        volumes_ml={str(k): float(v) for k, v in volumes.items() if isinstance(v, (int, float))} if isinstance(volumes, dict) else {},
        model_version=str(data.get("modelVersion") or ""),
        accession=str(data.get("accessionNumber") or ""),
        seg_series_uid=str(data.get("segSeriesInstanceUid") or ""),
        sr_series_uid=str(data.get("srSeriesInstanceUid") or ""),
        received_at=str(data.get("receivedAt") or ""),
        finished_at=str(data.get("finishedAt") or ""),
        error=str(data.get("error") or ""),
        review=review,
    )


def _base(url: str | None) -> str:
    base = normalize_dicomweb_url(url, WHAT)
    if not base:
        raise UrlError(f"{WHAT} is empty. Set it first.")
    return base


def _call(base: str, path: str, body: dict | None = None, timeout: float = DEFAULT_TIMEOUT_SECONDS,
          body_on: tuple = ()):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, method="GET" if body is None else "POST",
                                     headers={"Accept": "application/json", "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        text = error.read()
        if error.code in body_on:
            return json.loads(text or b"null")
        detail = ""
        try:
            detail = json.loads(text).get("detail", "")
        except (ValueError, AttributeError):
            pass
        if not isinstance(detail, str):
            detail = ""
        raise TriageApiError(f"The Triage API answered HTTP {error.code}{': ' + detail if detail else ''}.") from None
    except (urllib.error.URLError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise TriageApiError(f"Cannot reach the Triage API at {base}: {reason}.") from None
    except ValueError:
        raise TriageApiError(f"The Triage API at {base} did not answer with JSON.") from None


def get_health(url: str | None, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    # The real service answers 503 with the same body when the worker or inference is down.
    health = _call(_base(url), "/health", timeout=timeout, body_on=(503,))
    if not isinstance(health, dict):
        raise TriageApiError("The Triage API has no /health.")
    return health


def list_results(url: str | None, limit: int = 200, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict[str, StudyResult]:
    data = _call(_base(url), f"/studies?limit={limit}", timeout=timeout)
    if not isinstance(data, list):
        raise TriageApiError("The Triage API study list is not a JSON array.")
    results = [parse_result(item) for item in data]
    return {r.study_uid: r for r in results}


def get_result(url: str | None, study_uid: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> StudyResult | None:
    data = _call(_base(url), "/studies/" + urllib.parse.quote(study_uid, safe=""), timeout=timeout)
    return None if data is None else parse_result(data)


def post_review(url: str | None, study_uid: str, decision: str, reader: str, fix_series_uid: str = "",
                timeout: float = DEFAULT_TIMEOUT_SECONDS, reason: str = "") -> StudyResult:
    if decision not in DECISIONS:
        raise ValueError(decision)
    body = {"decision": decision, "reader": reader}
    if fix_series_uid:
        body["fixSeriesUid"] = fix_series_uid
    if reason:
        body["reason"] = reason
    data = _call(_base(url), "/studies/" + urllib.parse.quote(study_uid, safe="") + "/review", body, timeout)
    if data is None:
        raise TriageApiError("The AI never received this study, so it cannot be reviewed.")
    return parse_result(data)


# --- Event stream -----------------------------------------------------------------------


def read_events(lines):
    """Server-Sent Events from an iterable of byte lines, as (event, decoded JSON data)."""
    event, data = "message", []
    for raw in lines:
        line = raw.decode("utf-8").rstrip("\r\n")
        if not line:
            if data:
                try:
                    yield event, json.loads("\n".join(data))
                except ValueError:
                    pass
            event, data = "message", []
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())


class EventStream:
    """Reads /events in a thread and puts (event, data) on `events`; reconnects after a drop.

    Each connection starts with ("connected", ""), so the module can fetch what it missed while the stream was down.
    A drop puts ("disconnected", message) so the module can say why; heartbeats are passed through as they come.
    """

    def __init__(self, url: str, retry_seconds: float = 5.0, read_timeout: float = HEARTBEAT_TIMEOUT_SECONDS) -> None:
        self.url = _base(url) + "/events"
        self.retry_seconds = retry_seconds
        self.read_timeout = read_timeout
        self.events: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._sock = None
        self._thread = threading.Thread(target=self._run, name="ich-triage-events", daemon=True)

    def start(self) -> "EventStream":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        # response.close() would wait for the reading thread (up to read_timeout); shutting the socket wakes it now.
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _run(self) -> None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while not self._stop.is_set():
            try:
                request = urllib.request.Request(self.url, headers={"Accept": "text/event-stream"})
                with opener.open(request, timeout=self.read_timeout) as response:
                    self._sock = getattr(getattr(response.fp, "raw", None), "_sock", None)
                    self.events.put(("connected", ""))
                    for event in read_events(response):
                        if self._stop.is_set():
                            return
                        self.events.put(event)
                message = "the Triage API closed the event stream"
            except (urllib.error.URLError, OSError, socket.timeout) as error:
                message = f"no event from the Triage API: {getattr(error, 'reason', error)}"
            finally:
                self._sock = None
            if self._stop.is_set():
                return
            self.events.put(("disconnected", message))
            self._stop.wait(self.retry_seconds)


class Heartbeat:
    """AI paused when the last heartbeat is older than the timeout, or the last one said the worker is down."""

    def __init__(self, timeout: float = HEARTBEAT_TIMEOUT_SECONDS, clock=time.monotonic) -> None:
        self.timeout = timeout
        self.clock = clock
        self.last = None
        self.worker_up = False

    def beat(self, health: dict) -> None:
        self.last = self.clock()
        self.worker_up = isinstance(health, dict) and health.get("worker") == "up" and health.get("inference", "up") == "up"

    def paused(self) -> bool:
        return self.last is None or self.clock() - self.last > self.timeout or not self.worker_up


# --- Worklist ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class WorklistRow:
    study: StudySummary
    result: StudyResult | None
    ai_text: str


def ai_text(result: StudyResult | None, paused: bool) -> str:
    """Text of the AI column. Nothing here may read like a negative study unless the AI said so."""
    if result is None or result.state in ("QUEUED", "RUNNING"):
        if paused:
            return "AI paused"
        return "AI not run yet" if result is None else ("AI queued" if result.state == "QUEUED" else "AI running")
    if result.state == "FAILED":
        text = "No AI result"
    elif result.state == "SKIPPED":
        text = "Not analysable"
    elif result.finding == "POSITIVE":
        volume = result.total_volume_ml if result.total_volume_ml is not None else sum(result.volumes_ml.values(), 0.0)
        known = result.total_volume_ml is not None or bool(result.volumes_ml)
        text = f"Hemorrhage suspected, {volume:.1f} mL" if known else "Hemorrhage suspected"
        subtypes = [f"{code} {ml:.1f}" for code, ml in result.volumes_ml.items() if code != "HEMORRHAGE" and ml > 0]
        if subtypes:
            text += f" ({', '.join(subtypes)})"
        if result.priority == "CRITICAL":
            text = "Critical: " + text[0].lower() + text[1:]
    elif result.finding == "NEGATIVE":
        text = "No hemorrhage found"
    else:
        text = "AI result without a finding"
    if result.review:
        text += f" ({REVIEW_TEXT.get(result.review.reason or result.review.decision, result.review.decision.lower())})"
    return text


REVIEW_TEXT = {"NO_HEMORRHAGE": "no hemorrhage", "MISSED_HEMORRHAGE": "hemorrhage missed"}


def reject_reason(result: StudyResult | None) -> str | None:
    """What a Reject means for this result: a positive without hemorrhage, or a negative that missed one."""
    if not result or result.state != "DONE":
        return None
    return {"POSITIVE": "NO_HEMORRHAGE", "NEGATIVE": "MISSED_HEMORRHAGE"}.get(result.finding)


def _raised(result: StudyResult | None) -> bool:
    return bool(result and result.state == "DONE" and result.finding == "POSITIVE" and result.review is None)


def _rank(result: StudyResult | None) -> int:
    if not _raised(result):
        return 2
    return 0 if result.priority == "CRITICAL" else 1


def build_worklist(studies: list[StudySummary], results: dict[str, StudyResult], paused: bool) -> list[WorklistRow]:
    """Unconfirmed critical studies first, then the other unconfirmed positives, then everything else; newest first
    in each.

    The AI flag only moves a study up, never down (report, reading workflow), so a negative, queued or failed
    study keeps the place it would have without AI.
    """
    newest = sorted(studies, key=lambda s: (s.study_date, s.study_time), reverse=True)
    rows = [WorklistRow(s, results.get(s.study_uid), ai_text(results.get(s.study_uid), paused)) for s in newest]
    return sorted(rows, key=lambda row: _rank(row.result))

"""Triage API client against the fake service in tools/, so both follow the same contract (plan 2.5)."""

import json
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

from ICHTriageLib import triageapi as api
from ICHTriageLib.dicomweb import StudySummary, UrlError

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
import fake_triage_api as fake  # noqa: E402

UID = "2.25.2001"


@pytest.fixture
def server():
    httpd = fake.make_server(port=0, heartbeat=0.2)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd, f"http://127.0.0.1:{httpd.server_address[1]}/api/v1"
    httpd.shutdown()
    httpd.server_close()


def push(url, result):
    request = urllib.request.Request(url.replace("/api/v1", "/fake/studies"), data=json.dumps(result).encode(),
                                     method="POST", headers={"Content-Type": "application/json"})
    urllib.request.urlopen(request, timeout=5).read()


def test_list_get_and_review(server):
    _, url = server
    push(url, {"studyInstanceUid": UID, "state": "DONE", "finding": "POSITIVE", "priority": "URGENT",
               "totalVolumeMl": 30.7, "volumesMl": {"HEMORRHAGE": 30.7}, "modelVersion": "v1"})
    results = api.list_results(url)
    assert results[UID].finding == "POSITIVE" and results[UID].volumes_ml == {"HEMORRHAGE": 30.7}
    assert api.get_result(url, "2.25.404") is None
    reviewed = api.post_review(url, UID, "CORRECTED", "Test^Reader", fix_series_uid="2.25.950")
    assert reviewed.review == api.Review("CORRECTED", "Test^Reader", reviewed.review.at, "2.25.950")


def test_review_of_unknown_study_is_an_error(server):
    _, url = server
    with pytest.raises(api.TriageApiError, match="never received"):
        api.post_review(url, "2.25.404", "CONFIRMED", "R")


def test_a_refused_review_says_why(server):
    """The Triage API, a FastAPI service, puts the reason in "detail"."""
    _, url = server
    push(url, {"studyInstanceUid": UID, "state": "DONE", "finding": "POSITIVE"})
    with pytest.raises(api.TriageApiError, match="fixSeriesUid is required"):
        api.post_review(url, UID, "CORRECTED", "R")


def test_unreachable_api_is_an_error():
    with pytest.raises(api.TriageApiError, match="Cannot reach"):
        api.get_health("http://127.0.0.1:9/api/v1", timeout=1)


def test_empty_url_is_refused():
    with pytest.raises(UrlError, match="Triage API URL"):
        api.list_results("")


def test_parse_result_refuses_unknown_states():
    with pytest.raises(api.TriageApiError, match="unknown AI state"):
        api.parse_result({"studyInstanceUid": UID, "state": "NEGATIVE"})


def test_read_events_parses_server_sent_events():
    lines = [b"event: heartbeat\n", b'data: {"worker": "up"}\n', b"\n", b": comment\n",
             b'data: {"a": 1}\n', b"\n", b"event: result\n", b"data: not json\n", b"\n"]
    assert list(api.read_events(lines)) == [("heartbeat", {"worker": "up"}), ("message", {"a": 1})]


def test_event_stream_gets_heartbeats_and_results(server):
    _, url = server
    stream = api.EventStream(url, retry_seconds=0.1).start()
    try:
        assert [stream.events.get(timeout=5)[0] for _ in range(2)] == ["connected", "heartbeat"]
        push(url, {"studyInstanceUid": UID, "state": "DONE", "finding": "NEGATIVE"})
        events = []
        while not any(event == "result" for event, _ in events):
            events.append(stream.events.get(timeout=5))
        assert api.parse_result(events[-1][1]).finding == "NEGATIVE"
    finally:
        stream.stop()


def test_event_stream_says_each_time_it_connects(server):
    _, url = server
    stream = api.EventStream(url, retry_seconds=0.1).start()
    try:
        assert stream.events.get(timeout=5)[0] == "connected"
    finally:
        stream.stop()


def test_event_stream_reports_a_drop():
    stream = api.EventStream("http://127.0.0.1:9/api/v1", retry_seconds=10, read_timeout=1).start()
    try:
        event, message = stream.events.get(timeout=5)
        assert event == "disconnected" and "no event" in message
    finally:
        stream.stop()


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_heartbeat_pauses_after_45_seconds_or_when_the_worker_is_down():
    clock = Clock()
    beat = api.Heartbeat(clock=clock)
    assert beat.paused()
    beat.beat({"worker": "up", "inference": "up"})
    clock.now = 44
    assert not beat.paused()
    clock.now = 46
    assert beat.paused()
    beat.beat({"worker": "down", "inference": "up"})
    assert beat.paused()


def _study(uid, date):
    return StudySummary(study_uid=uid, study_date=date, study_time="120000")


def _result(uid, state="DONE", finding=None, review=None, volume=None):
    return api.StudyResult(uid, state, finding=finding, total_volume_ml=volume,
                           review=api.Review(review) if review else None)


def test_worklist_raises_unconfirmed_positives_only():
    studies = [_study("old-pos", "20261128"), _study("new-neg", "20261201"), _study("mid-queued", "20261130"),
               _study("confirmed-pos", "20261129"), _study("no-ai", "20261127")]
    results = {
        "old-pos": _result("old-pos", finding="POSITIVE", volume=30.7),
        "new-neg": _result("new-neg", finding="NEGATIVE"),
        "mid-queued": _result("mid-queued", state="QUEUED"),
        "confirmed-pos": _result("confirmed-pos", finding="POSITIVE", review="CONFIRMED", volume=5.7),
    }
    rows = api.build_worklist(studies, results, paused=False)
    assert [r.study.study_uid for r in rows] == ["old-pos", "new-neg", "mid-queued", "confirmed-pos", "no-ai"]
    assert [r.ai_text for r in rows] == [
        "Hemorrhage suspected, 30.7 mL", "No hemorrhage found", "AI queued",
        "Hemorrhage suspected, 5.7 mL (confirmed)", "AI not run yet",
    ]


def test_ai_text_when_paused_never_looks_negative():
    assert api.ai_text(None, paused=True) == "AI paused"
    assert api.ai_text(_result("a", state="RUNNING"), paused=True) == "AI paused"
    assert api.ai_text(_result("a", state="FAILED"), paused=False) == "No AI result"
    assert api.ai_text(_result("a", state="SKIPPED"), paused=False) == "Not analysable"
    assert api.ai_text(_result("a", finding="NEGATIVE"), paused=True) == "No hemorrhage found"


def test_event_stream_stops_at_once(server):
    import time

    _, url = server
    stream = api.EventStream(url).start()
    assert [stream.events.get(timeout=5)[0] for _ in range(2)] == ["connected", "heartbeat"]
    start = time.monotonic()
    stream.stop()
    stream._thread.join(5)
    assert not stream._thread.is_alive() and time.monotonic() - start < 2


def test_ai_text_leaves_out_a_volume_it_does_not_have():
    assert api.ai_text(_result("a", finding="POSITIVE"), paused=False) == "Hemorrhage suspected"
    with_parts = api.StudyResult("a", "DONE", finding="POSITIVE", volumes_ml={"IPH": 2.0, "SDH": 1.5})
    assert api.ai_text(with_parts, paused=False) == "Hemorrhage suspected, 3.5 mL (IPH 2.0, SDH 1.5)"


def test_health_503_still_gives_the_health_body():
    import http.server

    class Down(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"status": "degraded", "worker": "down", "inference": "up", "modelVersion": "v1"}).encode()
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Down)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        health = api.get_health(f"http://127.0.0.1:{httpd.server_address[1]}/api/v1")
    finally:
        httpd.shutdown()
        httpd.server_close()
    beat = api.Heartbeat()
    beat.beat(health)
    assert health["worker"] == "down" and beat.paused()


def test_critical_studies_come_first_and_say_why():
    studies = [_study("urgent", "20261203"), _study("critical", "20261201"), _study("neg", "20261204")]
    results = {
        "urgent": _result("urgent", finding="POSITIVE", volume=5.0),
        "critical": api.StudyResult("critical", "DONE", finding="POSITIVE", priority="CRITICAL", total_volume_ml=10.0,
                                    volumes_ml={"IPH": 8.0, "EDH": 2.0}),
        "neg": _result("neg", finding="NEGATIVE"),
    }
    rows = api.build_worklist(studies, results, paused=False)
    assert [r.study.study_uid for r in rows] == ["critical", "urgent", "neg"]
    assert rows[0].ai_text == "Critical: hemorrhage suspected, 10.0 mL (IPH 8.0, EDH 2.0)"


def test_a_rejection_says_what_the_ai_got_wrong(server):
    _, url = server
    push(url, {"studyInstanceUid": UID, "state": "DONE", "finding": "NEGATIVE", "priority": "ROUTINE"})
    result = api.get_result(url, UID)
    assert api.reject_reason(result) == "MISSED_HEMORRHAGE"
    reviewed = api.post_review(url, UID, "REJECTED", "Test^Reader", reason="MISSED_HEMORRHAGE")
    assert reviewed.review.reason == "MISSED_HEMORRHAGE"
    assert api.ai_text(reviewed, paused=False) == "No hemorrhage found (hemorrhage missed)"
    assert api.reject_reason(api.StudyResult(UID, "DONE", finding="POSITIVE")) == "NO_HEMORRHAGE"
    assert api.reject_reason(api.StudyResult(UID, "FAILED")) is None
    with pytest.raises(api.TriageApiError):
        api.post_review(url, UID, "REJECTED", "Test^Reader")

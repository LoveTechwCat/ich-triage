"""The fake Triage API answers as the plan's section 2.5 says."""
import json
import threading
import urllib.error
import urllib.request

import pytest

import fake_triage_api as fake

UID = "2.25.1001"


@pytest.fixture
def api():
    server = fake.make_server(port=0, heartbeat=0.2)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def call(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def events(url, until, limit=50):
    """SSE events as (event, data), up to the first one named `until`."""
    found, event = [], None
    with urllib.request.urlopen(url + "/api/v1/events", timeout=5) as stream:
        for raw in stream:
            line = raw.decode().rstrip("\n")
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                found.append((event, json.loads(line[6:])))
                if event == until or len(found) >= limit:
                    return found
    return found


def test_unknown_study_is_404(api):
    assert call(f"{api}/api/v1/studies/{UID}")[0] == 404


def test_result_pushed_in_is_served(api):
    status, stored = call(f"{api}/fake/studies", {"studyInstanceUid": UID, "state": "DONE", "finding": "POSITIVE",
                                                  "priority": "URGENT", "volumesMl": {"IPH": 12.5}})
    assert status == 200 and stored["review"] is None
    status, result = call(f"{api}/api/v1/studies/{UID}")
    assert (status, result["finding"], result["volumesMl"]) == (200, "POSITIVE", {"IPH": 12.5})
    assert [r["studyInstanceUid"] for r in call(f"{api}/api/v1/studies")[1]] == [UID]


def test_bad_result_is_refused(api):
    status, body = call(f"{api}/fake/studies", {"studyInstanceUid": UID, "state": "NEGATIVE"})
    assert status == 400 and "state" in body["detail"]


def test_review_is_stored(api):
    call(f"{api}/fake/studies", {"studyInstanceUid": UID, "state": "DONE", "finding": "POSITIVE"})
    status, result = call(f"{api}/api/v1/studies/{UID}/review", {"decision": "CONFIRMED", "reader": "Test^Reader"})
    assert status == 200 and result["review"]["decision"] == "CONFIRMED"
    assert call(f"{api}/api/v1/studies/{UID}/review", {"decision": "CORRECTED", "reader": "R"})[0] == 400
    assert call(f"{api}/api/v1/studies/{UID}/review", {"decision": "REJECTED", "reader": "R"})[0] == 400
    assert call(f"{api}/api/v1/studies/2.25.9/review",
                {"decision": "REJECTED", "reader": "R", "reason": "NO_HEMORRHAGE"})[0] == 404


def test_events_start_with_a_heartbeat_then_carry_results(api):
    got = []
    reader = threading.Thread(target=lambda: got.extend(events(api, "result")))
    reader.start()
    threading.Event().wait(0.3)
    call(f"{api}/fake/studies", {"studyInstanceUid": UID, "state": "DONE", "finding": "NEGATIVE"})
    reader.join(5)
    assert got[0][0] == "heartbeat" and got[0][1]["worker"] == "up"
    assert ("result", UID) in [(event, data.get("studyInstanceUid")) for event, data in got]


def test_pause_stops_heartbeats_and_marks_the_worker_down(api):
    call(f"{api}/fake/pause", {})
    assert call(f"{api}/api/v1/health")[1]["worker"] == "down"
    call(f"{api}/fake/resume", {})
    assert call(f"{api}/api/v1/health")[1]["worker"] == "up"

import json
import time

import httpx
import pytest

POSITIVE = dict(state="DONE", finding="POSITIVE", total_volume_ml=12.5, volumes_ml={"HEMORRHAGE": 12.5},
                model_version="v3", seg_series_instance_uid="1.9.1", sr_series_instance_uid="1.9.2")
NEGATIVE = dict(state="DONE", finding="NEGATIVE", total_volume_ml=0.0, volumes_ml={}, model_version="v3",
                sr_series_instance_uid="1.9.3")


def test_a_study_the_ai_never_received_is_404(client):
    assert client.get("/api/v1/studies/1.2.3").status_code == 404


def test_a_positive_study_is_urgent_with_its_volumes_and_series(client, db):
    db.job("1.2.1", **POSITIVE)
    body = client.get("/api/v1/studies/1.2.1").json()
    assert body == {**body, "state": "DONE", "finding": "POSITIVE", "priority": "URGENT", "totalVolumeMl": 12.5,
                    "volumesMl": {"HEMORRHAGE": 12.5}, "modelVersion": "v3", "segSeriesInstanceUid": "1.9.1",
                    "srSeriesInstanceUid": "1.9.2", "accessionNumber": "ACC1", "error": None, "review": None}
    assert body["seriesInstanceUid"] == "1.2.1.1" and body["receivedAt"] and body["finishedAt"]


def test_a_negative_study_is_routine_without_a_seg(client, db):
    db.job("1.2.1", **NEGATIVE)
    body = client.get("/api/v1/studies/1.2.1").json()
    assert (body["finding"], body["priority"], body["segSeriesInstanceUid"]) == ("NEGATIVE", "ROUTINE", None)


@pytest.mark.parametrize("state, error", [("QUEUED", None), ("RUNNING", None), ("FAILED", "TimeoutError: x"),
                                          ("SKIPPED", "localizer series")])
def test_no_state_but_done_carries_a_finding(client, db, state, error):
    db.job("1.2.1", state=state, finding="NEGATIVE" if state == "FAILED" else None, error=error,
           total_volume_ml=0.0)
    body = client.get("/api/v1/studies/1.2.1").json()
    assert body["state"] == state and body["error"] == error
    assert body["finding"] is body["priority"] is body["totalVolumeMl"] is body["volumesMl"] is None
    assert (body["finishedAt"] is None) == (state in ("QUEUED", "RUNNING"))


def test_a_positive_series_speaks_for_its_study(client, db):
    db.job("1.2.1", state="SKIPPED", error="localizer series")
    db.job("1.2.1", **POSITIVE)
    db.job("1.2.1", state="RUNNING")
    db.job("1.2.1", **NEGATIVE)
    assert client.get("/api/v1/studies/1.2.1").json()["finding"] == "POSITIVE"


def test_work_in_progress_comes_before_a_negative_series(client, db):
    db.job("1.2.1", **NEGATIVE)
    db.job("1.2.1", state="QUEUED")
    assert client.get("/api/v1/studies/1.2.1").json()["state"] == "QUEUED"


def test_fix_jobs_are_not_studies(client, db):
    db.job("1.2.1", kind="FIX", state="DONE")
    assert client.get("/api/v1/studies").json() == []


def test_the_list_is_newest_first_and_since_filters_on_changes(client, db):
    db.job("1.2.1", minutes_ago=30, **NEGATIVE)
    db.job("1.2.2", minutes_ago=10, **POSITIVE)
    db.job("1.2.3", minutes_ago=20, state="QUEUED")
    assert [s["studyInstanceUid"] for s in client.get("/api/v1/studies").json()] == ["1.2.2", "1.2.3", "1.2.1"]
    assert len(client.get("/api/v1/studies", params={"limit": 2}).json()) == 2
    db.conn.execute("UPDATE jobs SET updated_at = now() - interval '1 hour'")
    db.conn.execute("UPDATE jobs SET updated_at = now() WHERE study_instance_uid = '1.2.3'")
    since = client.get("/api/v1/studies", params={"since": "2000-01-01T00:00:00Z"}).json()
    assert len(since) == 3
    recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 60))
    assert [s["studyInstanceUid"] for s in client.get("/api/v1/studies", params={"since": recent}).json()] == ["1.2.3"]


def test_a_review_is_stored_and_returned_with_the_study(client, db):
    db.job("1.2.1", **POSITIVE)
    response = client.post("/api/v1/studies/1.2.1/review", json={"decision": "CONFIRMED", "reader": "Dr A"})
    assert response.status_code == 200
    assert response.json()["review"]["decision"] == "CONFIRMED"
    client.post("/api/v1/studies/1.2.1/review",
                json={"decision": "CORRECTED", "reader": "Dr B", "fixSeriesUid": "2.25.1", "comment": "edge"})
    review = client.get("/api/v1/studies/1.2.1").json()["review"]
    assert (review["decision"], review["reader"]) == ("CORRECTED", "Dr B") and review["at"]
    assert review["fixSeriesUid"] == "2.25.1"


@pytest.mark.parametrize("body", [
    {"decision": "CORRECTED", "reader": "Dr A"},
    {"decision": "CONFIRMED", "reader": "Dr A", "fixSeriesUid": "2.25.1"},
    {"decision": "MAYBE", "reader": "Dr A"},
    {"decision": "CONFIRMED", "reader": ""},
])
def test_a_malformed_review_is_refused(client, db, body):
    db.job("1.2.1", **POSITIVE)
    assert client.post("/api/v1/studies/1.2.1/review", json=body).status_code == 422


def test_only_a_finished_result_can_be_reviewed(client, db):
    db.job("1.2.1", state="RUNNING")
    review = {"decision": "CONFIRMED", "reader": "Dr A"}
    assert client.post("/api/v1/studies/1.2.1/review", json=review).status_code == 409
    assert client.post("/api/v1/studies/1.2.9/review", json=review).status_code == 404


def test_health_follows_the_worker_heartbeat(client, db):
    assert client.get("/api/v1/health").json() == {
        "status": "degraded", "worker": "down", "inference": "down", "modelVersion": None}
    db.heartbeat()
    assert client.get("/api/v1/health").json() == {
        "status": "ok", "worker": "up", "inference": "up", "modelVersion": "v3"}
    db.heartbeat(inference_up=False, version=None)
    assert client.get("/api/v1/health").json()["inference"] == "down"
    db.heartbeat(seconds_ago=60)
    assert client.get("/api/v1/health").json()["worker"] == "down"


def events(url, count, during=None):
    """Read `count` events from the stream; `during()` runs once the stream is open."""
    received = []
    with httpx.stream("GET", f"{url}/api/v1/events", timeout=10) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        event = None
        for line in response.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                received.append((event, json.loads(line[6:])))
                if len(received) == 1 and during:
                    during()
                if len(received) == count:
                    return received
    return received


def test_events_carry_results_states_and_heartbeats(server, db):
    db.heartbeat()

    def changes():
        db.job("1.2.1", **POSITIVE)
        db.notify("1.2.1", "result")
        db.notify("1.2.9", "state")  # unknown study: nothing is sent
        db.job("1.2.2", state="RUNNING")
        db.notify("1.2.2", "state")

    received = events(server, 4, during=changes)
    assert received[0] == ("heartbeat", {"status": "ok", "worker": "up", "inference": "up", "modelVersion": "v3"})
    assert [(e, body["studyInstanceUid"], body["state"]) for e, body in received[1:3]] == [
        ("result", "1.2.1", "DONE"), ("state", "1.2.2", "RUNNING")]
    assert received[3][0] == "heartbeat"


def test_a_review_is_announced_as_a_state_event(server, db):
    db.job("1.2.1", **POSITIVE)

    def review():
        httpx.post(f"{server}/api/v1/studies/1.2.1/review", json={"decision": "REJECTED", "reader": "Dr A"})

    received = [e for e in events(server, 3, during=review) if e[0] != "heartbeat"]
    assert received[0][0] == "state" and received[0][1]["review"]["decision"] == "REJECTED"

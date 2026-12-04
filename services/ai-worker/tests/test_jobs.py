import time
from datetime import datetime, timezone

from ai_worker import jobs


def register(store, uid="1.2.3", kind="AI"):
    return store.register(kind, uid, "s" + uid, "9.9", "ACC1", None, datetime.now(timezone.utc))


def test_the_same_series_twice_gives_one_row(store):
    first, second = register(store), register(store)
    assert first["id"] == second["id"]
    assert store.conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 1


def test_a_job_is_claimed_only_once_it_is_ready(store):
    register(store)
    assert store.claim(60, True) is None
    store.mark_ready("s1.2.3", None)
    job = store.claim(60, True)
    assert (job["state"], job["attempts"]) == ("RUNNING", 1)
    assert store.claim(60, True) is None


def test_ai_jobs_wait_while_inference_is_down_but_fixes_go_on(store):
    register(store, "1.1")
    register(store, "2.2", kind="FIX")
    store.mark_ready("s1.1", None)
    store.mark_ready("s2.2", None)
    assert store.claim(60, False)["kind"] == "FIX"
    assert store.claim(60, False) is None
    assert store.claim(60, True)["kind"] == "AI"


def test_an_expired_lease_hands_the_job_to_another_worker_and_the_first_cannot_finish(store):
    register(store)
    store.mark_ready("s1.2.3", None)
    first = store.claim(0.2, True)
    time.sleep(0.3)
    second = store.claim(60, True)
    assert second["id"] == first["id"] and second["attempts"] == 2
    assert not store.finish(first, "DONE")
    assert store.finish(second, "DONE")
    row = store.conn.execute("SELECT state FROM jobs").fetchone()
    assert row["state"] == "DONE"


def test_a_job_that_kills_every_worker_fails(store):
    register(store)
    store.mark_ready("s1.2.3", None)
    for _ in range(3):
        store.claim(0.05, True)
        time.sleep(0.1)
    store.fail_abandoned(3)
    row = store.conn.execute("SELECT state, error FROM jobs").fetchone()
    assert row["state"] == "FAILED" and "every attempt" in row["error"]


def test_a_retry_waits_for_its_delay(store):
    register(store)
    store.mark_ready("s1.2.3", None)
    store.retry(store.claim(60, True), 0.3, "boom")
    assert store.claim(60, True) is None
    time.sleep(0.4)
    assert store.claim(60, True)["attempts"] == 2


def test_a_finished_series_received_again_runs_again(store):
    register(store)
    store.mark_ready("s1.2.3", None)
    store.finish(store.claim(60, True), "DONE")
    job = store.mark_ready("s1.2.3", None)
    assert (job["state"], job["attempts"]) == ("QUEUED", 0)
    assert store.claim(60, True) is not None


def test_a_new_series_read_again_leaves_a_finished_job_alone(store):
    register(store)
    store.mark_ready("s1.2.3", None)
    store.finish(store.claim(60, True), "DONE", finding="NEGATIVE")
    job = register(store)
    assert (job["state"], job["finding"]) == ("DONE", "NEGATIVE")


def test_a_series_deleted_then_received_again_starts_over(store):
    register(store)
    store.mark_ready("s1.2.3", None)
    store.finish(store.claim(60, True), "DONE")
    job = store.register("AI", "1.2.3", "s-new-id", "9.9", "ACC1", None, datetime.now(timezone.utc))
    assert (job["state"], job["ready_at"], job["attempts"]) == ("QUEUED", None, 0)


def test_changes_are_announced_for_ai_jobs_only(store, database_url):
    with jobs.connect(database_url) as listener:
        listener.execute(f"LISTEN {jobs.CHANNEL}")
        register(store, "1.1")
        register(store, "2.2", kind="FIX")
        store.mark_ready("s1.1", None)
        store.finish(store.claim(60, True), "DONE", event="result")
        events = [n.payload for n in listener.notifies(timeout=1, stop_after=4)]
    assert events == ['{"event": "state", "study": "9.9"}'] * 3 + ['{"event": "result", "study": "9.9"}']


def test_a_stable_event_after_the_run_of_an_unchanged_series_does_not_run_it_again(store):
    register(store)
    at = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
    store.mark_ready("s1.2.3", at)
    store.finish(store.claim(60, True), "DONE")
    assert store.mark_ready("s1.2.3", at) is None
    job = store.mark_ready("s1.2.3", datetime(2026, 12, 4, 10, 5, tzinfo=timezone.utc))
    assert (job["state"], job["attempts"]) == ("QUEUED", 0)


def test_announced_series_are_listed_while_their_job_waits(store):
    register(store, "1.1")
    register(store, "2.2")
    store.announce({"1.1": 34, "7.7": 1})
    assert [(j["series_instance_uid"], j["announced_instances"]) for j in store.announced_waiting()] == [("1.1", 34)]
    store.mark_ready("s1.1", None)
    assert store.announced_waiting() == []
    store.announce({"1.1": 35})
    assert store.conn.execute("SELECT instances FROM ian_series WHERE series_instance_uid = '1.1'").fetchone() == \
        {"instances": 35}

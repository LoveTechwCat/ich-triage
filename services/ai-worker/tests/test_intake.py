from datetime import datetime, timedelta, timezone

import pytest

from ai_worker.intake import Intake
from conftest import settings
from fakes import FakeOrthanc


@pytest.fixture
def gateway():
    return FakeOrthanc()


def intake(gateway, store, now=None):
    return Intake(settings(sweep_after=180), gateway, store, now=now or (lambda: datetime.now(timezone.utc)))


def test_new_series_queues_a_job_and_the_stable_event_makes_it_ready(gateway, store, source):
    step = intake(gateway, store)
    store.save_cursor(0)
    for ds in source[1]:
        gateway.add(ds)
    step.poll()
    job = store.conn.execute("SELECT * FROM jobs").fetchone()
    assert (job["kind"], job["state"], job["ready_at"], job["accession_number"]) == ("AI", "QUEUED", None, "TEST001")
    gateway.change("StableSeries", job["orthanc_series_id"])
    step.poll()
    assert store.claim(60, True)["id"] == job["id"]


def test_first_start_ignores_the_history(gateway, store, source):
    for ds in source[1]:
        gateway.add(ds)
    intake(gateway, store).poll()
    assert store.cursor() == 1
    assert store.conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0


def test_own_results_are_ignored_and_other_modalities_are_skipped(gateway, store, source):
    store.save_cursor(0)
    ct = source[1][0]
    for modality, manufacturer, uid in (("SEG", "medical-ai", "1.1"), ("SR", "medical-ai", "1.2"),
                                        ("MR", "x", "1.3"), ("SEG", "ich-triage-slicer", "1.4")):
        ds = ct.copy()
        ds.Modality, ds.Manufacturer, ds.SeriesInstanceUID, ds.SOPInstanceUID = modality, manufacturer, uid, uid + ".1"
        gateway.add(ds)
    intake(gateway, store).poll()
    rows = store.conn.execute("SELECT series_instance_uid, kind, state, error FROM jobs ORDER BY 1").fetchall()
    assert [tuple(r.values()) for r in rows] == [
        ("1.3", "AI", "SKIPPED", "modality MR, not CT"), ("1.4", "FIX", "QUEUED", None)]


def test_the_sweep_readies_a_series_silent_for_long_enough(gateway, store, source):
    store.save_cursor(0)
    for ds in source[1]:
        gateway.add(ds)
    later = datetime.now(timezone.utc) + timedelta(seconds=200)
    intake(gateway, store).poll()
    intake(gateway, store).sweep()
    assert store.claim(60, True) is None
    intake(gateway, store, now=lambda: later).sweep()
    assert store.claim(60, True) is not None


def test_a_stable_series_without_its_new_series_event_is_still_registered(gateway, store, source):
    for ds in source[1]:
        gateway.add(ds, change=False)
    store.save_cursor(0)
    gateway.change("StableSeries", "s" + source[1][0].SeriesInstanceUID)
    intake(gateway, store).poll()
    assert store.claim(60, True)["kind"] == "AI"


def test_an_announced_series_is_ready_once_the_gateway_holds_every_instance(gateway, store, source):
    store.save_cursor(0)
    datasets = source[1]
    for ds in datasets[:-1]:
        gateway.add(ds)
    step = intake(gateway, store)
    step.poll()
    store.announce({datasets[0].SeriesInstanceUID: len(datasets)})
    step.announced()
    assert store.claim(60, True) is None
    gateway.add(datasets[-1])
    step.announced()
    job = store.claim(60, True)
    assert job is not None and job["last_instance_at"] is not None

import io

import highdicom as hd
import numpy as np
import pydicom
import pytest
import requests
from pydicom.sr.codedict import codes

from ai_worker import worker as worker_module
from ai_worker.clients import to_bytes
from ai_worker.deid import pseudonym_uid
from ai_worker.intake import Intake
from ai_worker.nifti import sort_slices
from ai_worker.worker import Worker
from conftest import SHAPE, settings
from fakes import FakeInference, FakeOrthanc

KEY = "k" * 64
AI_SEG_UID = "1.2.826.0.1.3680043.8.498.1"


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(worker_module.time, "sleep", lambda seconds: None)


def lesion():
    mask = np.zeros(SHAPE, np.uint8)
    mask[4:10, 3:8, 5:8] = 1
    return mask


def setup(store, source, mask=None, **overrides):
    """A worker on fakes, with the source series received and stable on the gateway."""
    config = settings(research_url="http://research:8042" if "research_select" in overrides else "",
                      deid_key=KEY, **overrides)
    worker = Worker(config)
    worker.orthanc, worker.research = FakeOrthanc(), FakeOrthanc() if config.research_url else None
    worker.inference, worker.inference_up = FakeInference(lesion() if mask is None else mask), True
    intake = Intake(config, worker.orthanc, store)
    store.save_cursor(0)
    for ds in source[1]:
        worker.orthanc.add(ds)
    worker.orthanc.change("StableSeries", "s" + source[1][0].SeriesInstanceUID)
    intake.poll()
    return worker, intake


def run(worker, store):
    assert worker.jobs_loop(store)
    return store.conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 1").fetchone()


def test_a_positive_study_gets_a_seg_then_an_sr_in_the_pacs(store, source):
    worker, _ = setup(store, source)
    job = run(worker, store)
    assert [(m, ds.Modality) for m, ds in worker.orthanc.sent] == [("pacs", "SEG"), ("pacs", "SR")]
    seg, sr = (ds for _, ds in worker.orthanc.sent)
    assert (job["state"], job["finding"], job["model_version"], job["slices"]) == ("DONE", "POSITIVE", "v1", 12)
    assert job["total_volume_ml"] == pytest.approx(round(90 * 0.45 * 0.45 * 5 / 1000, 2))
    assert job["volumes_ml"] == {"HEMORRHAGE": job["total_volume_ml"]}
    assert (job["seg_series_instance_uid"], job["sr_series_instance_uid"]) == (seg.SeriesInstanceUID,
                                                                               sr.SeriesInstanceUID)
    assert job["research"] == "not selected" and worker.research is None
    assert all(job[c] for c in ("converted_at", "inferred_at", "returned_at", "finished_at"))


def test_a_negative_study_gets_an_sr_and_no_seg(store, source):
    worker, _ = setup(store, source, mask=np.zeros(SHAPE, np.uint8))
    job = run(worker, store)
    assert [ds.Modality for _, ds in worker.orthanc.sent] == ["SR"]
    assert (job["finding"], job["seg_series_instance_uid"], job["volumes_ml"]) == ("NEGATIVE", None, {})


def test_a_localizer_is_skipped_without_any_result(store, source):
    for ds in source[1]:
        ds.ImageType = ["ORIGINAL", "PRIMARY", "LOCALIZER"]
    worker, _ = setup(store, source)
    job = run(worker, store)
    assert (job["state"], job["error"]) == ("SKIPPED", "localizer series")
    assert worker.orthanc.sent == [] and worker.inference.calls == 0


def test_a_failed_inference_is_retried_then_fails(store, source):
    worker, _ = setup(store, source)
    worker.inference.error = requests.HTTPError("422 volume not found")
    job = run(worker, store)
    assert (job["state"], job["attempts"]) == ("QUEUED", 1) and "422" in job["error"]
    for attempt in (2, 3):
        store.conn.execute("UPDATE jobs SET ready_at = now()")
        job = run(worker, store)
    assert (job["state"], job["attempts"]) == ("FAILED", 3)
    assert worker.orthanc.sent == []


def test_a_mask_on_the_wrong_grid_fails_at_once(store, source):
    worker, _ = setup(store, source, mask=np.zeros((16, 12, 4), np.uint8))
    worker.inference.segment = lambda volume: (
        __import__("nibabel").Nifti1Image(np.zeros((4, 4, 4), np.uint8), volume.affine), "v1")
    job = run(worker, store)
    assert (job["state"], job["attempts"]) == ("FAILED", 1) and "grid" in job["error"]


def test_delivery_is_retried_three_times(store, source):
    worker, _ = setup(store, source)
    worker.orthanc.send_failures = 3
    assert run(worker, store)["state"] == "DONE"
    worker.orthanc.send_failures, worker.orthanc.sent = 4, []
    store.conn.execute("UPDATE jobs SET state = 'QUEUED', ready_at = now()")
    assert run(worker, store)["state"] == "QUEUED"


def test_a_selected_case_is_copied_de_identified_with_the_mask_as_draft(store, source):
    worker, _ = setup(store, source, research_select="TEST001")
    job = run(worker, store)
    research = worker.research
    assert job["research"] == "copied"
    [ct_id] = [sid for sid, s in research.series.items() if s["MainDicomTags"]["Modality"] == "CT"]
    [draft_id] = [sid for sid, s in research.series.items() if s["MainDicomTags"]["Modality"] == "SEG"]
    assert research.labels[draft_id] == {"draft"}
    assert research.meta[draft_id] == {"DraftModel": "hemorrhage_approved v1"}
    copies = research.datasets(ct_id)
    assert {ds.SOPInstanceUID for ds in copies} == {pseudonym_uid(ds.SOPInstanceUID, KEY.encode()) for ds in source[1]}
    draft = research.datasets(draft_id)[0]
    referenced = {f.DerivationImageSequence[0].SourceImageSequence[0].ReferencedSOPInstanceUID
                  for f in draft.PerFrameFunctionalGroupsSequence}
    assert referenced <= {ds.SOPInstanceUID for ds in copies}
    for data in list(research.instances.values()):
        assert b"TEST-001" not in data and b"TEST001" not in data


def test_a_case_not_selected_leaves_nothing_on_research(store, source):
    worker, _ = setup(store, source, research_select="OTHER1 OTHER2")
    assert run(worker, store)["research"] == "not selected"
    assert worker.research.instances == {}


def radiologist_fix(ct, mask_slices, slicer_export=False):
    """A fix SEG as the Slicer module saves it: one MANUAL segment, frames referencing the CT slices.

    With slicer_export, the source references carry no Spatial Locations Preserved, like the SEG that Slicer's
    exporter (dcmqi) writes.
    """
    ordered, _, _ = sort_slices(ct)
    frames = np.zeros((len(ordered), ordered[0].Rows, ordered[0].Columns), np.uint8)
    for k in mask_slices:
        frames[k, 2:6, 3:9] = 1
    seg = hd.seg.Segmentation(
        source_images=ordered, pixel_array=frames, segmentation_type=hd.seg.SegmentationTypeValues.BINARY,
        segment_descriptions=[hd.seg.SegmentDescription(
            segment_number=1, segment_label="Hemorrhage",
            segmented_property_category=codes.SCT.MorphologicallyAbnormalStructure,
            segmented_property_type=codes.SCT.Hemorrhage,
            algorithm_type=hd.seg.SegmentAlgorithmTypeValues.MANUAL)],
        series_instance_uid=hd.UID(), series_number=950, sop_instance_uid=hd.UID(), instance_number=1,
        manufacturer="ich-triage-slicer", manufacturer_model_name="ICH Triage", software_versions="0.1",
        device_serial_number="pc-1", series_description="Radiologist correction",
        content_label="RADIOLOGIST_FIX", content_description=AI_SEG_UID, content_creator_name="Doe^Jane",
    )
    if slicer_export:
        for frame in seg.PerFrameFunctionalGroupsSequence:
            for derivation in frame.DerivationImageSequence:
                for item in derivation.SourceImageSequence:
                    if "SpatialLocationsPreserved" in item:
                        del item.SpatialLocationsPreserved
        seg = pydicom.dcmread(io.BytesIO(to_bytes(seg)))
    return seg, ordered


def researched_study(store, source, **overrides):
    """A study selected for research and analysed, with its AI copy cleared so a test sees only the later writes."""
    worker, intake = setup(store, source, research_select="all", **overrides)
    job = run(worker, store)
    worker.research = FakeOrthanc()
    return worker, intake, job


@pytest.mark.parametrize("slicer_export", [False, True], ids=["highdicom", "slicer-dcmqi"])
def test_a_radiologist_fix_reaches_research_unreviewed_and_lined_up_with_its_ct(store, source, slicer_export):
    worker, intake, _ = researched_study(store, source)
    fix, ordered = radiologist_fix(source[1], mask_slices=(3, 7), slicer_export=slicer_export)
    worker.orthanc.add(fix)
    worker.orthanc.change("StableSeries", "s" + fix.SeriesInstanceUID)
    intake.poll()
    job = run(worker, store)
    assert (job["kind"], job["state"], job["research"]) == ("FIX", "DONE", "copied")
    assert worker.inference.calls == 1, "a fix is never inferred"

    research = worker.research
    [seg_id] = [sid for sid, s in research.series.items() if s["MainDicomTags"]["Modality"] == "SEG"]
    assert research.labels[seg_id] == {"unreviewed"}
    meta = research.meta[seg_id]
    assert meta["Role"] == "radiologist" and meta["DraftModel"] == "hemorrhage_approved v1"
    assert meta["Author"].startswith("reader-")
    copy = research.datasets(seg_id)[0]
    assert copy.SeriesInstanceUID == pseudonym_uid(fix.SeriesInstanceUID, KEY.encode())
    assert copy.SegmentSequence[0].SegmentAlgorithmType == "MANUAL"
    assert copy.ContentDescription == pseudonym_uid(AI_SEG_UID, KEY.encode())
    key = KEY.encode()
    expected = {pseudonym_uid(ordered[k].SOPInstanceUID, key) for k in (3, 7)}
    frames = {f.DerivationImageSequence[0].SourceImageSequence[0].ReferencedSOPInstanceUID: n
              for n, f in enumerate(copy.PerFrameFunctionalGroupsSequence)}
    assert set(frames) == expected
    for n in frames.values():
        assert copy.pixel_array[n][2:6, 3:9].all() and copy.pixel_array[n].sum() == 24
    data = to_bytes(copy)
    assert b"Doe" not in data and b"TEST-001" not in data and b"TEST001" not in data


def test_a_fix_is_skipped_when_research_is_off(store, source):
    worker, intake = setup(store, source)
    run(worker, store)
    fix, _ = radiologist_fix(source[1], mask_slices=(2,))
    worker.orthanc.add(fix)
    worker.orthanc.change("StableSeries", "s" + fix.SeriesInstanceUID)
    intake.poll()
    job = run(worker, store)
    assert (job["state"], job["error"]) == ("SKIPPED", "research copy disabled (RESEARCH_URL is empty)")


def test_a_fix_of_a_study_not_selected_for_research_stays_off_research(store, source):
    worker, intake = setup(store, source, research_select="none")
    run(worker, store)
    fix, _ = radiologist_fix(source[1], mask_slices=(2,))
    worker.orthanc.add(fix)
    worker.orthanc.change("StableSeries", "s" + fix.SeriesInstanceUID)
    intake.poll()
    job = run(worker, store)
    assert (job["state"], job["error"]) == ("SKIPPED", "not selected for research")
    assert worker.research.instances == {}


def test_intake_takes_its_lock_again_after_a_reconnect(store, source, database_url):
    from ai_worker import jobs

    worker, intake = setup(store, source)
    body = worker.intake_loop(intake)
    intake.leader = True  # led on a connection that has since dropped, taking the advisory lock with it
    with jobs.connect(database_url) as conn:
        fresh = jobs.Jobs(conn)
        body(fresh)
        held = conn.execute("""SELECT count(*) AS n FROM pg_locks
                               WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND granted""").fetchone()["n"]
    assert intake.jobs is fresh and held == 1


def review(store, decision, reason=None, reader="Doe^Jane"):
    study = store.conn.execute("SELECT study_instance_uid FROM jobs WHERE kind = 'AI'").fetchone()["study_instance_uid"]
    store.conn.execute("INSERT INTO reviews (study_instance_uid, decision, reader, reason) VALUES (%s, %s, %s, %s)",
                       (study, decision, reader, reason))


def file_reviews(worker, store):
    worker.reviews_once(store)
    return store.conn.execute("SELECT * FROM reviews ORDER BY id DESC LIMIT 1").fetchone()


def research_series(research, modality):
    return [sid for sid, s in research.series.items() if s["MainDicomTags"]["Modality"] == modality]


def assert_no_patient_data(research):
    for data in research.instances.values():
        assert b"TEST-001" not in data and b"TEST001" not in data and b"Doe" not in data


def test_a_confirmed_ai_mask_reaches_research_as_a_confirmed_draft_not_a_label(store, source):
    """A confirmed AI result stays a draft: training labels never come from AI results a radiologist accepted."""
    worker, _, job = researched_study(store, source)
    review(store, "CONFIRMED")
    filed = file_reviews(worker, store)
    assert filed["research"] == "copied, AI mask confirmed as a draft"
    research = worker.research
    [ct_id], [seg_id] = research_series(research, "CT"), research_series(research, "SEG")
    assert research.labels[seg_id] == {"draft"}
    meta = research.meta[seg_id]
    assert (meta["Role"], meta["Decision"], meta["DraftModel"]) == ("radiologist", "CONFIRMED", "hemorrhage_approved v1")
    assert meta["Author"].startswith("reader-")
    copy = research.datasets(seg_id)[0]
    assert copy.SeriesInstanceUID == pseudonym_uid(job["seg_series_instance_uid"], KEY.encode())
    assert copy.SegmentSequence[0].SegmentAlgorithmType == "AUTOMATIC"
    referenced = {f.DerivationImageSequence[0].SourceImageSequence[0].ReferencedSOPInstanceUID
                  for f in copy.PerFrameFunctionalGroupsSequence}
    assert referenced <= {ds.SOPInstanceUID for ds in research.datasets(ct_id)}
    assert int(copy.pixel_array.sum()) == int(lesion().sum())
    assert_no_patient_data(research)


@pytest.mark.parametrize("decision, reason, mask, status", [
    ("REJECTED", "NO_HEMORRHAGE", None, "unreviewed"),
    ("CONFIRMED", None, np.zeros(SHAPE, np.uint8), "draft"),
], ids=["false-positive", "confirmed-negative"])
def test_a_study_without_hemorrhage_is_filed_as_a_negative_case(store, source, decision, reason, mask, status):
    """A radiologist overruling the AI gives a label to review; agreeing with a negative AI result stays a draft."""
    worker, _, _ = researched_study(store, source, mask=mask)
    review(store, decision, reason)
    assert file_reviews(worker, store)["research"] == f"copied, no hemorrhage ({status})"
    research = worker.research
    [ct_id] = research_series(research, "CT")
    assert research_series(research, "SEG") == []
    assert research.labels[ct_id] == {"no-hemorrhage", status}
    assert research.meta[ct_id]["Decision"] == decision and research.meta[ct_id]["Role"] == "radiologist"
    assert_no_patient_data(research)


def test_a_missed_hemorrhage_is_queued_for_annotation(store, source):
    worker, _, _ = researched_study(store, source, mask=np.zeros(SHAPE, np.uint8))
    review(store, "REJECTED", "MISSED_HEMORRHAGE")
    assert file_reviews(worker, store)["research"] == "copied, needs annotation"
    [ct_id] = research_series(worker.research, "CT")
    assert worker.research.labels[ct_id] == {"needs-annotation"}
    assert worker.research.meta[ct_id]["Reason"] == "MISSED_HEMORRHAGE"


@pytest.mark.parametrize("mask, first, then, labels", [
    (None, ("REJECTED", "NO_HEMORRHAGE"), ("CONFIRMED", None), set()),
    (np.zeros(SHAPE, np.uint8), ("REJECTED", "MISSED_HEMORRHAGE"), ("CONFIRMED", None), {"no-hemorrhage", "draft"}),
    (np.zeros(SHAPE, np.uint8), ("CONFIRMED", None), ("REJECTED", "MISSED_HEMORRHAGE"), {"needs-annotation"}),
], ids=["rejected-then-confirmed", "missed-then-confirmed-negative", "confirmed-negative-then-missed"])
def test_a_changed_decision_replaces_the_earlier_one_on_research(store, source, mask, first, then, labels):
    worker, _, _ = researched_study(store, source, mask=mask)
    review(store, *first)
    file_reviews(worker, store)
    review(store, *then)
    file_reviews(worker, store)
    [ct_id] = research_series(worker.research, "CT")
    assert worker.research.labels.get(ct_id, set()) == labels


def test_a_fix_after_a_rejection_takes_the_ct_out_of_the_negative_cases(store, source):
    worker, intake, _ = researched_study(store, source)
    review(store, "REJECTED", "NO_HEMORRHAGE")
    file_reviews(worker, store)
    fix, _ = radiologist_fix(source[1], mask_slices=(3,))
    worker.orthanc.add(fix)
    worker.orthanc.change("StableSeries", "s" + fix.SeriesInstanceUID)
    intake.poll()
    assert run(worker, store)["research"] == "copied"
    [ct_id] = research_series(worker.research, "CT")
    assert worker.research.labels.get(ct_id, set()) == set()


@pytest.mark.parametrize("decision, reason, research_on, outcome", [
    ("CONFIRMED", None, False, "research copy disabled"),
    ("CORRECTED", None, True, "copied by the FIX job"),
    ("REJECTED", None, True, "no reason given"),
    ("CONFIRMED", None, True, "not selected"),
    ("REJECTED", "MISSED_HEMORRHAGE", True, "not selected"),
])
def test_reviews_that_add_nothing_to_research_are_closed(store, source, decision, reason, research_on, outcome):
    worker, _ = setup(store, source, **({"research_select": "none"} if research_on else {}))
    run(worker, store)
    review(store, decision, reason)
    assert file_reviews(worker, store)["research"] == outcome
    assert worker.research is None or worker.research.instances == {}


def test_a_failed_review_copy_is_tried_again_and_filed_once(store, source):
    worker, _, _ = researched_study(store, source)
    review(store, "CONFIRMED")
    store_copy = worker.research.store
    worker.research.store = lambda data: (_ for _ in ()).throw(requests.ConnectionError("research down"))
    pending = file_reviews(worker, store)
    assert (pending["research"], pending["research_attempts"]) == (None, 1)
    assert pending["research_retry_at"] is not None
    worker.research.store = store_copy
    store.conn.execute("UPDATE reviews SET research_retry_at = now()")
    assert file_reviews(worker, store)["research"] == "copied, AI mask confirmed as a draft"
    stored = len(worker.research.instances)
    file_reviews(worker, store)
    assert len(worker.research.instances) == stored

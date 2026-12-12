"""The AI worker: runs the jobs of the job table.

AI job (step 1 to 4): read the CT series from the gateway, check it (plan 2.2), convert it to NIfTI, ask the inference
server for a mask, send the AI SEG (only when the mask is not empty) then the AI SR to the PACS, and copy the case to
the research Orthanc when RESEARCH_SELECT selects it.
FIX job (step 5): a radiologist's corrected SEG sent on by the PACS is never inferred; it is rebuilt on the
de-identified CT and stored on the research Orthanc as "unreviewed", author role "radiologist".
Reviews: a Confirm marks the AI result as a confirmed draft (training labels never come from AI results a radiologist
accepted), a Reject files the CT as a case without hemorrhage to review, or queues it for annotation when the AI missed
one (table reviews, column research).
"""
import io
import logging
import os
import socket
import threading
import time

import highdicom as hd
import numpy as np
import psycopg
import pydicom
import requests

from . import jobs as jobstore
from .clients import Inference, Orthanc, to_bytes
from .contract import FIX_MANUFACTURER, MANUFACTURER
from .deid import anonymize_request, pseudonym, pseudonym_uid
from .ian import IanListener
from .intake import Intake
from .nifti import SeriesSkipped, check_series, series_to_nifti, sort_slices
from .results import ContractError, analyse, build_ai_seg, build_ai_sr

log = logging.getLogger(__name__)

DELIVERY_RETRIES = 3
RETRY_BASE_SECONDS = 30
HEARTBEAT_SECONDS = 10
SWEEP_SECONDS = 30
DRAFT, UNREVIEWED, NO_HEMORRHAGE, NEEDS_ANNOTATION = "draft", "unreviewed", "no-hemorrhage", "needs-annotation"
CASE_LABELS = {DRAFT, UNREVIEWED, "reviewed", NO_HEMORRHAGE, NEEDS_ANNOTATION}


def short(error):
    text = f"{type(error).__name__}: {error}"
    return text if len(text) <= 300 else text[:297] + "..."


def burned_in(datasets):
    return any(str(ds.get("BurnedInAnnotation", "NO")).upper() != "NO" for ds in datasets)


class Worker:
    def __init__(self, config):
        self.config = config
        self.orthanc = Orthanc(config.orthanc_url, config.orthanc_user, config.orthanc_password)
        self.research = Orthanc(config.research_url, config.research_user, config.research_password) \
            if config.research_url else None
        self.inference = Inference(config.ai_segment_url, config.ai_timeout)
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}"
        self.inference_up = False
        self.model_version = None
        self.stop = threading.Event()

    # --- AI job -------------------------------------------------------------------------------------------------

    def series(self, job):
        series = self.orthanc.find(f"/series/{job['orthanc_series_id']}")
        if series is None:
            raise ContractError("the series is no longer on the gateway")
        ids = series["Instances"]
        return ids, [self.orthanc.dataset(i) for i in ids]

    def deliver(self, ds):
        """Store a result on the gateway and C-STORE it to AE AI_RESULTS, with three retries."""
        stored = self.orthanc.store(to_bytes(ds))
        for attempt in range(DELIVERY_RETRIES + 1):
            try:
                self.orthanc.send(self.config.result_modality, [stored["ID"]])
                return
            except requests.RequestException:
                if attempt == DELIVERY_RETRIES:
                    raise
                time.sleep(2 * 4 ** attempt)

    def run_ai(self, store, job):
        instance_ids, datasets = self.series(job)
        check_series(datasets)
        ordered, volume = series_to_nifti(datasets)
        store.step(job, "converted_at")
        started = time.monotonic()
        mask, version = self.inference.segment(volume)
        inference_seconds = time.monotonic() - started
        store.step(job, "inferred_at")
        analysis = analyse(volume, mask, self.config.labels)
        seg = build_ai_seg(ordered, analysis, version)
        sr = build_ai_sr(ordered, seg, analysis, version, self.config.positive_min_ml)
        if seg is not None:
            self.deliver(seg)
        self.deliver(sr)
        store.step(job, "returned_at")
        codes = {label.segment_label: label.code for label in self.config.labels}
        positive = analysis.positive(self.config.positive_min_ml)
        if not store.finish(
                job, "DONE", event="result", slices=len(ordered), model_version=version,
                finding="POSITIVE" if positive else "NEGATIVE", total_volume_ml=analysis.total_ml,
                volumes_ml={codes[name]: ml for name, ml in analysis.volumes_ml.items()},
                seg_series_instance_uid=seg.SeriesInstanceUID if seg is not None else None,
                sr_series_instance_uid=sr.SeriesInstanceUID, error=None):
            log.warning("job %s: lease lost, result left to the other worker", job["id"])
            return
        log.info("job %s: %s %.2f mL, model %s, %d slices, inference %.1f s", job["id"],
                 "POSITIVE" if positive else "NEGATIVE", analysis.total_ml, version, len(ordered), inference_seconds)
        store.set_research(job["id"], self.copy_case(job, instance_ids, datasets, ordered, analysis, version))

    def copy_case(self, job, instance_ids, datasets, ordered, analysis, version):
        """Step 4: de-identified CT and the AI mask as a draft label, for the cases RESEARCH_SELECT selects."""
        if not self.config.research_selected(job["accession_number"]):
            return "not selected"
        try:
            copies, ordered_copies = self.deidentified_ct(instance_ids, datasets, ordered)
            draft = build_ai_seg(ordered_copies, analysis, version)
            self.upload_research(copies, draft, "draft", DraftModel=f"{self.config.model_name} {version}")
            return "copied" if draft is not None else "copied, no draft (empty mask)"
        except Exception as error:
            log.exception("job %s: research copy failed", job["id"])
            return f"failed: {short(error)}"

    # --- research copy, shared by step 4 and step 5 -----------------------------------------------------------

    def deidentified_ct(self, instance_ids, datasets, ordered):
        """Every slice de-identified by the gateway before anything leaves it, in the order of `ordered`."""
        key = self.config.deid_key
        copies = [self.orthanc.anonymize(i, anonymize_request(ds, key)) for i, ds in zip(instance_ids, datasets)]
        by_uid = {ds.SOPInstanceUID: ds for ds in (pydicom.dcmread(io.BytesIO(c)) for c in copies)}
        return copies, [by_uid[pseudonym_uid(ds.SOPInstanceUID, key)] for ds in ordered]

    def upload_research(self, copies, seg, label, ct_labels=None, **metadata):
        """With ct_labels, the CT's case labels become ct_labels, as for a review or a fix of the case."""
        ct_series = None
        for copy in copies:
            ct_series = self.research.store(copy)["ParentSeries"]
        if ct_labels is not None:
            self.label_ct(ct_series, ct_labels)
        if seg is None:
            return
        series = self.research.store(to_bytes(seg))["ParentSeries"]
        self.research.label(series, label)
        for name, value in metadata.items():
            self.research.metadata(series, name, value)

    def upload_ct(self, copies, labels, **metadata):
        """The de-identified CT alone, labelled on its series: a case without a mask to train on or to annotate."""
        series = None
        for copy in copies:
            series = self.research.store(copy)["ParentSeries"]
        self.label_ct(series, labels)
        for name, value in metadata.items():
            self.research.metadata(series, name, value)

    def label_ct(self, series, labels):
        """The latest decision on a case replaces the case labels an earlier one left on its CT."""
        for old in self.research.series_labels(series):
            if old in CASE_LABELS and old not in labels:
                self.research.unlabel(series, old)
        for label in labels:
            self.research.label(series, label)

    # --- FIX job ----------------------------------------------------------------------------------------------

    def run_fix(self, store, job):
        if self.research is None:
            raise SeriesSkipped("research copy disabled (RESEARCH_URL is empty)")
        if not self.config.research_selected(job["accession_number"]):
            raise SeriesSkipped("not selected for research")
        _, [fix, *_] = self.series(job)
        if fix.get("Modality") != "SEG" or fix.get("Manufacturer") != FIX_MANUFACTURER:
            raise SeriesSkipped("not a radiologist fix")
        ct_uid = fix.ReferencedSeriesSequence[0].SeriesInstanceUID
        ct_id = self.orthanc.lookup_series(ct_uid)
        if ct_id is None:
            raise ContractError("the corrected CT series is not on the gateway")
        instance_ids, datasets = self.series({"orthanc_series_id": ct_id})
        if burned_in(datasets):
            raise SeriesSkipped("burned-in annotation on the CT, no research copy")
        ordered, _, _ = sort_slices(datasets)
        copies, ordered_copies = self.deidentified_ct(instance_ids, datasets, ordered)
        key = self.config.deid_key
        reader = pseudonym("reader-", fix.get("ContentCreatorName", ""), key)
        copy = research_seg(fix, ordered, ordered_copies, key, manufacturer=FIX_MANUFACTURER,
                            device_serial_number="slicer", series_description="Radiologist correction",
                            content_label="RADIOLOGIST_FIX",
                            content_description=corrected_ai_seg(fix, key), content_creator_name=reader + "^")
        version = store.model_version_of(ct_uid)
        self.upload_research(copies, copy, UNREVIEWED, ct_labels=(), Author=reader, Role="radiologist",
                             DraftModel=f"{self.config.model_name} {version}" if version else "")
        store.finish(job, "DONE", research="copied", error=None)
        log.info("job %s: radiologist fix stored on the research Orthanc", job["id"])

    # --- reviews ----------------------------------------------------------------------------------------------

    def reviews_once(self, store):
        """File every pending review on the research Orthanc. Returns True when reviews were waiting."""
        pending = store.pending_reviews()
        for review in pending:
            try:
                outcome = self.file_review(store, review)
            except psycopg.Error:
                raise
            except Exception as error:
                attempts = review["research_attempts"] + 1
                if attempts >= self.config.max_attempts:
                    log.exception("review %s: research copy failed after %s attempts", review["id"], attempts)
                    store.file_review(review["id"], f"failed: {short(error)}")
                else:
                    log.warning("review %s: research copy failed (%s), retry", review["id"], short(error))
                    store.retry_review(review["id"], attempts, RETRY_BASE_SECONDS * 2 ** (attempts - 1))
                continue
            log.info("review %s: %s", review["id"], outcome)
            store.file_review(review["id"], outcome)
        return bool(pending)

    def file_review(self, store, review):
        decision, reason = review["decision"], review["reason"]
        if decision == "CORRECTED":
            return "copied by the FIX job"
        if self.research is None:
            return "research copy disabled"
        if decision == "REJECTED" and not reason:
            return "no reason given"
        job = store.ai_job_of(review["study_instance_uid"])
        if job is None:
            return "no AI result"
        if not self.config.research_selected(job["accession_number"]):
            return "not selected"
        instance_ids, datasets = self.series(job)
        if burned_in(datasets):
            return "burned-in annotation on the CT, no research copy"
        ordered, _, _ = sort_slices(datasets)
        copies, ordered_copies = self.deidentified_ct(instance_ids, datasets, ordered)
        key = self.config.deid_key
        reader = pseudonym("reader-", review["reader"], key)
        metadata = {"Author": reader, "Role": "radiologist", "Decision": decision, "Reason": reason or "",
                    "DraftModel": f"{self.config.model_name} {job['model_version']}"}
        if decision == "CONFIRMED" and job["seg_series_instance_uid"]:
            seg_id = self.orthanc.lookup_series(job["seg_series_instance_uid"])
            if seg_id is None:
                raise ContractError("the confirmed AI SEG is not on the gateway")
            _, [seg, *_] = self.series({"orthanc_series_id": seg_id})
            copy = research_seg(seg, ordered, ordered_copies, key, manufacturer=MANUFACTURER,
                                device_serial_number="gateway", series_description="AI hemorrhage confirmed",
                                content_label="AI_CONFIRMED",
                                content_description="AI mask confirmed by a radiologist",
                                content_creator_name=reader + "^")
            self.upload_research(copies, copy, DRAFT, ct_labels=(), **metadata)
            return "copied, AI mask confirmed as a draft"
        if reason == "MISSED_HEMORRHAGE":
            self.upload_ct(copies, [NEEDS_ANNOTATION], **metadata)
            return "copied, needs annotation"
        status = DRAFT if decision == "CONFIRMED" else UNREVIEWED
        self.upload_ct(copies, [NO_HEMORRHAGE, status], **metadata)
        return f"copied, no hemorrhage ({status})"

    def reviews_loop(self):
        leader = False

        def body(store):
            nonlocal leader
            if store is not getattr(body, "store", None):
                body.store, leader = store, False
            if not leader:
                leader = store.conn.execute("SELECT pg_try_advisory_lock(%s) AS ok",
                                            (jobstore.REVIEWS_LOCK,)).fetchone()["ok"]
            return leader and self.reviews_once(store)
        return body

    # --- loops ------------------------------------------------------------------------------------------------

    def run_job(self, store, job):
        log.info("job %s: %s series %s, attempt %s", job["id"], job["kind"], job["series_instance_uid"],
                 job["attempts"])
        try:
            (self.run_fix if job["kind"] == "FIX" else self.run_ai)(store, job)
        except SeriesSkipped as reason:
            log.info("job %s: skipped, %s", job["id"], reason)
            store.finish(job, "SKIPPED", error=str(reason))
        except ContractError as error:
            log.error("job %s: failed, %s", job["id"], error)
            store.finish(job, "FAILED", error=short(error))
        except psycopg.Error:
            raise
        except Exception as error:
            if job["attempts"] >= self.config.max_attempts:
                log.exception("job %s: failed after %s attempts", job["id"], job["attempts"])
                store.finish(job, "FAILED", error=short(error))
            else:
                delay = RETRY_BASE_SECONDS * 2 ** (job["attempts"] - 1)
                log.warning("job %s: attempt %s failed (%s), retry in %s s", job["id"], job["attempts"],
                            short(error), delay)
                store.retry(job, delay, short(error))

    def jobs_loop(self, store):
        job = store.claim(self.config.lease_seconds, self.inference_up)
        if job is None:
            return False
        self.run_job(store, job)
        return True

    def heartbeat_loop(self, store):
        try:
            self.model_version = self.inference.version()
        except Exception as error:
            if self.inference_up:
                log.warning("inference server unreachable: %s", short(error))
            self.model_version = None
        self.inference_up = self.model_version is not None
        store.heartbeat(self.worker_id, self.inference_up, self.model_version)
        self.stop.wait(HEARTBEAT_SECONDS)
        return True

    def intake_loop(self, intake):
        last_sweep = 0.0

        def body(store):
            nonlocal last_sweep
            if intake.jobs is not store:
                # A new connection after an error: the advisory lock went with the old one.
                intake.jobs = store
                intake.leader = False
            store.fail_abandoned(self.config.max_attempts)
            if not intake.lead():
                return False
            busy = intake.poll()
            intake.announced()
            if time.monotonic() - last_sweep >= SWEEP_SECONDS:
                intake.sweep()
                last_sweep = time.monotonic()
            return busy
        return body

    def forever(self, name, body):
        """Run `body(store)` until stopped, on its own connection; reconnect and go on after any error."""
        while not self.stop.is_set():
            try:
                with jobstore.connect(self.config.database_url) as conn:
                    store = jobstore.Jobs(conn)
                    while not self.stop.is_set():
                        if not body(store):
                            self.stop.wait(self.config.poll_seconds)
            except Exception:
                log.exception("%s: error, restarting in 5 s", name)
                self.stop.wait(5)

    def run(self):
        with jobstore.connect(self.config.database_url) as conn:
            jobstore.migrate(conn)
        intake = Intake(self.config, self.orthanc, None)
        threads = [threading.Thread(target=self.forever, args=("heartbeat", self.heartbeat_loop), daemon=True),
                   threading.Thread(target=self.forever, args=("intake", self.intake_loop(intake)), daemon=True),
                   threading.Thread(target=self.forever, args=("reviews", self.reviews_loop()), daemon=True)]
        threads += [threading.Thread(target=self.forever, args=(f"jobs-{n}", self.jobs_loop), daemon=True)
                    for n in range(self.config.workers)]
        for thread in threads:
            thread.start()
        if self.config.ian_listen_port is not None:
            IanListener(self.config).start()
        log.info("worker %s: %s job threads, inference %s, research %s", self.worker_id, self.config.workers,
                 self.config.ai_segment_url, self.config.research_url or "off")
        while not self.stop.is_set():
            self.stop.wait(1)


def research_seg(source, ordered, ordered_copies, key, **descriptive):
    """A SEG rebuilt on the de-identified CT, with the source SEG's segments and keyed-hash UIDs."""
    frames, segments = fix_frames(source, ordered)
    return hd.seg.Segmentation(
        source_images=ordered_copies,
        pixel_array=frames,
        segmentation_type=hd.seg.SegmentationTypeValues.BINARY,
        segment_descriptions=segments,
        series_instance_uid=pseudonym_uid(source.SeriesInstanceUID, key),
        series_number=source.get("SeriesNumber", 950),
        sop_instance_uid=pseudonym_uid(source.SOPInstanceUID, key),
        instance_number=1,
        manufacturer_model_name="ich-triage",
        software_versions=str(source.get("SoftwareVersions", "") or "unknown"),
        **descriptive,
    )


def corrected_ai_seg(fix, key):
    """The fix names the AI SEG it corrects in Content Description (plan 2.4); the copy keeps it, keyed-hashed, so
    fixes of the same AI result stay together and only the key holder can find that SEG in the PACS."""
    uid = str(fix.get("ContentDescription", "") or "").strip()
    if uid and len(uid) <= 64 and all(part.isdigit() for part in uid.split(".")):
        return pseudonym_uid(uid, key)
    return "Radiologist correction"


def fix_frames(fix, ordered):
    """The fix's segments as frames (slice, row, column, segment) on the sorted CT, and their descriptions renumbered
    1..N. Frames are matched to CT slices through the source image references the SEG must carry."""
    seg = hd.seg.Segmentation.from_dataset(fix, copy=False)
    numbers = [item.SegmentNumber for item in fix.SegmentSequence]
    referenced = {source.ReferencedSOPInstanceUID
                  for frame in fix.PerFrameFunctionalGroupsSequence
                  for derivation in frame.get("DerivationImageSequence", [])
                  for source in derivation.get("SourceImageSequence", [])}
    index = {ds.SOPInstanceUID: k for k, ds in enumerate(ordered)}
    if not referenced or not referenced <= set(index):
        raise ContractError("the fix SEG does not reference the slices of its CT series")
    if (fix.Rows, fix.Columns) != (ordered[0].Rows, ordered[0].Columns):
        raise ContractError(f"the fix SEG is {fix.Rows}x{fix.Columns}, its CT {ordered[0].Rows}x{ordered[0].Columns}")
    uids = sorted(referenced, key=index.get)
    # Slicer's exporter (dcmqi) leaves out Spatial Locations Preserved; the fix is drawn on its CT's own grid, which
    # the size check above and the slice references stand for.
    pixels = seg.get_pixels_by_source_instance(source_sop_instance_uids=uids, segment_numbers=numbers,
                                               combine_segments=False, ignore_spatial_locations=True)
    frames = np.zeros((len(ordered), ordered[0].Rows, ordered[0].Columns, len(numbers)), np.uint8)
    frames[[index[u] for u in uids]] = pixels > 0
    segments = []
    for n, item in enumerate(fix.SegmentSequence, start=1):
        description = hd.seg.SegmentDescription.from_dataset(item, copy=True)
        description.SegmentNumber = n
        segments.append(description)
    return frames, segments

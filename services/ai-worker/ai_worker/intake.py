"""Intake: follows the change log of the gateway Orthanc and keeps the job table in step with it.

The change log lives in Orthanc's PostgreSQL index, so a series that arrived while the worker was down is still seen.
NewSeries creates the job. An Instance Availability Notification from the PACS (see ian.py) makes it ready as soon
as the gateway holds every announced instance; StableSeries makes it ready otherwise. Orthanc forgets a series that was not yet stable when it
restarts, so a job still waiting after SWEEP_AFTER_SECONDS without a new instance is made ready by the sweep.
Only one worker runs intake at a time (advisory lock); every step can be repeated without harm.
"""
import logging
from datetime import datetime, timezone

from .contract import FIX_MANUFACTURER, MANUFACTURER
from .jobs import INTAKE_LOCK

log = logging.getLogger(__name__)

ANNOUNCEMENT_TTL_SECONDS = 86_400


def orthanc_time(value):
    """Orthanc's "20261202T101500" timestamps, in UTC as the container clock."""
    return datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc) if value else None


def dicom_datetime(date, time):
    if not date:
        return None
    try:
        return datetime.strptime(date + (time or "000000").split(".")[0].ljust(6, "0"), "%Y%m%d%H%M%S")
    except ValueError:
        return None


def series_info(orthanc, series_id):
    series = orthanc.find(f"/series/{series_id}")
    if series is None:
        return None
    tags = series["MainDicomTags"]
    if "Manufacturer" not in tags and series.get("Instances"):
        tags = {**orthanc.get(f"/instances/{series['Instances'][0]}/simplified-tags"), **tags}
    study = orthanc.get(f"/studies/{series['ParentStudy']}")["MainDicomTags"]
    return {
        "series": series,
        "modality": tags.get("Modality", ""),
        "manufacturer": tags.get("Manufacturer", ""),
        "series_uid": tags["SeriesInstanceUID"],
        "study_uid": study["StudyInstanceUID"],
        "accession": study.get("AccessionNumber") or None,
        "study_datetime": dicom_datetime(study.get("StudyDate"), study.get("StudyTime")),
        "last_update": orthanc_time(series.get("LastUpdate")),
    }


class Intake:
    def __init__(self, config, orthanc, jobs, now=lambda: datetime.now(timezone.utc)):
        self.config = config
        self.orthanc = orthanc
        self.jobs = jobs
        self.now = now
        self.leader = False

    def lead(self):
        if not self.leader:
            self.leader = self.jobs.conn.execute(
                "SELECT pg_try_advisory_lock(%s) AS ok", (INTAKE_LOCK,)).fetchone()["ok"]
            if self.leader:
                log.info("intake: this worker follows the Orthanc change log")
        return self.leader

    def register(self, series_id, received_at=None):
        info = series_info(self.orthanc, series_id)
        if info is None:
            return None
        if info["manufacturer"] == MANUFACTURER:
            return None
        if info["modality"] == "SEG" and info["manufacturer"] == FIX_MANUFACTURER:
            kind = "FIX"
        elif info["modality"] == "CT":
            kind = "AI"
        else:
            self.jobs.skip_unregistered(info["series_uid"], series_id, info["study_uid"], info["accession"],
                                        f"modality {info['modality'] or 'missing'}, not CT")
            return None
        job = self.jobs.register(kind, info["series_uid"], series_id, info["study_uid"], info["accession"],
                                 info["study_datetime"], received_at)
        log.info("intake: %s job %s for series %s", kind, job["id"], info["series_uid"])
        return info

    def stable(self, series_id):
        info = series_info(self.orthanc, series_id)
        if info is None:
            return
        job = self.jobs.mark_ready(series_id, info["last_update"])
        if job is None and not self.jobs.conn.execute(
                "SELECT 1 FROM jobs WHERE orthanc_series_id = %s", (series_id,)).fetchone():
            # NewSeries came before the cursor started (first start of the worker)
            if self.register(series_id):
                self.jobs.mark_ready(series_id, info["last_update"])

    def announced(self):
        """Make ready every waiting job whose series the PACS announced and the gateway now holds in full."""
        for job in self.jobs.announced_waiting():
            series = self.orthanc.find(f"/series/{job['orthanc_series_id']}")
            if series and len(series["Instances"]) >= job["announced_instances"]:
                log.info("intake: job %s ready by IAN (%d instances)", job["id"], len(series["Instances"]))
                self.jobs.mark_ready(job["orthanc_series_id"], orthanc_time(series.get("LastUpdate")))

    def poll(self):
        """Process the next page of the change log. Returns True when more changes are waiting."""
        cursor = self.jobs.cursor()
        if cursor is None:
            cursor = self.orthanc.get("/changes", last="")["Last"]
            self.jobs.save_cursor(cursor)
            log.info("intake: first start, following changes after %s", cursor)
        page = self.orthanc.get("/changes", since=cursor, limit=100)
        for change in page["Changes"]:
            if change["ResourceType"] == "Series":
                if change["ChangeType"] == "NewSeries":
                    self.register(change["ID"], orthanc_time(change.get("Date")))
                elif change["ChangeType"] == "StableSeries":
                    self.stable(change["ID"])
            self.jobs.save_cursor(change["Seq"])
        if page["Changes"]:
            self.jobs.save_cursor(page["Last"])
        return not page["Done"]

    def sweep(self):
        self.jobs.forget_announcements(ANNOUNCEMENT_TTL_SECONDS)
        for job in self.jobs.waiting():
            series = self.orthanc.find(f"/series/{job['orthanc_series_id']}")
            last_update = orthanc_time(series.get("LastUpdate")) if series else None
            if series is None or (self.now() - last_update).total_seconds() >= self.config.sweep_after:
                log.warning("intake: job %s ready by sweep (no stable event)", job["id"])
                self.jobs.mark_ready(job["orthanc_series_id"], last_update)

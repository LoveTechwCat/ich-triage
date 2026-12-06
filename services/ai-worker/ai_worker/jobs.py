"""Job table in PostgreSQL: one row per received series, from its first instance to its result.

A job is QUEUED from the first instance, becomes ready on the stable event (or after a silence, if the event was
lost), is claimed with a lease, and ends DONE, FAILED or SKIPPED. A lease that runs out (worker or Orthanc restart)
puts the job back, so every job ends exactly once. Each change is announced on channel ai_events for the Triage API.
"""
import json
import uuid
from importlib import resources

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

CHANNEL = "ai_events"
TERMINAL = ("DONE", "FAILED", "SKIPPED")
SCHEMA_LOCK = 7_201_001
INTAKE_LOCK = 7_201_002
REVIEWS_LOCK = 7_201_003


def connect(url):
    return psycopg.connect(url, autocommit=True, row_factory=dict_row)


def migrate(conn):
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK,))
        conn.execute(resources.files(__package__).joinpath("schema.sql").read_text())


def notify(conn, job, event="state"):
    if job and job["kind"] == "AI":
        conn.execute("SELECT pg_notify(%s, %s)",
                     (CHANNEL, json.dumps({"event": event, "study": job["study_instance_uid"]})))


class Jobs:
    def __init__(self, conn):
        self.conn = conn

    def register(self, kind, series_uid, orthanc_id, study_uid, accession, study_datetime, received_at):
        """Create the job of a newly received series.

        A finished job starts over only when Orthanc holds the series under a new ID (it was deleted, then received
        again). The same NewSeries read twice (a restart before the cursor was saved, a second intake) changes nothing.
        """
        job = self.conn.execute(
            """INSERT INTO jobs AS j (kind, series_instance_uid, orthanc_series_id, study_instance_uid,
                                      accession_number, study_datetime, received_at)
               VALUES (%s, %s, %s, %s, %s, %s, coalesce(%s, now()))
               ON CONFLICT (series_instance_uid) DO UPDATE SET
                   orthanc_series_id = EXCLUDED.orthanc_series_id,
                   state = CASE WHEN j.state IN ('DONE', 'FAILED', 'SKIPPED')
                                 AND j.orthanc_series_id <> EXCLUDED.orthanc_series_id THEN 'QUEUED' ELSE j.state END,
                   ready_at = CASE WHEN j.state IN ('DONE', 'FAILED', 'SKIPPED')
                                    AND j.orthanc_series_id <> EXCLUDED.orthanc_series_id THEN NULL ELSE j.ready_at END,
                   attempts = CASE WHEN j.state IN ('DONE', 'FAILED', 'SKIPPED')
                                    AND j.orthanc_series_id <> EXCLUDED.orthanc_series_id THEN 0 ELSE j.attempts END,
                   error = CASE WHEN j.orthanc_series_id <> EXCLUDED.orthanc_series_id THEN NULL ELSE j.error END,
                   updated_at = CASE WHEN j.orthanc_series_id <> EXCLUDED.orthanc_series_id THEN now() ELSE j.updated_at END
               RETURNING *""",
            (kind, series_uid, orthanc_id, study_uid, accession, study_datetime, received_at)).fetchone()
        notify(self.conn, job)
        return job

    def skip_unregistered(self, series_uid, orthanc_id, study_uid, accession, reason):
        job = self.conn.execute(
            """INSERT INTO jobs (kind, series_instance_uid, orthanc_series_id, study_instance_uid, accession_number,
                                 state, error, finished_at)
               VALUES ('AI', %s, %s, %s, %s, 'SKIPPED', %s, now())
               ON CONFLICT (series_instance_uid) DO NOTHING RETURNING *""",
            (series_uid, orthanc_id, study_uid, accession, reason)).fetchone()
        notify(self.conn, job)

    def mark_ready(self, orthanc_id, last_instance_at):
        """The series is complete. A finished job runs again only when the series changed since: the PACS sent it
        again. A second readiness signal for the same instances (the stable event after an IAN) changes nothing."""
        job = self.conn.execute(
            """UPDATE jobs SET
                   ready_at = now(), stable_at = now(), last_instance_at = %(at)s,
                   state = CASE WHEN state IN ('DONE', 'FAILED') THEN 'QUEUED' ELSE state END,
                   attempts = CASE WHEN state IN ('DONE', 'FAILED') THEN 0 ELSE attempts END,
                   updated_at = now()
               WHERE orthanc_series_id = %(id)s AND state <> 'SKIPPED'
                 AND (ready_at IS NULL
                      OR (state IN ('DONE', 'FAILED')
                          AND (%(at)s::timestamptz IS NULL OR last_instance_at IS NULL
                               OR %(at)s::timestamptz > last_instance_at)))
               RETURNING *""",
            {"at": last_instance_at, "id": orthanc_id}).fetchone()
        notify(self.conn, job)
        return job

    def announce(self, instances_per_series):
        for series_uid, instances in instances_per_series.items():
            self.conn.execute(
                """INSERT INTO ian_series (series_instance_uid, instances) VALUES (%s, %s)
                   ON CONFLICT (series_instance_uid) DO UPDATE SET instances = EXCLUDED.instances, announced_at = now()""",
                (series_uid, instances))

    def announced_waiting(self):
        """Waiting jobs whose series the PACS has announced, with the announced instance count."""
        return self.conn.execute(
            """SELECT j.*, i.instances AS announced_instances FROM jobs j
               JOIN ian_series i USING (series_instance_uid)
               WHERE j.state = 'QUEUED' AND j.ready_at IS NULL ORDER BY j.received_at""").fetchall()

    def forget_announcements(self, older_than_seconds):
        self.conn.execute("DELETE FROM ian_series WHERE announced_at < now() - make_interval(secs => %s)",
                          (older_than_seconds,))

    def waiting(self):
        return self.conn.execute(
            "SELECT * FROM jobs WHERE state = 'QUEUED' AND ready_at IS NULL ORDER BY received_at").fetchall()

    def claim(self, lease_seconds, inference_up):
        """Take the oldest ready job, or one whose lease ran out. AI jobs wait while the inference server is down."""
        token = uuid.uuid4()
        job = self.conn.execute(
            """UPDATE jobs SET state = 'RUNNING', attempts = attempts + 1, claim_token = %(token)s,
                   lease_until = now() + make_interval(secs => %(lease)s), started_at = now(),
                   converted_at = NULL, inferred_at = NULL, returned_at = NULL, updated_at = now()
               WHERE id = (SELECT id FROM jobs
                           WHERE ready_at <= now()
                             AND (state = 'QUEUED' OR (state = 'RUNNING' AND lease_until < now()))
                             AND (kind = 'FIX' OR %(up)s)
                           ORDER BY ready_at, id LIMIT 1 FOR UPDATE SKIP LOCKED)
               RETURNING *""",
            {"token": token, "lease": lease_seconds, "up": inference_up}).fetchone()
        notify(self.conn, job)
        return job

    def fail_abandoned(self, max_attempts):
        """Jobs whose lease ran out on their last attempt: a job that kills its worker must not loop."""
        for job in self.conn.execute(
                """UPDATE jobs SET state = 'FAILED', error = 'the worker stopped during every attempt',
                       finished_at = now(), claim_token = NULL, updated_at = now()
                   WHERE state = 'RUNNING' AND lease_until < now() AND attempts >= %s RETURNING *""",
                (max_attempts,)).fetchall():
            notify(self.conn, job)

    def step(self, job, column):
        self.conn.execute(f"UPDATE jobs SET {column} = now() WHERE id = %s AND claim_token = %s",
                          (job["id"], job["claim_token"]))

    def finish(self, job, state, event="state", **fields):
        """End a claimed job. Returns False when the lease was lost to another worker, which then owns the job."""
        if "volumes_ml" in fields:
            fields["volumes_ml"] = Jsonb(fields["volumes_ml"])
        columns = "".join(f", {name} = %({name})s" for name in fields)
        done = self.conn.execute(
            f"""UPDATE jobs SET state = %(state)s, finished_at = now(), claim_token = NULL, lease_until = NULL,
                    updated_at = now(){columns}
                WHERE id = %(id)s AND claim_token = %(token)s RETURNING *""",
            {**fields, "state": state, "id": job["id"], "token": job["claim_token"]}).fetchone()
        notify(self.conn, done, event)
        return done is not None

    def retry(self, job, delay_seconds, error):
        self.conn.execute(
            """UPDATE jobs SET state = 'QUEUED', ready_at = now() + make_interval(secs => %s), error = %s,
                   claim_token = NULL, lease_until = NULL, updated_at = now()
               WHERE id = %s AND claim_token = %s""",
            (delay_seconds, error, job["id"], job["claim_token"]))
        notify(self.conn, job)

    def set_research(self, job_id, research):
        self.conn.execute("UPDATE jobs SET research = %s WHERE id = %s", (research, job_id))

    def model_version_of(self, series_uid):
        row = self.conn.execute("SELECT model_version FROM jobs WHERE series_instance_uid = %s",
                                (series_uid,)).fetchone()
        return row["model_version"] if row else None

    def pending_reviews(self, limit=20):
        """Reviews not yet filed on the research Orthanc, oldest first, leaving out those waiting for a retry."""
        return self.conn.execute(
            """SELECT * FROM reviews WHERE research IS NULL
                   AND (research_retry_at IS NULL OR research_retry_at <= now())
               ORDER BY id LIMIT %s""", (limit,)).fetchall()

    def file_review(self, review_id, research):
        self.conn.execute("UPDATE reviews SET research = %s, research_retry_at = NULL WHERE id = %s",
                          (research, review_id))

    def retry_review(self, review_id, attempts, delay_seconds):
        self.conn.execute(
            """UPDATE reviews SET research_attempts = %s, research_retry_at = now() + make_interval(secs => %s)
               WHERE id = %s""", (attempts, delay_seconds, review_id))

    def ai_job_of(self, study_uid):
        """The finished AI job that speaks for a study: a positive result first, then the newest."""
        return self.conn.execute(
            """SELECT * FROM jobs WHERE kind = 'AI' AND state = 'DONE' AND study_instance_uid = %s
               ORDER BY finding = 'POSITIVE' DESC, finished_at DESC LIMIT 1""", (study_uid,)).fetchone()

    def cursor(self):
        row = self.conn.execute("SELECT last_change FROM intake_cursor WHERE id = 1").fetchone()
        return row["last_change"] if row else None

    def save_cursor(self, last_change):
        self.conn.execute(
            """INSERT INTO intake_cursor (id, last_change) VALUES (1, %s)
               ON CONFLICT (id) DO UPDATE SET last_change = EXCLUDED.last_change""", (last_change,))

    def heartbeat(self, worker_id, inference_up, model_version):
        self.conn.execute(
            """INSERT INTO worker_status (worker_id, updated_at, inference_up, model_version)
               VALUES (%s, now(), %s, %s)
               ON CONFLICT (worker_id) DO UPDATE SET updated_at = now(), inference_up = EXCLUDED.inference_up,
                   model_version = EXCLUDED.model_version""",
            (worker_id, inference_up, model_version))

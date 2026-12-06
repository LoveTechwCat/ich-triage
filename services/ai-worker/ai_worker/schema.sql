-- Database "ai", owned by role ai_worker. Applied by the worker at start; every statement can run again.

CREATE TABLE IF NOT EXISTS jobs (
    id                      bigserial PRIMARY KEY,
    kind                    text NOT NULL CHECK (kind IN ('AI', 'FIX')),
    series_instance_uid     text NOT NULL UNIQUE,
    orthanc_series_id       text NOT NULL,
    study_instance_uid      text NOT NULL,
    accession_number        text,
    study_datetime          timestamp,
    state                   text NOT NULL DEFAULT 'QUEUED'
                            CHECK (state IN ('QUEUED', 'RUNNING', 'DONE', 'FAILED', 'SKIPPED')),
    -- NULL while instances may still arrive; set by the stable event or the sweep, and pushed back for a retry.
    ready_at                timestamptz,
    attempts                integer NOT NULL DEFAULT 0,
    claim_token             uuid,
    lease_until             timestamptz,
    received_at             timestamptz NOT NULL DEFAULT now(),
    last_instance_at        timestamptz,
    stable_at               timestamptz,
    started_at              timestamptz,
    converted_at            timestamptz,
    inferred_at             timestamptz,
    returned_at             timestamptz,
    finished_at             timestamptz,
    slices                  integer,
    model_version           text,
    finding                 text CHECK (finding IN ('POSITIVE', 'NEGATIVE')),
    total_volume_ml         double precision,
    volumes_ml              jsonb,
    seg_series_instance_uid text,
    sr_series_instance_uid  text,
    research                text,
    error                   text,
    updated_at              timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jobs_study ON jobs (study_instance_uid);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs (ready_at) WHERE state IN ('QUEUED', 'RUNNING');
CREATE INDEX IF NOT EXISTS jobs_orthanc ON jobs (orthanc_series_id);

CREATE TABLE IF NOT EXISTS reviews (
    id                  bigserial PRIMARY KEY,
    study_instance_uid  text NOT NULL,
    decision            text NOT NULL CHECK (decision IN ('CONFIRMED', 'REJECTED', 'CORRECTED')),
    reader              text NOT NULL,
    fix_series_uid      text,
    comment             text,
    at                  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS reviews_study ON reviews (study_instance_uid, at DESC);
-- REJECTED names what the AI got wrong: a positive with no hemorrhage, or a negative that missed one.
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS reason text CHECK (reason IN ('NO_HEMORRHAGE', 'MISSED_HEMORRHAGE'));
-- What the AI worker filed on the research Orthanc for the review; NULL while it is still to do.
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS research text;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS research_attempts integer NOT NULL DEFAULT 0;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS research_retry_at timestamptz;
CREATE INDEX IF NOT EXISTS reviews_research ON reviews (id) WHERE research IS NULL;

CREATE TABLE IF NOT EXISTS worker_status (
    worker_id       text PRIMARY KEY,
    updated_at      timestamptz NOT NULL,
    inference_up    boolean NOT NULL,
    model_version   text
);

-- Instance Availability Notifications from the PACS: how many instances each series has, sent once the export
-- association is over. A waiting job is ready as soon as the gateway holds that many.
CREATE TABLE IF NOT EXISTS ian_series (
    series_instance_uid text PRIMARY KEY,
    instances           integer NOT NULL,
    announced_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS intake_cursor (
    id          integer PRIMARY KEY CHECK (id = 1),
    last_change bigint NOT NULL
);

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'triage_api') THEN
        GRANT SELECT ON jobs, worker_status TO triage_api;
        GRANT SELECT, INSERT ON reviews TO triage_api;
        GRANT USAGE ON SEQUENCE reviews_id_seq TO triage_api;
    END IF;
END $$;

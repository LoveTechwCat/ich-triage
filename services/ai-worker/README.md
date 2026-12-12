# AI worker

## Purpose

Turns each CT series the PACS exports into AI results, and sends radiologist fixes on to research. For each job it reads the series from the gateway Orthanc, checks it, converts it to one NIfTI volume, asks the inference server for a mask, and sends a DICOM SEG and an SR back to the PACS. It writes every job's state to PostgreSQL, where the [Triage API](../triage-api) reads it.

## Architecture block

AI inference layer, VLAN 30 (the "task orchestrator" in the report). Holds no PACS credentials: it reaches the PACS only through the gateway's C-STORE to AE `AI_RESULTS`. Design: [Flow 2](https://jikei25.github.io/ich-architecture/index.html#flow-triage), [D11](https://jikei25.github.io/ich-architecture/decisions.html#d11), [the call to MONAI Label](https://jikei25.github.io/ich-architecture/slicer.html#servers). Contract with the Clinical side: implementation plan, section 2; work items A2–A4 and A7–A9.

## Interfaces

| Direction | Protocol | Content |
|---|---|---|
| In from gateway | Orthanc REST: `/changes`, `/series`, `/instances/{id}/file` | New and stable series; the CT slices |
| Out to inference | `POST {AI_SEGMENT_URL}?output=image`, multipart `file=volume.nii.gz`; `GET /info/` | NIfTI volume (int16 HU, RAS affine); model version for the health report |
| In from inference | HTTP response | Mask on the same grid, values from the label table, `descrip` "hemorrhage <version>" |
| Out to PACS, via gateway | Orthanc REST `POST /instances`, then `/modalities/pacs/store` (C-STORE to `AI_RESULTS`) | AI SEG (series 900) then AI SR (series 901) |
| Out to research | Orthanc REST on the research Orthanc | De-identified CT, AI draft (`draft`), radiologist fix (`unreviewed`, role `radiologist`), the radiologist's review: confirmed AI mask (`draft`, `Decision=CONFIRMED`), CT without hemorrhage (`no-hemorrhage`), CT to annotate (`needs-annotation`) |
| In from Triage API | PostgreSQL table `reviews` | The radiologist's Confirm and Reject, filed on the research Orthanc once (column `research`) |
| In from PACS | DICOM N-CREATE, Instance Availability Notification, called AE `AI_WORKER`, calling AE `DCM4CHEE` only, port 11115 | The instances of the study, sent after each export to the gateway |
| Out to Triage API | PostgreSQL database `ai`, `NOTIFY ai_events` | Job state, result, timings; worker heartbeat with inference status |

### Results (plan 2.3)

- Every finished job sends one SR; a SEG is sent only when the mask has at least one voxel, because a SEG cannot have zero segments. The SEG goes first, so the SR never points to a missing SEG.
- SEG: one BINARY, AUTOMATIC segment per label present, numbered 1..N in label table order; Segment Label from the table; Manufacturer `medical-ai`, model `ich-segmentation`, Software Versions = model version, description `AI hemorrhage <version>`.
- SR (Comprehensive SR, TID 1500): one group per SEG segment with Tracking Identifier = Segment Label and its volume in `ml`; group `All hemorrhage` with the total and `ICH suspected` Yes/No (Yes when total ≥ `ICH_POSITIVE_MIN_ML`). The SR is read back by the Slicer module's `parse_ai_report` without change.
- UIDs come from the CT series UID, `ich-segmentation`, the model version and the object, so a rerun with the same model replaces the result.
- Label table (`AI_LABEL_TABLE`): `binary` (1 = Hemorrhage) until the AI team delivers theirs; `subtypes` is the CT-ICH placeholder (1 IVH, 2 IPH, 3 SAH, 4 EDH, 5 SDH). Every subtype segment uses the SNOMED type Hemorrhage; the viewer matches by label. A mask value outside the table fails the job.

### Jobs (A3)

One row per series in table `jobs`, keyed by Series Instance UID, so the same series twice gives one row. The worker follows Orthanc's change log, which lives in Orthanc's PostgreSQL index, so nothing that arrived while the worker was down is missed:

- `NewSeries`: a CT series gets an AI job (QUEUED); a SEG from `ich-triage-slicer` gets a FIX job; any other modality is recorded as SKIPPED; the worker's own SEG and SR are ignored.
- An IAN from the PACS ([`ian.py`](ai_worker/ian.py)) makes the job ready as soon as the gateway holds every instance it lists for the series. The PACS sends it right after the export association ends (about 30 ms on the local stack), so the job does not wait for `StableAge`, and a series with missing instances is not run early. Announcements are kept in table `ian_series` for a day.
- `StableSeries` (no new instance for 3 s, `StableAge` of the gateway) makes the job ready when no IAN came. Orthanc forgets unstable series when it restarts, so a sweep makes ready any job without a new instance for `SWEEP_AFTER_SECONDS`.
- A job is claimed with a lease (`JOB_LEASE_SECONDS`). If the worker or Orthanc stops mid-job, the lease runs out and the job runs again; only the holder of the current lease can finish it, and the fixed UIDs make a repeated delivery harmless. A failed attempt is retried after 30 s, then 60 s; after `MAX_ATTEMPTS` the job is FAILED. A job whose worker died on every attempt is FAILED too.
- AI jobs wait while the inference server is down, so a pause never turns studies into failures.
- A series the PACS sends again (stable again after it ended, with a newer last instance) runs again; a second readiness signal for the same instances (the stable event after an IAN) does not.

States: QUEUED, RUNNING, DONE, FAILED, SKIPPED. Only intake runs on one worker at a time (advisory lock); any number of workers can run jobs.

### Research copy (A7) and fix forwarding (A8)

- `RESEARCH_SELECT` (decision 7.5): `all`, `none` (default) or accession numbers. A case not selected leaves nothing on the research Orthanc.
- Fail closed: the worker refuses to start when `RESEARCH_URL` is set and `DEID_KEY` is empty; a series with burned-in annotation is skipped before anything else.
- Each slice is de-identified by the gateway (basic profile; Study, Series, SOP Instance and Frame of Reference UIDs and the patient replaced by an HMAC of `DEID_KEY`) before anything is sent. The mask is rebuilt as a SEG on the de-identified slices, so it references them.
- A radiologist fix is never inferred. It is matched to its CT by the source image references in the fix, rebuilt on the de-identified CT (copied too), and stored as `unreviewed` with `Role=radiologist`, `Author` = a keyed pseudonym of the reader, and `DraftModel` = the model of the AI result it corrects. If `RESEARCH_URL` is empty, or `RESEARCH_SELECT` does not select the case, the fix job is SKIPPED.

### Reviews to research

A thread (one worker at a time, advisory lock) files each new row of table `reviews` on the research Orthanc, with the de-identified CT, `Role=radiologist`, `Author` = the reader's keyed pseudonym, `Decision`, `Reason` and `DraftModel`:

| Review | Research Orthanc | Use |
|---|---|---|
| CONFIRMED, positive | The AI SEG rebuilt on the de-identified CT, label `draft`, `Decision=CONFIRMED` | A draft a radiologist accepted, the one annotators open; never a training label by itself, because the model must not learn its own accepted output |
| CONFIRMED, negative | The CT, labels `no-hemorrhage` and `draft` | The same rule: a negative the AI and the radiologist agree on, still to be labelled |
| REJECTED `NO_HEMORRHAGE` | The CT, labels `no-hemorrhage` and `unreviewed` | The radiologist overruled the AI: a case without hemorrhage to review, an empty label once reviewed |
| REJECTED `MISSED_HEMORRHAGE` | The CT, label `needs-annotation` | A hemorrhage the AI missed: first in the annotation queue of MONAI Label |
| CORRECTED | Nothing here | The FIX job already copies the correction |

The latest decision on a case wins: its case labels replace those an earlier review left on the CT, and a confirmed AI mask or a fix clears them, since the SEG then speaks for the case. A review of a case that `RESEARCH_SELECT` does not select is closed as `not selected` and copies nothing. The outcome goes to `reviews.research`. A failed copy is tried again after 30 s and 60 s, then recorded as `failed: ...`. The UIDs are keyed hashes, so a copy made twice is the same copy. The research Orthanc must declare `Decision` and `Reason` in `UserMetadata`.

### Settings

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | required | `postgresql://ai_worker:...@host:5432/ai` |
| `ORTHANC_URL`, `ORTHANC_USER`, `ORTHANC_PASSWORD` | `http://orthanc:8042`, `ai` | Gateway REST |
| `RESULT_MODALITY` | `pacs` | Orthanc modality for AE `AI_RESULTS` |
| `AI_SEGMENT_URL` | required | `http://monai:8000/infer/hemorrhage_approved` or the mock AI |
| `AI_TIMEOUT_SECONDS` | 600 | Inference timeout |
| `AI_LABEL_TABLE` | `binary` | `binary` or `subtypes` |
| `ICH_POSITIVE_MIN_ML` | 0.1 | POSITIVE threshold (decision 7.2) |
| `RESEARCH_URL`, `RESEARCH_USER`, `RESEARCH_PASSWORD` | empty | Research Orthanc; empty disables every copy |
| `DEID_KEY` | empty | Key of the keyed hash; required with `RESEARCH_URL` |
| `RESEARCH_SELECT` | `none` | Cases copied to research: AI draft, reviews and radiologist fixes |
| `WORKER_THREADS`, `POLL_SECONDS` | 1, 1 | Job threads, idle poll |
| `IAN_LISTEN_PORT`, `IAN_AE_TITLE`, `IAN_CALLING_AETS` | empty (off), `AI_WORKER`, `DCM4CHEE` | IAN receiver: port, called AE, calling AE titles accepted |
| `SWEEP_AFTER_SECONDS`, `JOB_LEASE_SECONDS`, `MAX_ATTEMPTS` | 180, 900, 3 | Job table timing |

## Timings (A9)

`ai-worker timings [--since <ISO time>]` prints, for each finished AI job and as median and worst: export (study time to first instance on the gateway; only meaningful for the CT-ICH loader, which stamps the load time in UTC), stable wait, queue, conversion, inference, return (mask to SR stored by the PACS) and total (last CT instance on the gateway to SR stored by the PACS). In staging: `docker compose -f deploy/staging/gateway/docker-compose.yml exec ai-worker ai-worker timings`.

## Tests

```bash
cd services/ai-worker
python -m pip install ".[test]"
TEST_DATABASE_URL=postgresql://postgres:test@localhost:5432/test python -m pytest
```

`TEST_DATABASE_URL` must name a database the tests may wipe; without it the job table, intake and worker tests are skipped. The CT comes from the CT-ICH loader in [`deploy/staging/tools`](../../deploy/staging/tools), so the checks follow its pixel layout; [`tests/fakes.py`](tests/fakes.py) stands in for both Orthancs and the inference server, and `test_mock_ai.py` runs the real mock AI over HTTP.

## Layout

```
ai_worker/
  contract.py   values of plan 2.3: series numbers, descriptions, label tables, SR codes
  nifti.py      series checks (plan 2.2) and DICOM to NIfTI
  results.py    mask analysis, AI SEG and SR
  deid.py       keyed-hash UIDs and the Orthanc anonymize request
  clients.py    gateway and research Orthanc, inference server
  schema.sql    database ai: jobs, reviews, worker_status, intake_cursor
  jobs.py       job table: register, ready, claim with lease, finish, notify
  intake.py     Orthanc change log and sweep
  worker.py     AI and FIX jobs, research copy, reviews to research, threads
  timings.py    A9 report
```

## Status

Runs in the staging gateway project. Checked on 2026-12-02 against Orthanc 26.9.1 and PostgreSQL 17 in Docker, with the mock AI, a stub `AI_RESULTS` SCP and a research Orthanc: a positive and a negative case, a store from an unknown AE (refused), Orthanc restarted before the stable event (job made ready by the sweep), a case sent again (same UIDs, result replaced) and a radiologist fix. The Slicer module's SR parser read every SR as intended. Not yet run against dcm4chee or the real model.

## Next steps

- M5: switch `AI_LABEL_TABLE` to the AI team's label table once it arrives.
- Priority flag to HIS/RIS (HL7 ORU) is out of scope for now.

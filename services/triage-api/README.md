# Triage API (AI results service)

## Purpose

Gives the ICH Triage module in 3D Slicer the AI state of each study, so the worklist can put suspected hemorrhages first, and records the radiologist's decision on the AI result. It reads the job table the [AI worker](../ai-worker) writes and pushes changes as Server-Sent Events.

## Architecture block

AI results database and priority flag, used by the clinical viewer. Design: [Flow 2](https://jikei25.github.io/ich-architecture/index.html#flow-triage), [viewer requirements (D10)](https://jikei25.github.io/ich-architecture/decisions.html#d10), [what the Slicer module needs](https://jikei25.github.io/ich-architecture/slicer.html#module). Contract with the Clinical side: implementation plan, section 2.5 (work item A6; built by the AI side, decision 7.1).

## Interfaces

Base URL `http://<GATEWAY_HOST>:8090/api/v1`. The published contract is [`openapi.json`](openapi.json); a test fails when it no longer matches the code (regenerate with `python -m triage_api openapi > openapi.json`).

| Method and path | Returns |
|---|---|
| `GET /health` | `{status, worker, inference, modelVersion}`; 503 with status `down` when the database cannot be reached |
| `GET /studies?since=<ISO time>&limit=` | StudyResult list, newest first; `since` keeps studies whose AI record or review changed at or after that time; `limit` 1–500, default 100 |
| `GET /studies/{studyUid}` | One StudyResult; 404 when the AI never received the study |
| `POST /studies/{studyUid}/review` | Body `{decision, reader, fixSeriesUid?, reason?, comment?}`; returns the StudyResult. 404 as above, 409 unless the state is DONE or when `reason` does not fit the finding, 422 when `fixSeriesUid` is missing with CORRECTED or `reason` with REJECTED, or either is given with another decision |
| `GET /metrics?since=<ISO time>` | Studies by finding and state, critical studies, positive studies per subtype, the latest review per study (CONFIRMED, CORRECTED, NO_HEMORRHAGE, MISSED_HEMORRHAGE) and their rates, and latency: AI (last CT instance on the gateway to the result) and study received to first review, for positive and negative studies (n, median, p90, max) |
| `GET /events` | SSE: `result` (a StudyResult that reached DONE), `state` (a StudyResult whose state or review changed), `heartbeat` (the health body, on connect and every 15 s) |

StudyResult fields are those of plan 2.5. Rules the API applies:

- `finding`, `priority`, volumes, model version and series UIDs are set only when the state is DONE; `priority` is CRITICAL for POSITIVE when the total volume reaches `CRITICAL_MIN_ML` or a subtype in `CRITICAL_SUBTYPES` has a volume, otherwise URGENT for POSITIVE, and ROUTINE for NEGATIVE. FAILED and SKIPPED carry the reason in `error` and never a finding.
- A study with several series is represented by one of them: a POSITIVE result first, then a series still QUEUED or RUNNING, then a NEGATIVE result, then FAILED, then SKIPPED. `seriesInstanceUid` names that series.
- `review` is the latest review (`decision`, `reader`, `at`, `fixSeriesUid` with CORRECTED, `reason` with REJECTED: `NO_HEMORRHAGE` for a positive result, `MISSED_HEMORRHAGE` for a negative one); every review is kept, and the AI worker files Confirm and Reject on the research Orthanc.
- Health: the worker is `up` when it reported in the last 30 s; the inference server is `up` when the worker could read the model version from it.
- No patient names or IDs: only UIDs and accession numbers. No authentication yet (Keycloak is out of scope); restrict the port to the reading VLAN.

## Settings

`DATABASE_URL` (`postgresql://triage_api:...@host:5432/ai`, role with read access to the jobs and insert on reviews), `PORT` (8090), `HEARTBEAT_SECONDS` (15), `WORKER_STALE_SECONDS` (30), `CRITICAL_MIN_ML` (30, the volume criterion of the ICH score), `CRITICAL_SUBTYPES` (`EDH`, codes separated by spaces or commas).

## Tests

```bash
cd services/triage-api
python -m pip install ".[test]"
TEST_DATABASE_URL=postgresql://postgres:test@localhost:5432/test python -m pytest
```

The tests create the AI worker's [`schema.sql`](../ai-worker/ai_worker/schema.sql) in that database (wiped first), write jobs as the worker does, and read the event stream from the app on a real port.

## Status

Implemented to plan 2.5, run by [`deploy/staging/gateway`](../../deploy/staging/gateway). Checked on 2026-12-02 end to end with the AI worker and the mock AI: health, study list, and `result`, `state` and `heartbeat` events. The Slicer module's client ([`ICHTriageLib/triageapi.py`](../slicer-ich-triage/ICHTriage/ICHTriageLib/triageapi.py)) follows the same API, including the 503 health answer; it is tested against [`tools/fake_triage_api.py`](../../tools/fake_triage_api.py), not yet against this service.

## Next steps

- Check the OIDC token on every request once Keycloak is in scope.

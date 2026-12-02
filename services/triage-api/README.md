# Triage API (AI results service)

## Purpose

Serves the radiologist's worklist with AI state: the PACS study list merged with AI results, ordered so that unconfirmed positive studies come first. Records the radiologist's confirm or reject decision and pushes live events to the viewer.

## Architecture block

AI results database and priority flag, used by the clinical viewer (3D Slicer with the ICH Triage module). Design: [Flow 2](https://jikei25.github.io/ich-architecture/index.html#flow-triage), [viewer requirements (D10)](https://jikei25.github.io/ich-architecture/decisions.html#d10), [what the Slicer module needs](https://jikei25.github.io/ich-architecture/slicer.html#module).

## Interfaces

To be designed. The API must cover:

- the study list with AI state and priority;
- one study: AI state, volume, model version;
- the radiologist's decision: confirmed or rejected;
- live events to the viewer: a new AI result, AI service status.

AI states: not run, running, done and awaiting confirmation, no result. None of them may look like a negative study.

## Status

Not started. The API is outlined in the design (Slicer + MONAI, section 3) and in the plan (section 2.5). Until it exists, `tools/fake_triage_api.py` serves the same API from memory, and the Slicer module's client (`services/slicer-ich-triage/ICHTriage/ICHTriageLib/triageapi.py`) is tested against it.

## Next steps

- Write the OpenAPI file from the outline in [Slicer + MONAI, section 3](https://jikei25.github.io/ich-architecture/slicer.html#module) (added in jikei25/ich-architecture#13): study results, review, Server-Sent Events with a 15 s heartbeat.
- Implement it here with tests.
- Store results in PostgreSQL.
- Check the OIDC token on every request.

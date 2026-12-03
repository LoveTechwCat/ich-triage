# ich-triage

Implementation of the ICH (intracerebral hemorrhage) AI triage system. When a head CT reaches the PACS, an AI model looks for hemorrhage, the suspected cases move to the top of the radiologist's worklist, and the radiologist reads, confirms or corrects the AI mask in 3D Slicer.

This repo holds code, deployment configs and runnable PoCs. The design (architecture, decisions, ideas) lives in [ich-architecture](https://github.com/jikei25/ich-architecture), published at <https://jikei25.github.io/ich-architecture/>. If a change alters the design, update ich-architecture first and link it from the PR here.

## Components

| Folder | What it is | Architecture block | Status |
|---|---|---|---|
| [`services/gateway`](services/gateway) | Orthanc gateway between the PACS and the AI side | AI inference (VLAN 30) | Image and intake policy; run by `deploy/staging/gateway` |
| [`services/ai-worker`](services/ai-worker) | AI worker: jobs, DICOM to NIfTI, MONAI call, SEG/SR, priority flag | AI inference (VLAN 30) | Separate service with a PostgreSQL job table; binary model; tested end to end with the mock AI |
| [`services/monai-app`](services/monai-app) | MONAI Label app: `hemorrhage_approved` (inference) and `hemorrhage_dev` (research) | AI inference + research | Binary model until the AI team's bundle; CPU or GPU |
| [`services/triage-api`](services/triage-api) | AI results service: study list, review, live events | AI results / priority | Implemented to plan 2.5; [`openapi.json`](services/triage-api/openapi.json) published |
| [`services/slicer-ich-triage`](services/slicer-ich-triage) | 3D Slicer module "ICH Triage" for radiologists | Clinical viewer | Viewer PoC steps 1 to 6: worklist with AI state, AI SEG and SR, review, late mask, AI paused, corrected mask to the PACS |
| [`deploy/staging`](deploy/staging) | Five-server Docker Compose staging | All layers | Runs the whole path on test data; no HA, Keycloak, cloud backup or GPU |
| [`deploy/local`](deploy/local) | One machine: `ich.ps1` (Windows, Docker Desktop) or `ich.sh` (Linux, Docker Engine) starts, loads, opens Slicer, stops | Dev, demo | Works with the mock AI on both |
| [`tools`](tools) | CT-ICH preparation, data loader, mock AI, fake Triage API, simulators | Test support | CT-ICH preparation, mock AI and fake Triage API here; loader in `deploy/staging/tools`; simulators not started |

## Design references

- Architecture, scenario 1: <https://jikei25.github.io/ich-architecture/index.html>
- Decisions, including D10 (viewer: 3D Slicer), D11 (AI blocks: MONAI) and D12 (research server at the HCMUT lab): <https://jikei25.github.io/ich-architecture/decisions.html>
- 3D Slicer + MONAI: <https://jikei25.github.io/ich-architecture/slicer.html>

## Staging code moved from ich-architecture

`deploy/staging/` was copied unchanged from ich-architecture (`deploy/staging` at commit `1c9a0e4`): the compose projects for PACS, gateway, database, storage and the research zone, the gateway plugins `ai_bridge.py` and `nifti_bridge.py`, the MONAI Label app `monai/`, and the tools `load_nifti.py` and `mock_ai.py`. Change it here; the copy left in ich-architecture is no longer maintained. The AI side has since moved into `services/gateway`, `services/ai-worker` (which replaces both plugins), `services/monai-app` and `tools/mock_ai.py`; the staging compose projects build them from there.

## CI

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs the pytest suites of [`services/slicer-ich-triage`](services/slicer-ich-triage) and [`tools`](tools) on every push and pull request. 3D Slicer is not installed in CI, so the Slicer self-test runs only on a developer machine. [`.github/workflows/ai-inference.yml`](.github/workflows/ai-inference.yml) runs the AI worker and Triage API suites against PostgreSQL 17, the MONAI Label app self-test in its image, and builds the gateway, worker, API and mock AI images. Other components add their tests to CI as they get code.

## Not set up yet

- **Licence.** Public without a licence means all rights reserved; the team decides later.

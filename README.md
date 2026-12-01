# ich-triage

Implementation of the ICH (intracerebral hemorrhage) AI triage system. When a head CT reaches the PACS, an AI model looks for hemorrhage, the suspected cases move to the top of the radiologist's worklist, and the radiologist reads, confirms or corrects the AI mask in 3D Slicer.

This repo holds code, deployment configs and runnable PoCs. The design (architecture, decisions, ideas) lives in [ich-architecture](https://github.com/jikei25/ich-architecture), published at <https://jikei25.github.io/ich-architecture/>. If a change alters the design, update ich-architecture first and link it from the PR here.

## Components

| Folder | What it is | Architecture block | Status |
|---|---|---|---|
| [`services/gateway`](services/gateway) | Orthanc gateway between the PACS and the AI side | AI inference (VLAN 30) | Code still in ich-architecture |
| [`services/ai-worker`](services/ai-worker) | AI worker: jobs, DICOM to NIfTI, MONAI call, SEG/SR, priority flag | AI inference (VLAN 30) | Runs as an Orthanc plugin in staging |
| [`services/monai-app`](services/monai-app) | MONAI Label app: `hemorrhage_approved` (inference) and `hemorrhage_dev` (research) | AI inference + research | Code still in ich-architecture |
| [`services/triage-api`](services/triage-api) | AI results service: study list, review, live events | AI results / priority | Not started, API to be designed |
| [`services/slicer-ich-triage`](services/slicer-ich-triage) | 3D Slicer module "ICH Triage" for radiologists | Clinical viewer | Skeleton: PACS DICOMweb setting and connection check |
| [`deploy/staging`](deploy/staging) | Four-server Docker Compose staging | All layers | Code still in ich-architecture |
| [`deploy/local`](deploy/local) | One-machine dev stack | Dev | Not started |
| [`tools`](tools) | Simulators and data loaders (HIS, scanner, synthetic CT, mock AI) | Test support | Data loader and mock AI in ich-architecture staging; the rest not started |

## Design references

- Architecture, scenario 1: <https://jikei25.github.io/ich-architecture/index.html>
- Decisions, including D10 (viewer: 3D Slicer), D11 (AI blocks: MONAI) and D12 (research server at the HCMUT lab): <https://jikei25.github.io/ich-architecture/decisions.html>
- 3D Slicer + MONAI: <https://jikei25.github.io/ich-architecture/slicer.html>

## Code still in ich-architecture

These parts will move here later. Until then, change them in ich-architecture:

- `deploy/staging/`: staging compose for PACS, gateway, database, storage and the research zone, the gateway plugins `ai_bridge.py` and `nifti_bridge.py`, the MONAI Label app `monai/`, and the tools `load_nifti.py` and `mock_ai.py`.

## CI

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs the pytest suite of [`services/slicer-ich-triage`](services/slicer-ich-triage) on every push and pull request. 3D Slicer is not installed in CI, so the Slicer self-test runs only on a developer machine. Other components add their tests to CI as they get code.

## Not set up yet

- **Licence.** Public without a licence means all rights reserved; the team decides later.

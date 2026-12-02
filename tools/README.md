# Tools

## Purpose

Simulators and data loaders for testing without hospital systems:

| Tool | Stands in for | What it does |
|---|---|---|
| HIS simulator | HIS/RIS | Sends HL7 ORM orders to the PACS worklist |
| Scanner simulator | CT scanner | Queries the worklist (C-FIND), then sends a study (C-STORE) |
| Synthetic CT | Patient data | Generates head CTs, with or without a 72 HU lesion |
| NIfTI loader | Public datasets | Loads CT-ICH (PhysioNet) volumes into the PACS as DICOM |
| Mock AI | MONAI server | Returns the ground-truth mask of a known volume, to check geometry end to end |

## Status

- NIfTI loader: [`deploy/staging/tools/load_nifti.py`](../deploy/staging/tools/load_nifti.py).
- Mock AI: [`mock_ai.py`](mock_ai.py), image [`Dockerfile.mock-ai`](Dockerfile.mock-ai), started by the staging gateway project with `AI_PROFILE=mock`. It answers the MONAI Label calls the AI worker makes (`POST /infer/hemorrhage_approved`, `GET /info/`, version `mock-ground-truth`), so `AI_SEGMENT_URL` alone switches between it and MONAI. Its test runs with the AI worker's suite.
- HIS simulator, scanner simulator, synthetic CT: not started.

## Next steps

- Move the NIfTI loader and the mock AI here, and write the other tools, as one Python package with a small CLI.

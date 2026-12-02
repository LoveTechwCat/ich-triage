# MONAI Label app

## Purpose

The MONAI Label app for intracranial hemorrhage. One app holds two models and runs as two servers that differ only in `--conf models`.

## Architecture block

AI inference (VLAN 30) and AI research (VLAN 40, server at the HCMUT lab). Design: [D11](https://jikei25.github.io/ich-architecture/decisions.html#d11), [D12](https://jikei25.github.io/ich-architecture/decisions.html#d12), [two servers](https://jikei25.github.io/ich-architecture/slicer.html#servers).

| | Inference server | Research server |
|---|---|---|
| Runs at | The hospital, VLAN 30, inference GPU | The HCMUT lab, the AI team's GPU; a site-to-site VPN opens only VLAN 40 |
| Called by | AI worker only | 3D Slicer with the MONAILabel extension, on annotation PCs |
| Model | `hemorrhage_approved`, the approved registry version, never trained | `hemorrhage_dev`, with trainer and active learning |
| Datastore (`--studies`) | Empty folder; the upload is deleted after the response | Research Orthanc over DICOMweb (de-identified CT, every label version); a cache cleared nightly |
| Model version | The approved one, swapped without restart | The latest trained, else the approved one |

## Interfaces

- `POST /infer/hemorrhage_approved?output=image`, multipart field `file` (the AI worker's NIfTI volume). Returns a mask on the same grid, with the model version in its NIfTI header.
- `POST /infer/hemorrhage_dev`, `POST /activelearning/{strategy}`, `PUT /datastore/label`, `POST /train/hemorrhage_dev` (research server only).
- Model handoff: versioned bundles in the registry, with metrics, dataset version and approval status. Only an approved bundle becomes `hemorrhage_approved`.

## Status

Code in [`deploy/staging/monai`](../../deploy/staging/monai) (app `ich`, `monailabel==0.8.8`, CPU in staging), run by the gateway and research projects of `deploy/staging`. The staging PoC ran the data path end to end; the mask is still binary (label `hemorrhage` = 1) until the AI team's bundle arrives.

## Next steps

- Move the app from `deploy/staging/monai` into this folder.
- Get the bundle and the label table (classes 1–5) from the AI team.
- Turn on MONAI Label authentication through Keycloak on the research server before any real data.

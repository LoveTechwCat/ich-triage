# MONAI Label app

## Purpose

The MONAI Label app for intracranial hemorrhage. One app holds two models and runs as two servers that differ only in `--conf models`.

## Architecture block

AI inference (VLAN 30) and AI research (VLAN 40, the research server in the hospital). Design: [D11](https://jikei25.github.io/ich-architecture/decisions.html#d11), [D12](https://jikei25.github.io/ich-architecture/decisions.html#d12), [two servers](https://jikei25.github.io/ich-architecture/slicer.html#servers).

| | Inference server | Research server |
|---|---|---|
| Runs at | The hospital, VLAN 30, inference GPU | The hospital, VLAN 40, the research GPU; it reaches only the research Orthanc and the registry |
| Called by | AI worker only | 3D Slicer with the MONAILabel extension, on annotation PCs |
| Model | `hemorrhage_approved`, the approved registry version, never trained | `hemorrhage_dev`, with trainer and active learning |
| Datastore (`--studies`) | Empty folder; the upload is deleted after the response | Research Orthanc over DICOMweb (de-identified CT, every label version); a cache cleared nightly |
| Model version | The approved one, swapped without restart | The latest trained, else the approved one |

## Interfaces

- `POST /infer/hemorrhage_approved?output=image`, multipart field `file` (the AI worker's NIfTI volume). Returns a mask on the same grid, with the model version in its NIfTI header (`descrip` "hemorrhage <version>").
- `GET /info/`: lists `hemorrhage_approved` with its `version` only while an approved model exists; the AI worker reports the inference server as down otherwise.
- `POST /infer/hemorrhage_dev`, `POST /activelearning/{strategy}`, `PUT /datastore/label`, `POST /train/hemorrhage_dev` (research server only).
- `POST /infer/hemorrhage_click` (research server only): a Deepgrow-type task for the point tools of the MONAILabel extension. From each foreground point it grows the connected blood-range region (50 to 100 HU) inside a box of 40 x 40 x 20 mm around the point, adds it to the AI draft of the case and drops any region holding a background point. A click lands on blood only where the blood range survives a 3 x 3 in-plane median, so noise in brain tissue is never grown. It is a region-growing tool, not a trained model; the Slicer client replaces the segment with the returned mask, so manual edits made before a click are lost.
- Annotation queue: strategy `priority` (listed first) gives the next CT without a label, a CT with Orthanc label `needs-annotation` first (a hemorrhage a radiologist found the AI missed); `first` remains (the stock `random` strategy fails when it picks within the second it last served an image). A CT labelled `no-hemorrhage` by a radiologist who overruled the AI counts as labelled (a confirmed AI negative stays a draft), and once a reviewer marks it `reviewed` (`python research.py review <CT SeriesInstanceUID>`) it enters the training set with an empty label. Submitting an empty label in Slicer files the CT the same way (`no-hemorrhage`, `unreviewed`), since a SEG cannot have zero segments.
- Training (`POST /train/hemorrhage_dev`) uses the labels marked `reviewed` only and stops with "no reviewed label to train on" when there are none. MLflow is not installed, so the image sets `MONAI_LABEL_TRACKING_ENABLED=false`.
- Model handoff: versioned bundles in the registry, with metrics, dataset version and approval status. Only an approved bundle becomes `hemorrhage_approved`.

## Device

MONAI Label runs inference on CUDA when torch sees a GPU and on the CPU otherwise. The image installs CPU torch by default; build it with `--build-arg TORCH_INDEX=https://download.pytorch.org/whl/cu128` (or the wheel index of the server's CUDA version) and start it with [`deploy/staging/gateway/docker-compose.gpu.yml`](../../deploy/staging/gateway/docker-compose.gpu.yml). The worker logs the inference time of each case and stores it per job.

## Tests

```bash
docker build -t medical-ai/monai-label:0.8.8 services/monai-app
docker run --rm -e PYTHONDONTWRITEBYTECODE=1 -v "$PWD/services/monai-app/test_app.py:/test_app.py:ro" \
  --entrypoint python medical-ai/monai-label:0.8.8 /test_app.py
```

The mask keeps the input grid, `descrip` and `/info/` name the version, the registry serves only the approved version, and the annotation queue puts missed hemorrhages first.

## Status

App `ich`, `monailabel==0.8.8`, CPU by default, run by the gateway project (profile `monai`) and the research project of `deploy/staging`. The mask is still binary (label `hemorrhage` = 1) until the AI team's bundle arrives. Swapped with the [mock AI](../../tools/mock_ai.py) by `AI_SEGMENT_URL` alone.

## Next steps

- Get the bundle and the label table (classes 1–5) from the AI team.
- Turn on MONAI Label authentication through Keycloak on the research server before any real data.

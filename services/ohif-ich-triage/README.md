# ohif-ich-triage

The web counterpart of the 3D Slicer ICH Triage module, without mask correction: an OHIF extension and a mode, built
into an OHIF Viewer 3.13.13 image. It reads the PACS over DICOMweb and the AI state from the [Triage API](../triage-api),
both through the OHIF server's own origin. Correcting a mask stays in [3D Slicer](../slicer-ich-triage).

## What the radiologist gets

| ICH Triage in 3D Slicer | In OHIF |
|---|---|
| Worklist with the AI column, unconfirmed critical then positive studies first | `AI` column of the study list, sorted on it by default |
| Results over Server-Sent Events, resync on each connection and every 60 s, "AI paused" | Same, one store per page for the list and the viewer |
| Critical alert (banner and beep), once per study | Notification that stays until closed, and a beep |
| AI mask hidden until asked, read-first question once per study | `Show AI mask`, after the same question; the AI SEG and SR are left out of the series list |
| AI status: finding, volume per subtype, model | `AI result` and `AI report (SR)`: each segment volume, total, ICH suspected, model |
| Show saved correction | Same, view only |
| Confirm, Reject named by the finding, Reader | Same; the reader name is kept in the browser |
| Correct mask, Save correction | Not available |

The study opens in four views (axial, 3D, coronal, sagittal), and a shown mask is drawn in all of them, as a surface in
the 3D view. Double-clicking a study opens it in this mode, listed as `Viewer`; the deployment's `app-config.js` hides
the other OHIF workflows, since they show the AI SEG without the read-first question or edit masks outside the
correction flow.

The study list column stands in for the priority flag on the hospital RIS worklist (design: the AI sends the flag to
the RIS over HL7 ORU or FHIR). The project has no RIS, and no code sends that flag yet.

## Interfaces

- Triage API under `/triage-api/api/v1` (extension configuration `apiRoot`): `GET /health`, `GET /studies`,
  `POST /studies/{uid}/review`, `GET /events`. The OHIF nginx proxies it to `TRIAGE_API_UPSTREAM`
  ([`deploy/staging/pacs`](../../deploy/staging/pacs)), by default the gateway server's port 8090.
- PACS over DICOMweb: the AI SEG (series 900), the AI SR (901) and the radiologist fix (950) of plan 2.3 and 2.4.

## Layout

```
Dockerfile                  OHIF 3.13.13 from source with the extension and the mode (the stock image cannot load a
                            React panel at runtime)
extension/src/triage.js     wording, worklist order, heartbeat and the store (no React; node tests)
extension/src/triageApi.js  Triage API client (fetch, EventSource)
extension/src/aiSeries.js   AI series: kept out of the series list, shown in every view
extension/src/index.tsx     the extension: store, panel, study list column, alerts
extension/src/IchTriagePanel.tsx, workListColumn.tsx, alerts.js, useTriage.ts
mode/src/index.ts           the "Viewer" mode: basic viewer, four views, the panel on the right
```

## Build and test

```bash
node --test services/ohif-ich-triage/extension/src/*.test.js
docker build -t medical-ai/ohif-ich-triage:3.13.13 services/ohif-ich-triage
```

The image build clones OHIF and installs its dependencies, about 15 minutes the first time.

## Status

Run on the local stack (Linux, mock AI) with headless Chrome: study list column and order, opening a study, the AI
mask and a saved correction shown, the SR lines, and, against `tools/fake_triage_api.py`, Confirm, a review by another
reader appearing without reload, and the critical alert. Not run: Reject from OHIF against the real Triage API, a
mask that arrives after the study was opened (the panel offers a reload), and Windows.

# 3D Slicer module: ICH Triage

## Purpose

A Python scripted module for 3D Slicer, the radiologists' reading workstation. The target: it shows the priority worklist, opens a study from the PACS, keeps the AI overlay off by default, shows the AI state and volume, lets the radiologist confirm or reject, loads a mask that arrives after the study is open, and saves a corrected mask as a new SEG.

All six steps of the viewer PoC are written: worklist with the AI state, open a study, AI SEG and SR, Confirm or Reject, late mask, "AI paused", and a corrected mask saved to the PACS. Login is not.

Slicer is an installed application. This folder holds only our module, which Slicer loads from the repository; no Slicer source is copied or added as a submodule.

## Architecture block

Clinical layer, radiologist viewer on the reading PC (VLAN 15). Design: [what we build](https://jikei25.github.io/ich-architecture/slicer.html#module), [Slicer against the D10 requirements](https://jikei25.github.io/ich-architecture/slicer.html#req), [viewer PoC plan](https://jikei25.github.io/ich-architecture/slicer.html#plan), [D10](https://jikei25.github.io/ich-architecture/decisions.html#d10).

The module talks to the PACS over DICOMweb, to the AI results service and to Keycloak, and to nothing else. MONAI Label is not called from here: the inference server (`hemorrhage_approved`) is called only by the AI worker, and the research server (`hemorrhage_dev`) only by annotation PCs with the MONAILabel extension ([D11](https://jikei25.github.io/ich-architecture/decisions.html#d11), [two servers](https://jikei25.github.io/ich-architecture/slicer.html#servers)).

## Interfaces

Implemented now:

| Direction | Protocol | Content |
|---|---|---|
| PACS | QIDO-RS `GET {root}/studies?limit=1`, `Accept: application/dicom+json` (no auth, no proxy, 5 s timeout) | Connection check: 200 with a DICOM JSON array, or 204 when the PACS has no studies |
| PACS | QIDO-RS `GET {root}/studies?limit=50&orderby=-StudyDate&orderby=-StudyTime&includefield=...` | Study list: date, patient, accession, description, modalities. `orderby` is a dcm4chee extension, so the module sorts again itself |
| PACS | QIDO-RS `GET {root}/studies/{uid}/series?includefield=...` | Series of one study: modality, number, description, manufacturer, number of images |
| PACS | WADO-RS through `DICOMUtils.importFromDICOMWeb`, one series | The CT series with the most images, into Slicer's DICOM database, then loaded and shown |
| PACS | WADO-RS through `DICOMUtils.importFromDICOMWeb`, the AI SR and SEG series | AI result, picked as in the contract below |
| PACS | STOW-RS `POST {root}/studies`, `multipart/related; type="application/dicom"` | Radiologist fix SEG (series 950), see below |
| Triage API | `GET {api}/health`, `GET {api}/studies`, `POST {api}/studies/{uid}/review` (JSON, 5 s timeout) | AI state of every study (on Refresh, after each event-stream connection and every 60 s while connected), Confirm, Reject, Corrected |
| Triage API | `GET {api}/events`, Server-Sent Events | `result` and `state` (a study result), `heartbeat` every 15 s |
| Application settings | `QSettings` keys `ICHTriage/PacsDicomWebUrl`, `ICHTriage/TriageApiUrl`, `ICHTriage/Reader` (default empty) | DICOMweb root, Triage API root, reader's name |

The QIDO-RS behaviour was checked in the dcm4chee-arc-light source at tag `5.35.2`, the PACS version in staging (`QidoRS.java`). In staging the DICOMweb root is `http://<pacs-host>/dcm4chee-arc/aets/DCM4CHEE/rs`, served on port 80 through the OHIF nginx proxy ([`deploy/staging/pacs`](../../deploy/staging/pacs)). The check shows only whether the PACS answered and whether it holds at least one study; it never shows or logs patient data from the answer.

Planned:

| Direction | Protocol | Content |
|---|---|---|
| Keycloak | OIDC Authorization Code + PKCE through the system browser | Token for every request; replaces the Reader field |

Qt widgets are updated only from the main thread: a background thread reads the event stream into a queue, and a 1 s `qt.QTimer` drains it. The other calls are synchronous: "Check connection" and "Refresh" block the panel for at most 5 s each, and "Open study" until the CT series is downloaded and loaded (Slicer shows a progress dialog). Opening a study clears the scene, so one study is open at a time.

The real Triage API is [`services/triage-api`](../triage-api). The self-test and the pytest suite use [`tools/fake_triage_api.py`](../../tools/fake_triage_api.py), which serves the same API without a database.

"Open study" writes the time it took to the panel and to the Python log, split into search, download and load, for the viewer PoC. The log holds no patient data or UIDs.

### AI result in the PACS

The module reads the AI result as the Clinical and AI inference sides agreed ([`ICHTriageLib/contract.py`](ICHTriage/ICHTriageLib/contract.py), design: [Flow 2](https://jikei25.github.io/ich-architecture/index.html#flow-triage), [Slicer + MONAI section 3](https://jikei25.github.io/ich-architecture/slicer.html#module)):

- The **SR** is the result and is always there once the AI has run: Comprehensive SR, series 901, Manufacturer `medical-ai`, description `AI hemorrhage report <version>`, TID 1500. One measurement group per segment, whose Tracking Identifier is the Segment Label, with its volume (SCT 118565006, in `ml`), and one group `All hemorrhage` with the total volume and the evaluation `ICH suspected` = Yes or No.
- The **SEG** is the picture and exists only when the mask is not empty: series 900, same Manufacturer, description `AI hemorrhage <version>`, one segment per subtype present. Segments are found by Segment Label (`Hemorrhage` for the binary model; `Intraventricular hemorrhage`, `Intraparenchymal hemorrhage`, `Subarachnoid hemorrhage`, `Epidural hemorrhage`, `Subdural hemorrhage` later), never by number.
- When a study holds results of two model versions, the SEG of the same version as the SR is used.

The SR is read with pydicom, not loaded into the scene. The SEG is loaded hidden. "Show AI mask" asks once per study whether the radiologist has read the study first (FR6, automation bias) and writes the answer to the log; a shown mask (AI or saved correction) is also drawn as a surface in the 3D view, which is centred on it. A study with no SR shows "No AI result yet"; an error shows "No AI result: ..."; neither looks like a negative study.

### Worklist and AI state

"Refresh" lists the 50 newest PACS studies and joins the Triage API's result to each by Study Instance UID. Unconfirmed critical studies go first, on a red background, then the other unconfirmed positive studies, in red; everything else keeps its date order, because the AI flag only moves a study up (report, reading workflow). The AI column reads "AI not run yet", "AI queued", "AI running", "Hemorrhage suspected, 30.7 mL" with the volume of each subtype when the model gives subtypes ("(IPH 8.0, EDH 2.0)"), "Critical: hemorrhage suspected, ..." for a CRITICAL priority, "No hemorrhage found", "No AI result" (failed) or "Not analysable" (skipped), with the review in brackets.

The event stream keeps it current: a new result updates its row, a study the list does not know yet triggers a new PACS search, and a result for the open study that had none loads its SR and SEG without reopening (late mask). The stream reconnects 5 s after a drop; after every connection, and every 60 s, the module reads the full result list again and applies what changed (not while the stream is down, when each call would only block the panel), so a result sent while the stream was down, or one the Triage API never announced, still updates its row, raises the critical alert and loads a late mask. The images never come over this stream: the SR and SEG are always read from the PACS. With no heartbeat for 45 s, or a heartbeat that says the worker is down, the line above the list says "AI paused: studies are read in normal order" and studies without a result show "AI paused". Without a Triage API set, the AI column stays empty.

Confirm and Reject post the review with the name in Reader. Reject names what the AI got wrong: on a positive study the button reads "No hemorrhage" (reason `NO_HEMORRHAGE`), on a negative one "Hemorrhage missed" (`MISSED_HEMORRHAGE`). The AI worker files these decisions on the research Orthanc: a confirmed AI result as a confirmed draft (never a training label by itself), a study without hemorrhage as a negative case to review, a missed hemorrhage first in the annotation queue.

A `result` event with priority CRITICAL raises an alert once per study: a red banner above the list, a status bar message and a beep. Opening that study clears the banner.

### Radiologist fix

"Correct mask" copies the AI segmentation, or the saved correction when the study has one, into a new "Radiologist correction" node in a yellow of its own and opens it in Segment Editor; the source is hidden and never changed. A second click edits the same copy. "Save correction" exports it with Slicer's SEG exporter (dcmqi), then makes it the fix of the contract ([`contract.apply_fix_attributes`](ICHTriage/ICHTriageLib/contract.py)): new `2.25.` UIDs, series 950, Manufacturer `ich-triage-slicer` (the PACS export rule sends it to the gateway), Content Label `RADIOLOGIST_FIX`, the reader as Content Creator, and the corrected AI SEG's SOP Instance UID as Content Description. Segments that differ from the AI mask are marked MANUAL. It is stored over STOW-RS, then the review is posted as CORRECTED with the fix's series UID. When the review fails after the store, the panel says so and Save correction sends only the review again, without a second SEG. An empty correction is refused: Reject says there is no hemorrhage.

Open asks before it discards a correction that is not saved. When the latest review of a study is CORRECTED, Open also downloads that correction from the PACS and loads it hidden; "Show saved correction" shows it, after the same read-first question as the AI mask. After Save correction the same button hides or shows the new correction. Closing the scene clears the open study from the panel.

## 3D Slicer version

**3D Slicer 5.12.4** (stable, revision 34645, built 2026-09-09), checked on <https://download.slicer.org/> on 2026-11-22 and still the latest 5.12 tag on 2026-12-01. The preview release (5.13.x) is not used. The version is pinned in [`scripts/run-slicer-dev.ps1`](scripts/run-slicer-dev.ps1); change both places together.

## Install on Windows

1. Open <https://download.slicer.org/> and download the **Stable Release** for Windows (`Slicer-5.12.4-win-amd64.exe`, about 270 MB).
2. Check the file against the SHA512 listed on the download page:
   ```powershell
   (Get-FileHash .\Slicer-5.12.4-win-amd64.exe -Algorithm SHA512).Hash.ToLower()
   ```
   For 5.12.4 Windows it is `5ba320cb67f0acdaacf0a31380e9cf3b9f46d05f57a53da7e04ebcd9490251ecbe998bfefdbdab1f747e038653177868cdb0ad30986473b9d68efba0f4c6045c`.
3. Run the installer and keep the default per-user location, `%LOCALAPPDATA%\slicer.org\3D Slicer 5.12.4`. No administrator rights are needed. For an unattended install, run the installer with `/S`.

   Command-line alternative from the Slicer project, which downloads the latest stable release, checks its SHA512 and installs it silently: `powershell -c "irm https://download.slicer.org/install.ps1 | iex"`. Read the script first. By default it installs the newest stable release; set `$env:SLICER_VERSION = '5.12.4'` in the same PowerShell session first to get the pinned version.

### MONAILabel extension (annotation PCs only)

Annotation PCs (research room, VLAN 45) use Slicer with the MONAILabel extension against the research server, `hemorrhage_dev`, which runs on the AI team's GPU at the HCMUT lab and reaches only VLAN 40 ([D12](https://jikei25.github.io/ich-architecture/decisions.html#d12)). Do not install the extension on reading PCs.

1. In Slicer, open **View → Extensions Manager**.
2. On the **Install Extensions** tab, search for `MONAILabel` (category "Active Learning") and click **Install**.
3. Click **Restart** when asked. The module appears under **Active Learning → MONAI Label**.
4. In the MONAI Label module, set the research server address (port 8000 in staging, [`deploy/staging/research`](../../deploy/staging/research)).

The Extensions Manager builds MONAILabel from the `main` branch of Project-MONAI/MONAILabel for each Slicer release, so its version is not pinned; the team's app pins `monailabel==0.8.8` ([`services/monai-app`](../monai-app)). In staging the research server has no login yet, so use test data only; the design turns on MONAI Label authentication through Keycloak before any real data.

## Run in development

From the repository root:

```powershell
.\services\slicer-ich-triage\scripts\run-slicer-dev.ps1
```

The script starts Slicer with `--additional-module-paths services/slicer-ich-triage/ICHTriage`, so nothing is installed into Slicer. Open the module from the module list: **ICH → ICH Triage**, set the PACS DICOMweb URL and click **Check connection**. After editing the code, click **Reload** in the module's "Reloading & Testing" section (shown when Developer mode is on in Edit → Application Settings → Developer), or restart Slicer.

Slicer is found at `-SlicerExe <path>`, then `$env:SLICER_EXE`, then the default per-user install path above. If PowerShell refuses to run scripts, use `powershell -ExecutionPolicy Bypass -File .\services\slicer-ich-triage\scripts\run-slicer-dev.ps1`.

## Tests

Unit tests for the Slicer-independent part (`ICHTriageLib/dicomweb.py`: URL checks, QIDO-RS search and errors; `ICHTriageLib/contract.py`: picking the CT, AI SR and SEG series, reading the AI SR), with plain Python 3.10 or later and pytest. The contract tests build synthetic AI SEGs and SRs with highdicom and are skipped without it:

```powershell
cd services\slicer-ich-triage
python -m pip install -r tests\requirements.txt
python -m pytest
```

The fixture in [`tests/fixtures`](tests/fixtures) is a synthetic study in the DICOM JSON model, with no patient data; its README lists the sources of its shape.

Slicer self-test (module registration in category "ICH", settings, Check connection against a fake PACS with one study and with none, with no server, and the button with an empty URL; the study list, Open study without a selection, a study without AI result; with the fake Triage API from `tools/`: the AI column, Confirm, "AI paused", and results arriving over the event stream; that loading an AI SEG never renders it in a view before the radiologist asks; and the correction: saved correction loaded hidden on Open, Open keeping an unsaved correction, a failed review retried without a second SEG, the correction colour and a single copy, hiding a saved correction, correcting again from the saved correction, and Close scene clearing the panel; Reject named by the finding, the alert for a critical result, a result missed by the event stream reaching the list after a reconnect or the periodic resync, no second alert for old results after the Triage API was unreachable, and a shown mask drawn as a surface in the 3D view), headless:

```powershell
.\services\slicer-ich-triage\scripts\run-slicer-dev.ps1 -SelfTest
```

It runs Slicer with `--no-splash --testing --no-main-window` and exits with 0 when all tests pass. The SEG rendering test needs slice views, so it is skipped headless and runs from **Reload and Test** or with `--testing` and a main window. `--testing` uses temporary settings, so your saved URL is not touched. In the Slicer window, the same tests run from **Reload and Test** in the module panel (Developer mode).

## Layout

```
CMakeLists.txt                 Extension (SlicerICHTriage), for packaging later
ICHTriage/                     Scripted module, as created by the Extension Wizard
  CMakeLists.txt
  ICHTriage.py                 Module, Widget, Logic, Test
  ICHTriageLib/dicomweb.py     DICOMweb client (connection check, study and series search), standard library only
  ICHTriageLib/contract.py     What the module picks from a study: CT series, AI SR and SEG; reads the SR; makes the fix SEG
  ICHTriageLib/triageapi.py    Triage API client, event stream, heartbeat, worklist order
  Resources/UI/ICHTriage.ui
  Resources/Icons/ICHTriage.png
  Resources/requirements.txt
  Testing/
scripts/run-slicer-dev.ps1     Start Slicer with this module, or run the self-test
tests/                         pytest suite, QIDO-RS fixture, synthetic AI SEG and SR (ai_fixtures.py)
pyproject.toml                 pytest settings
```

The module has no parameter node: its settings are application-wide (`QSettings`), not part of the scene.

## Status

Viewer PoC steps 1 to 6 are written. pytest checks the DICOMweb client (search, STOW-RS), the contract (AI SR and SEG built with highdicom, the fix attributes) and the Triage API client against the fake service; the Slicer self-test covers the panel against a fake PACS and the fake Triage API. Steps 1, 2 and 5 and the late mask were run against dcm4chee and the gateway with the mock AI in a local staging stack (see LoveTechwCat/ich-triage#2 and #4), with the AI SR written by a stand-in script until the gateway writes it. The real Triage API does not exist yet, and the extension has not been built with CMake.

## Next steps

- Switch from the fake to the real Triage API (work item A6) and from the stand-in SR to the gateway's (A4).
- Move the PACS calls to a background thread with the `qt.QTimer` queue.
- Log in with OIDC and PKCE before the PACS requires authentication.

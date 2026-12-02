# 3D Slicer module: ICH Triage

## Purpose

A Python scripted module for 3D Slicer, the radiologists' reading workstation. The target: it shows the priority worklist, opens a study from the PACS, keeps the AI overlay off by default, shows the AI state and volume, lets the radiologist confirm or reject, loads a mask that arrives after the study is open, and saves a corrected mask as a new SEG.

Today it stores the PACS DICOMweb address, checks the connection, lists the newest studies, opens one and loads its AI result (steps 1 and 2 of the viewer PoC).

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
| Application settings | `QSettings` key `ICHTriage/PacsDicomWebUrl` (default empty) | DICOMweb root, kept between Slicer sessions |

The QIDO-RS behaviour was checked in the dcm4chee-arc-light source at tag `5.35.2`, the PACS version in staging (`QidoRS.java`). In staging the DICOMweb root is `http://<pacs-host>/dcm4chee-arc/aets/DCM4CHEE/rs`, served on port 80 through the OHIF nginx proxy ([`deploy/staging/pacs`](../../deploy/staging/pacs)). The check shows only whether the PACS answered and whether it holds at least one study; it never shows or logs patient data from the answer.

Planned:

| Direction | Protocol | Content |
|---|---|---|
| PACS | STOW-RS for the corrected SEG | Radiologist fix |
| Triage API | REST + Server-Sent Events | Worklist, AI state, review, live events |
| Keycloak | OIDC Authorization Code + PKCE through the system browser | Token for every request |

Qt widgets are updated only from the main thread: a background thread reads SSE into a queue, and a `qt.QTimer` drains it. Today the calls are synchronous: "Check connection" and "Refresh" block the panel for at most 5 s each, and "Open study" until the CT series is downloaded and loaded (Slicer shows a progress dialog). Opening a study clears the scene, so one study is open at a time.

"Open study" writes the time it took to the panel and to the Python log, split into search, download and load, for the viewer PoC. The log holds no patient data or UIDs.

### AI result in the PACS

The module reads the AI result as the Clinical and AI inference sides agreed ([`ICHTriageLib/contract.py`](ICHTriage/ICHTriageLib/contract.py), design: [Flow 2](https://jikei25.github.io/ich-architecture/index.html#flow-triage), [Slicer + MONAI section 3](https://jikei25.github.io/ich-architecture/slicer.html#module)):

- The **SR** is the result and is always there once the AI has run: Comprehensive SR, series 901, Manufacturer `medical-ai`, description `AI hemorrhage report <version>`, TID 1500. One measurement group per segment, whose Tracking Identifier is the Segment Label, with its volume (SCT 118565006, in `ml`), and one group `All hemorrhage` with the total volume and the evaluation `ICH suspected` = Yes or No.
- The **SEG** is the picture and exists only when the mask is not empty: series 900, same Manufacturer, description `AI hemorrhage <version>`, one segment per subtype present. Segments are found by Segment Label (`Hemorrhage` for the binary model; `Intraventricular hemorrhage`, `Intraparenchymal hemorrhage`, `Subarachnoid hemorrhage`, `Epidural hemorrhage`, `Subdural hemorrhage` later), never by number.
- When a study holds results of two model versions, the SEG of the same version as the SR is used.

The SR is read with pydicom, not loaded into the scene. The SEG is loaded hidden. "Show AI mask" asks once per study whether the radiologist has read the study first (FR6, automation bias) and writes the answer to the log. A study with no SR shows "No AI result yet"; an error shows "No AI result: ..."; neither looks like a negative study.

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

The Extensions Manager builds MONAILabel from the `main` branch of Project-MONAI/MONAILabel for each Slicer release, so its version is not pinned; the team's app pins `monailabel==0.8.8` ([`deploy/staging/monai`](../../deploy/staging/monai)). In staging the research server has no login yet, so use test data only; the design turns on MONAI Label authentication through Keycloak before any real data.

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

Slicer self-test (module registration in category "ICH", settings, Check connection against a fake PACS with one study and with none, with no server, and the button with an empty URL; the study list, Open study without a selection, and a study without AI result), headless:

```powershell
.\services\slicer-ich-triage\scripts\run-slicer-dev.ps1 -SelfTest
```

It runs Slicer with `--no-splash --testing --no-main-window` and exits with 0 when all tests pass. `--testing` uses temporary settings, so your saved URL is not touched. In the Slicer window, the same tests run from **Reload and Test** in the module panel (Developer mode).

## Layout

```
CMakeLists.txt                 Extension (SlicerICHTriage), for packaging later
ICHTriage/                     Scripted module, as created by the Extension Wizard
  CMakeLists.txt
  ICHTriage.py                 Module, Widget, Logic, Test
  ICHTriageLib/dicomweb.py     DICOMweb client (connection check, study and series search), standard library only
  ICHTriageLib/contract.py     What the module picks from a study: CT series, AI SR and SEG; reads the SR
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

Viewer PoC steps 1 and 2 are written. pytest checks the study and series search and reads synthetic AI SEGs and SRs built with highdicom to the contract; the Slicer self-test covers the study list and a study without AI result against a fake PACS. Downloading and loading real series (CT, SEG) needs a PACS and is not in the self-test. pytest and the self-test pass on Windows with Slicer 5.12.4. Not yet tried against a real dcm4chee. Nothing talks to the triage API yet, and the extension has not been built with CMake.

## Next steps

- Run steps 1 and 2 against the staging dcm4chee with the mock AI: record the open time, check the mask sits on the lesion.
- Then the rest of the six-step viewer PoC: worklist and AI panel from the triage API, late mask, save a corrected mask, AI down and back up.
- Move the PACS calls to a background thread with the `qt.QTimer` queue.
- Log in with OIDC and PKCE before the PACS requires authentication.

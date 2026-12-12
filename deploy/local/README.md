# Local stack on one machine

## Purpose

Run the whole system on one PC, Windows with Docker Desktop or Linux with Docker Engine, for development and demos: PACS (dcm4chee), gateway (Orthanc, AI worker, Triage API, mock AI), research Orthanc, and 3D Slicer with the ICH Triage module. CT-ICH volumes take the place of a CT scanner.

It reuses the staging compose projects in [`deploy/staging`](../staging) unchanged. [`windows/`](windows) holds one override per project that keeps data in Docker volumes instead of bind mounts, because PostgreSQL refuses a data directory on an NTFS bind mount; Linux uses the same overrides. [`ich.ps1`](ich.ps1) (Windows) and [`ich.sh`](ich.sh) (Linux) wrap the commands.

On Linux, Docker Engine cannot reach a port published on 127.0.0.1 through `host.docker.internal`, so the projects do not talk through the host. [`linux/`](linux) adds the containers that talk across projects to one Docker network, `medical-ai-local`, under the names `ich-database`, `ich-storage`, `ich-pacs`, `ich-gateway`, `ich-ai-worker` (IAN from the PACS) and `ich-research`, and `ich.sh init` writes those names into `servers.env`. Ports are still published on 127.0.0.1 for Slicer and the browser.

## Interfaces

| What | Where |
|---|---|
| PACS DICOMweb (for Slicer) | `http://127.0.0.1:8080/dcm4chee-arc/aets/DCM4CHEE/rs` |
| Web viewer (OHIF with the ICH Triage panel), archive UI | `http://127.0.0.1:8080/`, `http://127.0.0.1:8080/dcm4chee-arc/ui2` |
| Triage API (for Slicer) | `http://127.0.0.1:8090/api/v1` |
| Gateway Orthanc, research Orthanc | `http://127.0.0.1:8042` (user `ai`), `http://127.0.0.1:8043` (user `gateway`); passwords in `deploy/staging/secrets.env` |
| Research MONAI Label server (3D Slicer with the MONAILabel extension, annotation room) | `http://127.0.0.1:8000`; model `hemorrhage_click`: a click on blood the AI missed adds that blood to the draft |
| DICOM | PACS 11112 (loader), 11113 (AI results); gateway 4242; AI worker 11115 (IAN from the PACS) |

Every port listens on 127.0.0.1 only. The AI is the mock AI, which answers with the CT-ICH ground-truth mask: say so in a demo.

## Use on Windows

Needs Docker Desktop (about 8 GB of memory for its VM), Git for Windows (for `generate-env.sh`), Python 3.12 and 3D Slicer 5.12.4. Run from the repository root; if PowerShell refuses scripts, use `powershell -ExecutionPolicy Bypass -File .\deploy\local\ich.ps1 <command>`.

First time, unpack CT-ICH and write the settings:

```powershell
python tools\ctich_prepare.py extract --zip $HOME\Downloads\CT-ICH-PhysioNet.zip --out D:\data
.\deploy\local\ich.ps1 init -DataDir D:\data\CT-ICH-PhysioNet
```

`init` writes `deploy/staging/servers.env` for one machine (every host `host.docker.internal`, ports on 127.0.0.1, PACS web on 8080, mock AI with subtypes, research copies on) and runs `generate-env.sh`, which creates `secrets.env` once. Both files stay out of git. Keep a copy of `secrets.env`: the databases and buckets use its passwords. To reuse the settings of an existing stack, `init -ImportFrom <folder with servers.env and secrets.env>`.

Then:

| Command | Does |
|---|---|
| `.\deploy\local\ich.ps1 start` | Starts Docker Desktop if needed, every container, rebuilds the gateway images from this checkout, waits until the PACS and the AI answer |
| `.\deploy\local\ich.ps1 status` | Containers, PACS and AI health |
| `.\deploy\local\ich.ps1 load 081 100 -Interval 30` | Stores CT-ICH cases in the PACS, 30 s apart, as a scanner would; the 15 clinical cases are in `tools/ctich_split.csv` |
| `.\deploy\local\ich.ps1 slicer` | Opens Slicer with the module (open the DICOM module once, then ICH, ICH Triage, and set the two URLs above and your name) |
| `.\deploy\local\ich.ps1 pause-ai`, `resume-ai` | Stops and starts the AI worker; the module shows "AI paused" after about 45 s |
| `.\deploy\local\ich.ps1 logs ai-worker` | Last 50 lines of a container's log |
| `.\deploy\local\ich.ps1 test` | The Slicer module and tools pytest suites |
| `.\deploy\local\ich.ps1 stop` | Stops every container; data stays in the Docker volumes |

Never run `docker compose down -v`: it deletes the volumes, that is the PACS data.

## Use on Linux

Needs Docker Engine with the Compose plugin (about 8 GB of free memory), Python 3 and, for the viewer, 3D Slicer 5.12.4 for Linux unpacked to `~/Slicer-5.12.4-linux-amd64` (or `SLICER_EXE`). Run from the repository root:

```bash
python3 tools/ctich_prepare.py extract --zip ~/Downloads/CT-ICH-PhysioNet.zip --out ~/data
./deploy/local/ich.sh init --data-dir ~/data/CT-ICH-PhysioNet
./deploy/local/ich.sh start
./deploy/local/ich.sh load 070 054 081 --interval 30
./deploy/local/ich.sh slicer
```

The commands are those of the Windows table, written `./deploy/local/ich.sh <command>`, with `--data-dir`, `--import-from` and `--interval` for the options. `test` needs `pytest` and `highdicom` in the Python it runs with.

## Status

Checked on 2026-12-03 on Windows 11 with Docker Desktop 29.9: `init -ImportFrom`, `start` (rebuilding the gateway from `main`), `status`, `load` and `logs`; a loaded case came back from the AI as POSITIVE in about 30 s.

Checked on 2026-12-03 on Ubuntu (kernel 7.0) with Docker Engine 29.10 and Compose 5.8: `init`, `start`, `status`, `load`, `pause-ai`, `resume-ai` and `logs`. Cases 070 and 081 came back POSITIVE (30.7 and 40.9 mL) and 054 NEGATIVE, 20 to 25 s after the gateway received each series, with the SEG (series 900) and SR (series 901) in the PACS. With `RESEARCH_SELECT=all`, a case reached the research Orthanc de-identified (`ANON-` patient, `2.25.` UIDs). A study stored while the worker was stopped was analysed after `resume-ai`. With Slicer 5.12.4 for Linux, the module self-test passed (14 tests), and a scripted run of the module against this stack listed unconfirmed positive studies first, opened a study in 1.6 s with the AI mask hidden, asked once whether the study was read before showing the mask, stored a correction as series 950 (forwarded to the research Orthanc as `unreviewed`) and posted Confirm. The real `hemorrhage_approved` model is not part of this stack, so the research server offers only `hemorrhage_click` (no `hemorrhage_dev` weights).

## Next steps

- Add the MONAI Label inference server (`AI_PROFILE=monai`) once the AI team's bundle is in the registry.

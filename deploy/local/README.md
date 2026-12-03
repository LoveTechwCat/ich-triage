# Local stack on one Windows machine

## Purpose

Run the whole system on one Windows PC with Docker Desktop, for development and demos: PACS (dcm4chee), gateway (Orthanc, AI worker, Triage API, mock AI), research Orthanc, and 3D Slicer with the ICH Triage module. CT-ICH volumes take the place of a CT scanner.

It reuses the staging compose projects in [`deploy/staging`](../staging) unchanged. [`windows/`](windows) holds one override per project that keeps data in Docker volumes instead of bind mounts, because PostgreSQL refuses a data directory on an NTFS bind mount. [`ich.ps1`](ich.ps1) wraps the commands.

## Interfaces

| What | Where |
|---|---|
| PACS DICOMweb (for Slicer) | `http://127.0.0.1:8080/dcm4chee-arc/aets/DCM4CHEE/rs` |
| PACS viewer (OHIF), archive UI | `http://127.0.0.1:8080/`, `http://127.0.0.1:8080/dcm4chee-arc/ui2` |
| Triage API (for Slicer) | `http://127.0.0.1:8090/api/v1` |
| Gateway Orthanc, research Orthanc | `http://127.0.0.1:8042` (user `ai`), `http://127.0.0.1:8043` (user `gateway`); passwords in `deploy/staging/secrets.env` |
| DICOM | PACS 11112 (loader), 11113 (AI results); gateway 4242 |

Every port listens on 127.0.0.1 only. The AI is the mock AI, which answers with the CT-ICH ground-truth mask: say so in a demo.

## Use

Needs Docker Desktop (about 8 GB of memory for its VM), Git for Windows (for `generate-env.sh`), Python 3.12 and 3D Slicer 5.12.4. Run from the repository root; if PowerShell refuses scripts, use `powershell -ExecutionPolicy Bypass -File .\deploy\local\ich.ps1 <command>`.

First time, unpack CT-ICH and write the settings:

```powershell
python tools\ctich_prepare.py extract --zip $HOME\Downloads\CT-ICH-PhysioNet.zip --out D:\data
.\deploy\local\ich.ps1 init -DataDir D:\data\CT-ICH-PhysioNet
```

`init` writes `deploy/staging/servers.env` for one machine (every host `host.docker.internal`, ports on 127.0.0.1, PACS web on 8080, mock AI, research copies on) and runs `generate-env.sh`, which creates `secrets.env` once. Both files stay out of git. Keep a copy of `secrets.env`: the databases and buckets use its passwords. To reuse the settings of an existing stack, `init -ImportFrom <folder with servers.env and secrets.env>`.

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

## Status

Checked on 2026-12-03 on Windows 11 with Docker Desktop 29.9: `init -ImportFrom`, `start` (rebuilding the gateway from `main`), `status`, `load` and `logs`; a loaded case came back from the AI as POSITIVE in about 30 s. The research MONAI Label server and the real `hemorrhage_approved` model are not part of this stack.

## Next steps

- Add the MONAI Label inference server (`AI_PROFILE=monai`) once the AI team's bundle is in the registry.

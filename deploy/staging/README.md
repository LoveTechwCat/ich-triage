# Staging deployment

Five servers, one Docker Compose project each. No high availability, no Keycloak, no cloud backup; the inference server runs on CPU unless the GPU override is used.

| Server | Directory | Services | Published ports |
|---|---|---|---|
| PACS | `pacs/` | dcm4chee-arc-light 5.35.2, OpenLDAP, OHIF Viewer 3.13.13 with the ICH Triage panel ([`services/ohif-ich-triage`](../../services/ohif-ich-triage)) | 80 (HTTP), 11112 (DICOM), 2575 (HL7), 11113 (AI results) |
| Gateway | `gateway/` | Orthanc 26.9.1 (PostgreSQL index, S3 storage, DICOMweb), AI worker, Triage API, MONAI Label inference server (`hemorrhage_approved`) or the mock AI | 4242 (DICOM), 8042 (HTTP), 8090 (Triage API), 11115 (IAN to the AI worker) |
| Database | `database/` | PostgreSQL 17: databases `pacsdb`, `orthanc` and `ai` (AI jobs and reviews) | 5432 |
| Storage | `storage/` | SeaweedFS 4.47: buckets `pacs`, `orthanc`, `research` | 8333 (S3) |
| Research | `research/` | Research Orthanc (de-identified CT, every label version), MONAI Label research server (`hemorrhage_dev`) | 8043 (HTTP), 8000 (MONAI Label) |

## Data directories

All persistent data lives under `DATA_ROOT` (default `/data/apps`), one directory per component:

| Server | Directory | Owner (uid:gid) |
|---|---|---|
| Database | `medical-ai-postgresql/data` | 999:999 |
| Storage | `medical-ai-seaweedfs/data` | 0:0 |
| PACS | `medical-ai-openldap/data`, `medical-ai-openldap/config` | 100:101 |
| PACS | `medical-ai-dcm4chee/wildfly`, `medical-ai-dcm4chee/storage` | 1023:1023 |
| Gateway | `medical-ai-orthanc/db`, `medical-ai-registry` | 0:0 |
| Research | `medical-ai-research/{orthanc,monai-cache,models,datasets}`, `medical-ai-registry` | 0:0 |

No Docker named volume is used, so `docker compose down -v` never deletes data. Deleting data requires removing these directories explicitly.

## First installation

On the administration machine, inside this directory:

```bash
cp servers.env.example servers.env    # set the four server addresses, DATA_ROOT, ports
./generate-env.sh                     # creates secrets.env once, then <server>/.env for each server
```

`secrets.env` holds every password and key, shared by the four servers. Keep a protected copy: a new
`secrets.env` no longer matches the existing databases and buckets. The script never prints secret values.

Copy the repository (with the generated `.env` files) to each server, then on each server, in this order:

```bash
./init-dirs.sh database && (cd database && docker compose up -d)
./init-dirs.sh storage  && (cd storage  && docker compose up -d)
./init-dirs.sh pacs     && (cd pacs     && docker compose up -d)
./init-dirs.sh gateway  && (cd gateway  && docker compose up -d)
./init-dirs.sh research && (cd research && docker compose up -d)
```

Each server needs its own sub-directory, `init-dirs.sh` and its `.env`; the gateway and research servers also
build images from `services/` and `tools/` at the repository root.

## Re-running

Every step can be run again without damage:

- `generate-env.sh` reuses `secrets.env` and only rewrites the `.env` files (for example after an address change).
- `init-dirs.sh` keeps existing directories and their content, and resets owner and mode.
- `docker compose up -d` re-runs the one-shot setup service of the server:
  - `postgresql-setup` creates or updates the `orthanc` role and database and the `ai` database with its roles
    `ai_worker` (owner) and `triage_api`, and restricts each database to its own roles. The AI worker creates its
    tables at start.
  - `seaweedfs-setup` creates only the missing buckets.
  - `ldap-setup` applies `pacs/ldap/staging.ldif.in`: entries are added once, and values that depend on `.env` are replaced, then the running archive reloads its configuration.

## Configuration applied to the archive

`pacs/ldap/staging.ldif.in`, on top of the default dcm4chee configuration:

1. Image files go to the bucket `pacs` on the storage server.
2. AE `DCM4CHEE` accepts only the calling AE titles in `PACS_ACCEPTED_CALLING_AETS`.
3. Every CT series is exported to the Orthanc gateway (AE `ORTHANC`) 10 seconds after its last instance; export tasks are polled every 2 seconds.
   A second rule exports a radiologist's corrected mask the same way: a SEG series whose Manufacturer is
   `ich-triage-slicer` (saved from 3D Slicer over STOW-RS). AI SEGs (`medical-ai`) never match.
4. After each export to the gateway, the PACS sends an Instance Availability Notification to AE `AI_WORKER` (`IAN_HOST`:`IAN_PORT`, the gateway server), so the AI worker starts as soon as the gateway holds the whole series.
5. AE `AI_RESULTS` on port 11113 accepts only calling AE `ORTHANC`, and only Secondary Capture, Segmentation and Comprehensive SR objects.

## Network

Docker publishes ports through its own iptables rules, which bypass UFW. Restrict access with `BIND_ADDRESS`
and with rules in the `DOCKER-USER` chain. The gateway must not reach PACS ports 11112 and 80; it reaches the
PACS only on port 11113. The PACS reaches the gateway server on 4242 (export) and 11115 (IAN).

## Loading a NIfTI dataset

`tools/` converts NIfTI head CT volumes into DICOM CT series with synthetic patient data and stores them to
the PACS as AE `DATASET_LOADER`. UIDs are derived from the file name, so loading a file again overwrites the
same instances instead of creating a new study.

```bash
docker build -t medical-ai-staging-tools tools
docker run --rm -v /path/to/ct_scans:/ct:ro medical-ai-staging-tools --host <PACS_HOST> /ct/049.nii /ct/066.nii
```

For CT-ICH, unpack and check the zip with [`tools/ctich_prepare.py`](../../tools/ctich_prepare.py) first, then load
only the clinical set of [`tools/ctich_split.csv`](../../tools/ctich_split.csv). `--interval` makes the studies arrive
one by one, as from a scanner:

```bash
python ../../tools/ctich_prepare.py extract --zip CT-ICH-PhysioNet.zip --out /data
CASES=$(python ../../tools/ctich_prepare.py list --data /data/CT-ICH-PhysioNet --set clinical | xargs -n1 basename | sed 's|^|/ct/|')
docker run --rm -v /data/CT-ICH-PhysioNet/ct_scans:/ct:ro medical-ai-staging-tools --host <PACS_HOST> --interval 60 $CASES
```

Viewer: `http://<PACS_HOST>/`. Archive UI: `http://<PACS_HOST>/dcm4chee-arc/ui2`.

## AI inference (gateway project)

The gateway project runs four services, built from [`services/`](../../services) and [`tools/`](../../tools):

| Service | Built from | Role |
|---|---|---|
| `orthanc` | [`services/gateway`](../../services/gateway) | Receives CT series and radiologist fixes from AE `DCM4CHEE` only, uncompressed only; sends results to AE `AI_RESULTS` |
| `ai-worker` | [`services/ai-worker`](../../services/ai-worker) | Job table in database `ai`, checks, NIfTI, inference call, SEG + SR, research copy, fix forwarding |
| `triage-api` | [`services/triage-api`](../../services/triage-api) | AI state per study, reviews and live events for the Slicer module, on port `TRIAGE_API_PORT` (8090) |
| `monai` or `mock-ai` | [`services/monai-app`](../../services/monai-app) or [`tools/mock_ai.py`](../../tools/mock_ai.py) | Inference server, chosen by `AI_PROFILE` in `servers.env` |

For each CT series the PACS exports, the worker:

1. creates a job from the first instance and runs it once the gateway holds every instance the PACS's IAN lists,
   or else once the series is stable (or after 3 minutes without a new instance, if Orthanc restarted and lost the
   stable event);
2. skips, with a reason, any series that is not one complete CT volume (plan 2.2): localizer, burned-in
   annotation, fewer than 10 slices, mixed orientations, uneven spacing;
3. converts the series to one NIfTI volume and posts it to `AI_SEGMENT_URL`; the mask must come back on the same
   grid, with the model version in its header;
4. sends the AI SEG (series 900, only when the mask is not empty) and then the AI SR (series 901, always) to the
   PACS through Orthanc, with 3 retries. The UIDs depend on the CT series and the model version, so a rerun
   replaces the result;
5. copies the case de-identified (keyed hash with `DEID_KEY`) to the research Orthanc, with the mask as a `draft`,
   only when `RESEARCH_SELECT` selects its accession number;
6. for a radiologist fix (a SEG from `ich-triage-slicer`, sent on by the PACS's second export rule), never runs the
   AI and, when `RESEARCH_SELECT` selects the case, rebuilds the fix on the de-identified CT and stores both on the research Orthanc, labelled `unreviewed`
   with author role `radiologist`.

To use the mock AI instead of MONAI (CT-ICH ground truth, matched by voxel content, so a correct overlay proves the
geometry end to end), set in `servers.env`, then run `./generate-env.sh` and `docker compose up -d` in `gateway/`:

```bash
AI_PROFILE=mock
AI_SEGMENT_URL=http://mock-ai:8000/infer/hemorrhage_approved
CTICH_DATA_DIR=/data/CT-ICH-PhysioNet
```

On a GPU server, build the inference server with CUDA and give it the GPU:
`docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d`.

Time per job, from the last CT instance on the gateway to the SR stored by the PACS, with the median and the worst:

```bash
docker compose -f gateway/docker-compose.yml exec ai-worker ai-worker timings
```

## MONAI Label, label store and registry

One app ([`services/monai-app`](../../services/monai-app)) runs as two servers that differ only in `--conf models`:

- the inference server (gateway project) runs `hemorrhage_approved`, the version named in
  `medical-ai-registry/hemorrhage/approved`. Its datastore is an empty folder: each volume arrives in the
  request and its temporary file is deleted after the response.
- the research server (research project) runs `hemorrhage_dev` for 3D Slicer (MONAILabel extension) and
  training. Its datastore is the research Orthanc over DICOMweb; `/cache` holds downloaded copies only.

The research Orthanc is the label store. Each SEG series has one Orthanc label for its status: `draft` (AI
result, opened by Slicer as the image's original label), `unreviewed` (a save from MONAI Label, author in
the request params) or `reviewed`. Training copies the newest reviewed label of each CT into
`medical-ai-research/datasets/<dataset>` with a manifest, trains, and publishes a `candidate` version to the
registry. A version reaches patients only after approval; the inference server reloads it without restart.

```bash
# seed the label store with CT-ICH ground truth as reviewed labels, keeping three cases for the clinical path
RESEARCH_PASSWORD=... docker run --rm --network host -e RESEARCH_USER=gateway -e RESEARCH_PASSWORD \
  -v "$PWD/tools:/tools:ro" -v "$PWD/../../tools:/mock:ro" -v "$PWD/../../services/ai-worker:/ai-worker:ro" \
  -v /path/to/CT-ICH-PhysioNet:/data:ro --entrypoint python medical-ai/monai-label:0.8.8 /tools/seed_research.py \
  --orthanc http://<RESEARCH_HOST>:8043 --dataset /data --exclude 054 070 078
# train: POST http://<RESEARCH_HOST>:8000/train/hemorrhage_dev (params: max_epochs, device, ...)
docker compose -f research/docker-compose.yml exec monai python /app/lib/research.py list       # label versions
docker compose -f research/docker-compose.yml exec monai python /app/lib/research.py review <SEG UID>
docker compose -f research/docker-compose.yml exec monai python /app/lib/registry.py approve v1
```

Self-checks of the app and of the other AI services: see their READMEs under [`services/`](../../services).

## Local test on one machine

Run the five projects on one host and let them reach each other through the Docker bridge:

```bash
sed -e 's/^\(PACS\|GATEWAY\|DATABASE\|STORAGE\|RESEARCH\)_HOST=.*/\1_HOST=host.docker.internal/' \
    -e "s|^DATA_ROOT=.*|DATA_ROOT=$HOME/medical-ai-staging-data|" \
    -e 's/^BIND_ADDRESS=.*/BIND_ADDRESS=172.17.0.1/' -e 's/^ARC_JAVA_HEAP=.*/ARC_JAVA_HEAP=1g/' \
    -e 's|^RESEARCH_URL=.*|RESEARCH_URL=http://host.docker.internal:8043|' \
    servers.env.example > servers.env
```

Then follow the installation steps above; the viewer is at `http://172.17.0.1/`, and the loader needs
`--add-host host.docker.internal:host-gateway --host host.docker.internal`.

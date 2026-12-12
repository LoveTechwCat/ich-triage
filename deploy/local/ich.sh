#!/usr/bin/env bash
# Runs the whole ICH triage system on one Linux machine with Docker Engine: PACS, gateway with the AI worker,
# Triage API and mock AI, research Orthanc and research MONAI Label server, and 3D Slicer with the ICH Triage module.
#
# Uses the staging compose projects in deploy/staging with two overrides per project: windows/<project>.yml keeps
# data in Docker volumes, linux/<project>.yml joins the containers that talk across projects to the network
# medical-ai-local. Docker Engine cannot reach ports published on 127.0.0.1 through host.docker.internal, so the
# projects find each other by network alias instead (ich-database, ich-storage, ich-pacs, ich-gateway, ich-research).
#
#   init [--data-dir DIR] [--import-from DIR]   write servers.env for this machine and generate the .env files
#   start                                       start every container, rebuild the gateway images, wait for PACS and AI
#   status                                      containers, PACS and Triage API health
#   load 081 100 [--interval 30]                store CT-ICH cases in the PACS, as a scanner would
#   slicer                                      open 3D Slicer with the ICH Triage module (SLICER_EXE or --slicer PATH)
#   pause-ai | resume-ai                        stop or start the AI worker
#   logs [service]                              last 50 lines of a container's log (default ai-worker)
#   test                                        pytest suites that need no running system
#   stop                                        stop every container; data stays in the Docker volumes
set -euo pipefail

REPO=$(cd "$(dirname "$0")/../.." && pwd)
STAGING=$REPO/deploy/staging
LOCAL=$REPO/deploy/local
NETWORK=medical-ai-local
PACS_URL=http://127.0.0.1:8080/dcm4chee-arc/aets/DCM4CHEE/rs
TRIAGE_URL=http://127.0.0.1:8090/api/v1
SLICER_VERSION=5.12.4

say() { printf '\033[36m== %s\033[0m\n' "$*"; }
die() { echo "$*" >&2; exit 1; }

compose() {
  local project=$1
  shift
  docker compose --project-directory "$STAGING/$project" \
    -f "$STAGING/$project/docker-compose.yml" -f "$LOCAL/windows/$project.yml" -f "$LOCAL/linux/$project.yml" "$@"
}

setting() {
  [ -f "$STAGING/servers.env" ] || die "deploy/staging/servers.env is missing: run ./deploy/local/ich.sh init first"
  sed -n "s/^$1=//p" "$STAGING/servers.env" | tail -1 | tr -d '"'
}

set_line() {
  sed -i "s|^$1=.*|$1=$2|" "$3"
}

wait_url() {
  local what=$1 url=$2 pattern=$3 seconds=$4 body
  local deadline=$((SECONDS + seconds))
  while [ $SECONDS -lt $deadline ]; do
    if body=$(curl -fsS -m 5 -w ' HTTP%{http_code}' "$url" 2>/dev/null) && grep -q "$pattern" <<<"$body"; then
      echo "   $what ready"
      return 0
    fi
    sleep 5
  done
  echo "   $what not ready after $seconds s; check ./deploy/local/ich.sh status" >&2
}

cmd_init() {
  local data_dir="" import_from=""
  while [ $# -gt 0 ]; do
    case $1 in
      --data-dir) data_dir=$(realpath "$2"); shift 2 ;;
      --import-from) import_from=$2; shift 2 ;;
      *) die "unknown option $1" ;;
    esac
  done
  cd "$STAGING"
  if [ -n "$import_from" ]; then
    say "copying servers.env and secrets.env from $import_from"
    cp "$import_from/servers.env" "$import_from/secrets.env" .
  elif [ ! -f servers.env ]; then
    [ -n "$data_dir" ] || die "give --data-dir, the unpacked CT-ICH-PhysioNet folder (tools/ctich_prepare.py extract)"
    say "writing servers.env for one machine"
    cp servers.env.example servers.env
    set_line PACS_HOST ich-pacs servers.env
    set_line GATEWAY_HOST ich-gateway servers.env
    set_line DATABASE_HOST ich-database servers.env
    set_line STORAGE_HOST ich-storage servers.env
    set_line RESEARCH_HOST ich-research servers.env
    set_line DATA_ROOT /unused servers.env
    set_line BIND_ADDRESS 127.0.0.1 servers.env
    set_line HTTP_PORT 8080 servers.env
    set_line ARC_JAVA_HEAP 1g servers.env
    set_line AI_PROFILE mock servers.env
    set_line AI_SEGMENT_URL http://mock-ai:8000/infer/hemorrhage_approved servers.env
    # The mock gives each CT-ICH slice its recorded subtype, so the worklist shows subtypes and critical studies.
    set_line AI_LABEL_TABLE subtypes servers.env
    set_line CTICH_DATA_DIR "$data_dir" servers.env
    # Container port of the research Orthanc: the gateway reaches it on the shared network, not through the host.
    set_line RESEARCH_URL http://ich-research:8042 servers.env
  fi
  if [ -n "$data_dir" ] && [ -z "$import_from" ]; then
    set_line CTICH_DATA_DIR "$data_dir" servers.env
  fi
  grep -q '^IAN_HOST=' servers.env || echo "IAN_HOST=" >> servers.env
  set_line IAN_HOST ich-ai-worker servers.env
  say "generating the .env files (secrets.env is created once and kept)"
  ./generate-env.sh
}

cmd_start() {
  docker network inspect "$NETWORK" >/dev/null 2>&1 || docker network create "$NETWORK" >/dev/null
  say "database"; compose database up -d
  say "storage"; compose storage up -d
  say "PACS"; compose pacs up -d
  say "research Orthanc and research MONAI Label server, built from this checkout"
  compose research up -d --build orthanc monai
  say "gateway (Orthanc, AI worker, Triage API, mock AI), built from this checkout"
  compose gateway up -d --build --remove-orphans
  say "waiting for the PACS and the AI (dcm4chee and the mock AI take a few minutes)"
  wait_url PACS "$PACS_URL/studies?limit=1" 'HTTP20[04]' 300
  wait_url AI "$TRIAGE_URL/health" '"inference": *"up"' 300
  cmd_status
}

cmd_status() {
  docker ps -a --filter name=medical-ai --format 'table {{.Names}}\t{{.Status}}'
  local code
  code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "$PACS_URL/studies?limit=1" || true)
  if [[ $code == 20[04] ]]; then echo "PACS: HTTP $code at $PACS_URL"; else echo "PACS: not answering"; fi
  curl -fsS -m 5 "$TRIAGE_URL/health" 2>/dev/null \
    | python3 -c "import json,sys; h=json.load(sys.stdin); print('AI: worker %s, inference %s, model %s' % (h.get('worker'), h.get('inference'), h.get('modelVersion')))" \
    || echo "AI: Triage API not answering"
}

cmd_load() {
  local interval=30 cases=()
  while [ $# -gt 0 ]; do
    case $1 in
      --interval) interval=$2; shift 2 ;;
      *) cases+=("$1"); shift ;;
    esac
  done
  [ ${#cases[@]} -gt 0 ] || die "name the cases, for example: ./deploy/local/ich.sh load 081 100"
  local scans
  scans=$(setting CTICH_DATA_DIR)/ct_scans
  [ -d "$scans" ] || die "no ct_scans folder in CTICH_DATA_DIR ($scans): run ./deploy/local/ich.sh init --data-dir <CT-ICH folder>"
  if ! docker image inspect medical-ai-staging-tools >/dev/null 2>&1; then
    say "building the loader image"
    docker build -q -t medical-ai-staging-tools "$STAGING/tools" >/dev/null
  fi
  local files=() c
  for c in "${cases[@]}"; do files+=("/ct/$(printf '%03d' "$((10#$c))").nii"); done
  say "storing ${cases[*]} in the PACS, $interval s apart"
  docker run --rm --network "$NETWORK" -v "$scans:/ct:ro" medical-ai-staging-tools \
    --host ich-pacs --interval "$interval" "${files[@]}"
}

cmd_slicer() {
  local exe=${SLICER_EXE:-$HOME/Slicer-$SLICER_VERSION-linux-amd64/Slicer}
  [ "${1:-}" = --slicer ] && exe=$2
  [ -x "$exe" ] || die "Slicer not found at $exe: unpack Slicer $SLICER_VERSION for Linux there, or set SLICER_EXE"
  say "Slicer: $exe"
  nohup "$exe" --additional-module-paths "$REPO/services/slicer-ich-triage/ICHTriage" >/dev/null 2>&1 &
  echo "Open the module from the module list: ICH > ICH Triage. PACS: $PACS_URL  Triage API: $TRIAGE_URL"
}

cmd_logs() {
  local service=${1:-ai-worker} name
  name=$(docker ps -a --format '{{.Names}}' | grep "^medical-ai-.*$service" | head -1)
  [ -n "$name" ] || die "no container matches $service"
  docker logs --tail 50 "$name"
}

cmd_test() {
  say "Slicer module (pytest)"
  (cd "$REPO/services/slicer-ich-triage" && python3 -m pytest -q)
  say "tools (pytest)"
  (cd "$REPO/tools" && python3 -m pytest -q)
  say "the AI worker and Triage API suites need PostgreSQL: see deploy/local/README.md"
}

cmd_stop() {
  local running
  running=$(docker ps -q --filter name=medical-ai)
  [ -z "$running" ] || docker stop $running >/dev/null
  say "stopped; data stays in the Docker volumes"
}

command=${1:-status}
[ $# -gt 0 ] && shift
case $command in
  init) cmd_init "$@" ;;
  start) cmd_start ;;
  status) cmd_status ;;
  load) cmd_load "$@" ;;
  slicer) cmd_slicer "$@" ;;
  pause-ai) docker stop medical-ai-gateway-ai-worker-1 >/dev/null; say "AI worker stopped" ;;
  resume-ai) docker start medical-ai-gateway-ai-worker-1 >/dev/null; say "AI worker started" ;;
  logs) cmd_logs "$@" ;;
  test) cmd_test ;;
  stop) cmd_stop ;;
  *) die "unknown command $command (init, start, status, load, slicer, pause-ai, resume-ai, logs, test, stop)" ;;
esac

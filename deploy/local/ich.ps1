<#
.SYNOPSIS
Run the whole ICH triage system on one Windows machine with Docker Desktop: PACS, gateway with the AI worker,
Triage API and mock AI, research Orthanc, and 3D Slicer with the ICH Triage module.

.DESCRIPTION
Uses the staging compose projects in deploy/staging, with the overrides in deploy/local/windows that keep data in
Docker volumes (PostgreSQL refuses a data directory on an NTFS bind mount). Settings are deploy/staging/servers.env
and secrets.env; neither is committed.

  init       Write servers.env for this machine (or copy it with -ImportFrom) and generate the .env files.
  start      Start every container, rebuild the gateway images from this checkout, wait until PACS and AI answer.
  status     Containers, PACS and Triage API health.
  load       Store CT-ICH cases in the PACS, as a scanner would: .\ich.ps1 load 081 100 -Interval 30
  slicer     Open 3D Slicer with the ICH Triage module.
  pause-ai   Stop the AI worker (the module shows "AI paused" after about 45 s).
  resume-ai  Start it again.
  logs       Last lines of a container's log: .\ich.ps1 logs ai-worker
  test       Run the pytest suites that need no running system.
  stop       Stop every container. Data stays in the Docker volumes.

.EXAMPLE
.\deploy\local\ich.ps1 init -DataDir D:\data\CT-ICH-PhysioNet

.EXAMPLE
.\deploy\local\ich.ps1 start
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet("init", "start", "status", "load", "slicer", "pause-ai", "resume-ai", "logs", "test", "stop")]
    [string]$Command = "status",
    [Parameter(Position = 1, ValueFromRemainingArguments = $true)]
    [string[]]$Items = @(),
    [string]$DataDir,
    [string]$ImportFrom,
    [int]$Interval = 30
)

$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Staging = Join-Path $Repo "deploy\staging"
$Overrides = Join-Path $PSScriptRoot "windows"
$PacsUrl = "http://127.0.0.1:8080/dcm4chee-arc/aets/DCM4CHEE/rs"
$TriageUrl = "http://127.0.0.1:8090/api/v1"
$Bash = "C:\Program Files\Git\bin\bash.exe"

function Say($text) { Write-Host "== $text" -ForegroundColor Cyan }

function Compose($project, [string[]]$arguments) {
    # docker writes its progress to stderr; Windows PowerShell turns that into errors when output is redirected,
    # so judge by the exit code alone.
    $ErrorActionPreference = "Continue"
    $files = @("-f", (Join-Path $Staging "$project\docker-compose.yml"), "-f", (Join-Path $Overrides "$project.yml"))
    & docker compose @files @arguments 2>&1 | ForEach-Object { "$_" }
    if ($LASTEXITCODE -ne 0) { throw "docker compose $project $($arguments -join ' ') failed" }
}

function Setting($name) {
    $file = Join-Path $Staging "servers.env"
    if (-not (Test-Path $file)) { throw "deploy\staging\servers.env is missing: run .\ich.ps1 init first" }
    $line = Get-Content $file | Where-Object { $_ -match "^$name=" } | Select-Object -Last 1
    if ($line) { return ($line -replace "^$name=", "").Trim('"') }
    return ""
}

function Wait-Docker {
    $ErrorActionPreference = "Continue"
    docker info --format "{{.ServerVersion}}" 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) { return }
    Say "starting Docker Desktop"
    Start-Process "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 5
        docker info --format "{{.ServerVersion}}" 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { return }
    }
    throw "Docker Desktop did not start"
}

function Wait-Url($what, $url, [scriptblock]$ready, $seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 $url
            if (& $ready $response) { Write-Host "   $what ready"; return }
        } catch { }
        Start-Sleep -Seconds 5
    }
    Write-Host "   $what not ready after $seconds s; check .\ich.ps1 status" -ForegroundColor Yellow
}

function Invoke-Init {
    Push-Location $Staging
    try {
        if ($ImportFrom) {
            Say "copying servers.env and secrets.env from $ImportFrom"
            Copy-Item (Join-Path $ImportFrom "servers.env"), (Join-Path $ImportFrom "secrets.env") $Staging -Force
        } elseif (-not (Test-Path "servers.env")) {
            if (-not $DataDir) { throw "give -DataDir, the unpacked CT-ICH-PhysioNet folder (tools\ctich_prepare.py extract)" }
            Say "writing servers.env for one machine"
            $data = (Resolve-Path $DataDir).Path -replace "\\", "/"
            $text = (Get-Content "servers.env.example" -Raw)
            $text = $text -replace "(?m)^(PACS|GATEWAY|DATABASE|STORAGE|RESEARCH|IAN)_HOST=.*", '$1_HOST=host.docker.internal'
            $text = $text -replace "(?m)^DATA_ROOT=.*", "DATA_ROOT=/unused"
            $text = $text -replace "(?m)^BIND_ADDRESS=.*", "BIND_ADDRESS=127.0.0.1"
            $text = $text -replace "(?m)^HTTP_PORT=.*", "HTTP_PORT=8080"
            $text = $text -replace "(?m)^ARC_JAVA_HEAP=.*", "ARC_JAVA_HEAP=1g"
            $text = $text -replace "(?m)^AI_PROFILE=.*", "AI_PROFILE=mock"
            $text = $text -replace "(?m)^AI_SEGMENT_URL=.*", "AI_SEGMENT_URL=http://mock-ai:8000/infer/hemorrhage_approved"
            $text = $text -replace "(?m)^AI_LABEL_TABLE=.*", "AI_LABEL_TABLE=subtypes"
            $text = $text -replace "(?m)^CTICH_DATA_DIR=.*", "CTICH_DATA_DIR=$data"
            $text = $text -replace "(?m)^RESEARCH_URL=.*", "RESEARCH_URL=http://host.docker.internal:8043"
            [IO.File]::WriteAllText((Join-Path $Staging "servers.env"), $text.Replace("`r`n", "`n"))
        } elseif ($DataDir) {
            $data = (Resolve-Path $DataDir).Path -replace "\\", "/"
            $text = (Get-Content "servers.env" -Raw) -replace "(?m)^CTICH_DATA_DIR=.*", "CTICH_DATA_DIR=$data"
            [IO.File]::WriteAllText((Join-Path $Staging "servers.env"), $text.Replace("`r`n", "`n"))
        }
        Say "generating the .env files (secrets.env is created once and kept)"
        $ErrorActionPreference = "Continue"
        & $Bash generate-env.sh
        if ($LASTEXITCODE -ne 0) { throw "generate-env.sh failed" }
    } finally { Pop-Location }
}

function Invoke-Start {
    Wait-Docker
    Say "database"; Compose database @("up", "-d")
    Say "storage"; Compose storage @("up", "-d")
    Say "PACS"; Compose pacs @("up", "-d")
    Say "research Orthanc"; Compose research @("up", "-d", "orthanc")
    Say "gateway (Orthanc, AI worker, Triage API, mock AI), built from this checkout"
    Compose gateway @("up", "-d", "--build", "--remove-orphans")
    Say "waiting for the PACS and the AI (dcm4chee and the mock AI take a few minutes)"
    Wait-Url "PACS" "$PacsUrl/studies?limit=1" { param($r) $r.StatusCode -in 200, 204 } 300
    Wait-Url "AI" "$TriageUrl/health" { param($r) ($r.Content | ConvertFrom-Json).inference -eq "up" } 300
    Invoke-Status
}

function Invoke-Status {
    docker ps -a --filter "name=medical-ai" --format "table {{.Names}}\t{{.Status}}"
    try {
        $code = (Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 "$PacsUrl/studies?limit=1").StatusCode
        Write-Host "PACS: HTTP $code at $PacsUrl"
    } catch { Write-Host "PACS: not answering" -ForegroundColor Yellow }
    try {
        $health = Invoke-RestMethod -TimeoutSec 5 "$TriageUrl/health"
        Write-Host "AI: worker $($health.worker), inference $($health.inference), model $($health.modelVersion)"
    } catch { Write-Host "AI: Triage API not answering" -ForegroundColor Yellow }
}

function Invoke-Load {
    $ErrorActionPreference = "Continue"
    if (-not $Items) { throw "name the cases, for example: .\ich.ps1 load 081 100" }
    $data = Setting "CTICH_DATA_DIR"
    $scans = Join-Path ($data -replace "/", "\") "ct_scans"
    if (-not (Test-Path $scans)) { throw "no ct_scans folder in CTICH_DATA_DIR ($data): run .\ich.ps1 init -DataDir <CT-ICH folder>" }
    docker image inspect medical-ai-staging-tools 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Say "building the loader image"
        docker build -q -t medical-ai-staging-tools (Join-Path $Staging "tools") | Out-Null
    }
    $files = @($Items | ForEach-Object { "/ct/{0}.nii" -f $_.PadLeft(3, "0") })
    Say "storing $($Items -join ', ') in the PACS, $Interval s apart"
    docker run --rm -v "${scans}:/ct:ro" medical-ai-staging-tools --host host.docker.internal --interval $Interval @files
}

function Invoke-Test {
    Say "Slicer module (pytest)"
    Push-Location (Join-Path $Repo "services\slicer-ich-triage")
    try { python -m pytest -q } finally { Pop-Location }
    Say "tools (pytest)"
    Push-Location (Join-Path $Repo "tools")
    try { python -m pytest -q } finally { Pop-Location }
    Say "the AI worker and Triage API suites need PostgreSQL: see deploy\local\README.md"
}

if ($Command -in "pause-ai", "resume-ai", "logs", "stop", "test") { $ErrorActionPreference = "Continue" }
switch ($Command) {
    "init" { Invoke-Init }
    "start" { Invoke-Start }
    "status" { Invoke-Status }
    "load" { Invoke-Load }
    "slicer" { & (Join-Path $Repo "services\slicer-ich-triage\scripts\run-slicer-dev.ps1") }
    "pause-ai" { docker stop medical-ai-gateway-ai-worker-1 | Out-Null; Say "AI worker stopped" }
    "resume-ai" { docker start medical-ai-gateway-ai-worker-1 | Out-Null; Say "AI worker started" }
    "logs" {
        $service = if ($Items) { $Items[0] } else { "ai-worker" }
        $name = docker ps -a --format "{{.Names}}" | Where-Object { $_ -like "medical-ai-*$service*" } | Select-Object -First 1
        if (-not $name) { throw "no container matches $service" }
        docker logs --tail 50 $name
    }
    "test" { Invoke-Test }
    "stop" {
        $running = docker ps -q --filter "name=medical-ai"
        if ($running) { docker stop $running | Out-Null }
        Say "stopped; data stays in the Docker volumes"
    }
}

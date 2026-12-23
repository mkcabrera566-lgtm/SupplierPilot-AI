<#
.SYNOPSIS
  SupplierPilot AI — One-Click Local Demo Bootstrap (Windows PowerShell)
.DESCRIPTION
  Validates local prerequisites, starts Postgres + Redis with host port mappings
  via docker-compose.yml + compose.dev.yml, runs advisory-locked Alembic migrations,
  idempotently seeds demo-corp accounts, and honestly verifies backend readiness.
#>
param(
  [string]$DemoPassword = "",
  [switch]$PrepareOnly
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
  Write-Error "Missing backend virtualenv at '$VenvPython'. Create it first: cd backend; uv venv .venv --python 3.12; uv pip install -e '.[dev]'"
  exit 1
}

Write-Host "==> [1/4] Starting PostgreSQL 16 (pgvector) & Redis with dev host ports..." -ForegroundColor Cyan
Set-Location $RepoRoot
docker compose -f docker-compose.yml -f compose.dev.yml up -d --wait postgres redis
if ($LASTEXITCODE -ne 0) {
  Write-Error "Docker Compose failed to start postgres/redis (exit code $LASTEXITCODE)."
  exit $LASTEXITCODE
}

Write-Host "==> [2/4] Running advisory-locked Alembic migrations to head..." -ForegroundColor Cyan
Set-Location $BackendDir
& $VenvPython -m app.core.db.migrate
if ($LASTEXITCODE -ne 0) {
  Write-Error "Database migration failed (exit code $LASTEXITCODE)."
  exit $LASTEXITCODE
}

Write-Host "==> [3/4] Seeding local demo-corp tenant & accounts (idempotent)..." -ForegroundColor Cyan
$PreviousSeedPassword = $env:SEED_DEV_PASSWORD
try {
  $env:SEED_DEV_PASSWORD = $DemoPassword
  & $VenvPython -m app.cli seed-dev
} finally {
  $env:SEED_DEV_PASSWORD = $PreviousSeedPassword
}
if ($LASTEXITCODE -ne 0) {
  Write-Error "Seed failed (exit code $LASTEXITCODE)."
  exit $LASTEXITCODE
}

Write-Host "==> [4/4] Probing backend readiness (http://127.0.0.1:8000/health/ready)..." -ForegroundColor Cyan
$ApiReady = $false
try {
  $ready = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health/ready" -TimeoutSec 3
  if ($ready.status -eq "ready") {
    $ApiReady = $true
    Write-Host "    API Ready: $($ready | ConvertTo-Json -Compress)" -ForegroundColor Green
  }
} catch {
  Write-Host "    API is not running yet on http://127.0.0.1:8000." -ForegroundColor Yellow
}

Write-Host ""
if ($ApiReady) {
  Write-Host "SupplierPilot AI Demo Ready!" -ForegroundColor Green
  Write-Host "  Frontend URL : http://127.0.0.1:5173"
  Write-Host "  Backend API  : http://127.0.0.1:8000/docs"
} else {
  Write-Host "Infrastructure, migrations & demo-corp seed are ready (API not yet started)." -ForegroundColor Yellow
  Write-Host "Start the 3 local services in separate terminals:"
  Write-Host "  1) cd backend; .venv\Scripts\python.exe run_dev.py"
  Write-Host "  2) cd backend; .venv\Scripts\python.exe -m app.worker.runner --dispatch-mode=inline --poll-interval=1.5"
  Write-Host "  3) cd frontend; npm run dev"
  if (-not $PrepareOnly) {
    Write-Host ""
    Write-Host "Tip: Pass -PrepareOnly when invoking this script solely for DB/Redis bootstrap." -ForegroundColor DarkGray
  }
}
Write-Host "  Tenant Slug  : demo-corp"
Write-Host "  Accounts     : admin@demo.local | auditor@demo.local | reviewer@demo.local"

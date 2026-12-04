<#
.SYNOPSIS
  SupplierPilot AI — One-Click Local Demo Bootstrap (Windows PowerShell)
.DESCRIPTION
  Starts Postgres + Redis via Docker Compose, runs advisory-locked Alembic migrations,
  idempotently seeds the demo-corp accounts, and prints ready-to-use local URLs.
#>
param(
  [string]$DemoPassword = "Dev-xQ8jyYXIyifkEVTs!"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"

Write-Host "==> [1/4] Starting PostgreSQL 16 (pgvector) & Redis via Docker Compose..." -ForegroundColor Cyan
Set-Location $RepoRoot
docker compose up -d postgres redis | Out-Null

Write-Host "==> [2/4] Running advisory-locked Alembic migrations to head..." -ForegroundColor Cyan
Set-Location $BackendDir
& $VenvPython -m app.core.db.migrate

Write-Host "==> [3/4] Seeding local demo-corp tenant & accounts (idempotent)..." -ForegroundColor Cyan
$env:SEED_DEV_PASSWORD = $DemoPassword
& $VenvPython -m app.cli seed-dev

Write-Host "==> [4/4] Checking backend readiness (if API already running on :8000)..." -ForegroundColor Cyan
try {
  $ready = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health/ready" -TimeoutSec 3
  Write-Host "    API Ready: $($ready | ConvertTo-Json -Compress)" -ForegroundColor Green
} catch {
  Write-Host "    API not started yet. Start it in two terminals:" -ForegroundColor Yellow
  Write-Host "      1) cd backend; .venv\Scripts\python.exe run_dev.py"
  Write-Host "      2) cd backend; .venv\Scripts\python.exe -m app.worker.runner --dispatch-mode=inline --poll-interval=1.5"
  Write-Host "      3) cd frontend; npm run dev"
}

Write-Host ""
Write-Host "SupplierPilot AI Demo Ready!" -ForegroundColor Green
Write-Host "  Frontend URL : http://127.0.0.1:5173"
Write-Host "  Backend API  : http://127.0.0.1:8000/docs"
Write-Host "  Tenant Slug  : demo-corp"
Write-Host "  Accounts     : admin@demo.local | auditor@demo.local | reviewer@demo.local"
Write-Host "  Password     : $DemoPassword"

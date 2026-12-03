# Local Development Environment Report

- **Inspection Date**: 2026-12-03
- **Workspace Root**: `d:\AIwork\SupplierPilot-AI`
- **Isolation Check**: Confirmed `d:\AIwork` was empty prior to initialization; created a clean standalone directory and fresh Git repository on branch `main`. Zero reuse or modification of prior projects.

## Host Hardware & OS

| Component | Observed Value | Architectural Impact |
|---|---|---|
| OS | Microsoft Windows 11 Home (Build 10.0.26200) | Line endings (`.gitattributes` / LF in Docker scripts) and Windows Docker volume performance must be handled carefully. |
| CPU | Intel Core i9-13900HX (24 Cores / 32 Logical) | Strong local build, parsing, and concurrent test execution capacity. |
| RAM | 15.75 GB Total (~2.11 GB free at check time) | **Critical constraint**: Local Docker stack must remain lean (PostgreSQL+pgvector + Redis; avoid mandatory JVM/heavyweight vector DBs or search engines in default local profile). |
| Disk | `D:` 215.72 GB free / `C:` 26.21 GB free | Keep project files, virtualenvs, and local storage on `D:`. Watch `C:` disk pressure from Docker Desktop WSL2 VHDX. |

## Installed Tooling Audit

| Tool | Status | Version / Path | Notes |
|---|---|---|---|
| Git | Installed & Configured | `git 2.53.0.windows.2` (`D:\comfyUI\Git\cmd\git.exe`) | Global `user.name` and `user.email` configured. |
| Docker CLI | Installed | `Docker 29.9.3` + `Compose v5.7.0` | **Daemon currently stopped** (`dockerDesktopLinuxEngine` pipe unavailable). `docker compose config` validation works offline; container runtime verification requires starting Docker Desktop. |
| Python (`uv` / `py`) | Installed | `uv 0.12.3`, `Python 3.12.9` (`D:\uv\bin\python3.12.exe`), `Python 3.14.7` | Note: `python` in PATH resolves to WindowsApps stub; standardize backend tooling on `uv` pinned to Python `3.12`. |
| Node.js / npm | Installed | `Node v24.14.1`, `npm 11.11.0` | `pnpm` is not installed; standardize frontend scripts on `npm` (or lockfile-driven `npm ci`) for zero-friction local & Docker builds. |
| Codex CLI | Installed & Authenticated | `codex-cli 0.170.0` (ChatGPT login active) | Available for real independent Round 2 / Round 4 architectural reviews and Phase 1 implementation tasks. |
| Native `psql` / `redis-cli` | Not Installed | N/A | Use containerized `docker compose exec postgres psql` and `docker compose exec redis redis-cli` in dev workflows. |

## Actionable Recommendations

1. **Python Standardization**: Use `uv` with `requires-python = ">=3.12,<3.13"` to avoid WindowsApps stub issues and stay aligned with stable ecosystem wheels (`psycopg`, `pgvector`, `langgraph`, `celery`).
2. **Docker Desktop**: Start Docker Desktop before running `docker compose up -d`; set memory limits in `docker-compose.yml` so the local stack fits safely within a 16 GB host.
3. **Frontend Package Manager**: Use `npm` with `package-lock.json` so both Windows developers and Linux Docker builds work consistently without extra package-manager installation.

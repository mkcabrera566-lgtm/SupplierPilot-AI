#!/bin/sh
# SupplierPilot AI — Advisory-Locked Controlled Upgrade Script (ADR-012 / M4.3)
set -eu

echo "[1/2] Running advisory-locked Alembic migrations to head..."
python -m app.core.db.migrate

echo "[2/2] Checking API readiness probe..."
API_URL="${API_URL:-http://127.0.0.1:8000}"
curl -fsS "${API_URL}/health/ready"
printf '\nUpgrade completed cleanly.\n'

#!/bin/sh
# SupplierPilot AI — Isolated Backup Restore & Integrity Verification Drill (ADR-012 / M4.3)
set -eu

BACKUP_DIR="${1:?Usage: restore-verify.sh <backup_dir>}"
PG_CONTAINER="${PG_CONTAINER:-supplierpilot-ai-postgres-1}"
PG_USER="${PG_SUPERUSER:-postgres}"
VERIFY_DB="sp_restore_verify_$(date -u +%s)"
T0="$(date +%s)"

echo "[1/4] Verifying SHA-256 cryptographic manifest..."
(
  cd "${BACKUP_DIR}"
  sha256sum -c manifest.sha256
)

echo "[2/4] Creating isolated verification database ${VERIFY_DB}..."
docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d postgres -v ON_ERROR_STOP=1 \
  -c "CREATE DATABASE ${VERIFY_DB};" >/dev/null

cleanup() {
  docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d postgres \
    -c "DROP DATABASE IF EXISTS ${VERIFY_DB} WITH (FORCE);" >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "[3/4] Restoring pg_dump -Fc into ${VERIFY_DB}..."
docker exec -i "${PG_CONTAINER}" pg_restore -U "${PG_USER}" -d "${VERIFY_DB}" --no-owner --exit-on-error < "${BACKUP_DIR}/database.dump"

echo "[4/4] Verifying schema revision, RLS table count, and storage archive..."
REV="$(docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${VERIFY_DB}" -tAc "SELECT version_num FROM alembic_version LIMIT 1;")"
RLS_COUNT="$(docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${VERIFY_DB}" -tAc "SELECT COUNT(*) FROM pg_class WHERE relforcerowsecurity = true;")"
tar -tzf "${BACKUP_DIR}/storage.tar.gz" >/dev/null

T1="$(date +%s)"
RTO="$((T1 - T0))"
echo "RESTORE_VERIFY_OK revision=${REV} force_rls_tables=${RLS_COUNT} rto_seconds=${RTO}"

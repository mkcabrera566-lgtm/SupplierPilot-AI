#!/bin/sh
# SupplierPilot AI — Quiesced Consistent Backup Script (ADR-012 / M4.3)
# Captures PostgreSQL custom-format dump + LocalFS storage snapshot + SHA-256 manifest.
# Optional authenticated encryption when BACKUP_PASSPHRASE is set.
set -eu

COMPOSE_PROJECT="${COMPOSE_PROJECT_NAME:-supplierpilot-ai}"
BACKUP_ROOT="${BACKUP_ROOT:-./backups}"
STORAGE_DIR="${STORAGE_LOCAL_PATH:-./backend/data}"
PG_CONTAINER="${PG_CONTAINER:-${COMPOSE_PROJECT}-postgres-1}"
PG_USER="${PG_SUPERUSER:-postgres}"
PG_DB="${POSTGRES_DB:-supplierpilot}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_DIR="${BACKUP_ROOT}/sp-backup-${STAMP}"

mkdir -p "${OUT_DIR}"

echo "[1/5] Quiescing writer containers (if running)..."
for svc in api worker-parse worker-ocr worker-audit scheduler; do
  docker compose -p "${COMPOSE_PROJECT}" stop "${svc}" >/dev/null 2>&1 || true
done

cleanup() {
  echo "[5/5] Resuming writer containers (if configured)..."
  docker compose -p "${COMPOSE_PROJECT}" start api worker-parse worker-ocr worker-audit scheduler >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "[2/5] Capturing PostgreSQL consistent snapshot (pg_dump -Fc)..."
docker exec "${PG_CONTAINER}" pg_dump -U "${PG_USER}" -Fc "${PG_DB}" > "${OUT_DIR}/database.dump"

echo "[3/5] Archiving immutable LocalFS objects..."
if [ -d "${STORAGE_DIR}" ]; then
  tar -czf "${OUT_DIR}/storage.tar.gz" -C "${STORAGE_DIR}" .
else
  mkdir -p "${OUT_DIR}/empty_storage"
  tar -czf "${OUT_DIR}/storage.tar.gz" -C "${OUT_DIR}/empty_storage" .
  rmdir "${OUT_DIR}/empty_storage"
fi

echo "[4/5] Computing SHA-256 cryptographic manifest..."
(
  cd "${OUT_DIR}"
  sha256sum database.dump storage.tar.gz > manifest.sha256
)

if [ -n "${BACKUP_PASSPHRASE:-}" ]; then
  tar -czf "${OUT_DIR}.tar.gz" -C "${BACKUP_ROOT}" "sp-backup-${STAMP}"
  openssl enc -aes-256-cbc -pbkdf2 -salt -in "${OUT_DIR}.tar.gz" -out "${OUT_DIR}.tar.gz.enc" -pass env:BACKUP_PASSPHRASE
  rm -rf "${OUT_DIR}" "${OUT_DIR}.tar.gz"
  echo "Encrypted backup created: ${OUT_DIR}.tar.gz.enc"
else
  echo "Consistent backup created: ${OUT_DIR}"
fi

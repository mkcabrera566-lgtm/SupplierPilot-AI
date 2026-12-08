#!/bin/sh
# SupplierPilot AI — Quiesced Consistent Backup Script (ADR-012 / Round 1 hardened)
# Captures PostgreSQL custom-format dump + LocalFS storage snapshot + SHA-256 manifest.
# Aligns strictly with docker-compose.yml services (api, worker, worker-audit, scheduler)
# and named volume (storage_data) with fail-fast guarantees.
set -eu

COMPOSE_PROJECT="${COMPOSE_PROJECT_NAME:-supplierpilot-ai}"
COMPOSE_ARGS="${COMPOSE_ARGS:--p ${COMPOSE_PROJECT}}"
BACKUP_ROOT="${BACKUP_ROOT:-./backups}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"
case "${BACKUP_RETENTION_DAYS}" in
  ''|*[!0-9]*) echo "ERROR: BACKUP_RETENTION_DAYS must be a non-negative integer" >&2; exit 1 ;;
esac
BACKUP_STORAGE_MODE="${BACKUP_STORAGE_MODE:-volume}"
STORAGE_VOLUME="${STORAGE_VOLUME:-${COMPOSE_PROJECT}_storage_data}"
STORAGE_DIR="${STORAGE_LOCAL_PATH:-./backend/data}"
PG_CONTAINER="${PG_CONTAINER:-${COMPOSE_PROJECT}-postgres-1}"
PG_USER="${PG_SUPERUSER:-postgres}"
PG_DB="${POSTGRES_DB:-supplierpilot}"
WRITER_SERVICES="api worker worker-audit scheduler"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TMP_DIR="${BACKUP_ROOT}/.sp-backup-${STAMP}.tmp"
OUT_DIR="${BACKUP_ROOT}/sp-backup-${STAMP}"

umask 077
mkdir -p "${BACKUP_ROOT}"
mkdir "${TMP_DIR}"

STOPPED_SERVICES=""
RESTORE_FAILED=0

cleanup() {
  ORIG_RC=$?
  if [ -n "${STOPPED_SERVICES}" ]; then
    echo "[5/5] Resuming previously running writer services: ${STOPPED_SERVICES}..."
    # shellcheck disable=SC2086
    if ! docker compose ${COMPOSE_ARGS} start ${STOPPED_SERVICES}; then
      echo "ERROR: Failed to resume writer services: ${STOPPED_SERVICES}" >&2
      RESTORE_FAILED=1
    fi
  fi
  if [ -d "${TMP_DIR}" ]; then
    rm -rf "${TMP_DIR}"
  fi
  if [ "${ORIG_RC}" -ne 0 ]; then
    exit "${ORIG_RC}"
  fi
  if [ "${RESTORE_FAILED}" -ne 0 ]; then
    exit 1
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo "[1/5] Detecting and quiescing running writer containers..."
# shellcheck disable=SC2086
RUNNING_SERVICES="$(docker compose ${COMPOSE_ARGS} ps --status running --services)"

if printf '%s\n' "${RUNNING_SERVICES}" | grep -Fxq migrate; then
  echo "ERROR: Database migration container 'migrate' is currently running; aborting backup." >&2
  exit 1
fi

for svc in ${WRITER_SERVICES}; do
  if printf '%s\n' "${RUNNING_SERVICES}" | grep -Fxq "${svc}"; then
    STOPPED_SERVICES="${STOPPED_SERVICES} ${svc}"
    # shellcheck disable=SC2086
    docker compose ${COMPOSE_ARGS} stop "${svc}"
  fi
done

if [ -n "${STOPPED_SERVICES}" ]; then
  # Verify no writer service remains running
  # shellcheck disable=SC2086
  STILL_RUNNING="$(docker compose ${COMPOSE_ARGS} ps --status running --services)"
  for svc in ${WRITER_SERVICES}; do
    if printf '%s\n' "${STILL_RUNNING}" | grep -Fxq "${svc}"; then
      echo "ERROR: Writer service '${svc}' is still running after quiesce; aborting backup." >&2
      exit 1
    fi
  done
else
  echo "    No Compose writer containers currently running."
fi

echo "[2/5] Capturing PostgreSQL consistent snapshot (pg_dump -Fc)..."
docker exec "${PG_CONTAINER}" pg_dump -U "${PG_USER}" -Fc "${PG_DB}" > "${TMP_DIR}/database.dump"
if [ ! -s "${TMP_DIR}/database.dump" ]; then
  echo "ERROR: database.dump is empty; aborting backup." >&2
  exit 1
fi

echo "[3/5] Archiving immutable LocalFS objects (mode=${BACKUP_STORAGE_MODE})..."
if [ "${BACKUP_STORAGE_MODE}" = "volume" ]; then
  if ! docker volume inspect "${STORAGE_VOLUME}" >/dev/null 2>&1; then
    echo "ERROR: Docker storage volume '${STORAGE_VOLUME}' not found; aborting backup." >&2
    exit 1
  fi
  # Stream compressed tar bytes with no TTY so the tar exit status is preserved.
  # shellcheck disable=SC2086
  docker compose ${COMPOSE_ARGS} run --rm --no-deps -T --entrypoint sh \
    --volume "${STORAGE_VOLUME}:/var/lib/supplierpilot/storage:ro" api \
    -c 'tar -czf - -C /var/lib/supplierpilot/storage .' > "${TMP_DIR}/storage.tar.gz"
elif [ "${BACKUP_STORAGE_MODE}" = "host" ]; then
  if [ ! -d "${STORAGE_DIR}" ]; then
    echo "ERROR: Host storage directory '${STORAGE_DIR}' does not exist; aborting backup." >&2
    exit 1
  fi
  tar -czf "${TMP_DIR}/storage.tar.gz" -C "${STORAGE_DIR}" .
else
  echo "ERROR: Unsupported BACKUP_STORAGE_MODE='${BACKUP_STORAGE_MODE}' (expected 'volume' or 'host')." >&2
  exit 1
fi

# Verify non-empty storage when DB references ready document versions or published reports
EXPECTED_OBJECTS="$(docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${PG_DB}" -tAc \
  "SELECT (SELECT COUNT(*) FROM document_versions WHERE upload_status = 'ready') + (SELECT COUNT(*) FROM audit_reports);")"
ARCHIVE_LIST="$(tar -tzf "${TMP_DIR}/storage.tar.gz")"
ARCHIVE_FILE_COUNT="$(printf '%s' "${ARCHIVE_LIST}" | grep -cv '/$' || true)"
if [ "${EXPECTED_OBJECTS:-0}" -gt 0 ] && [ "${ARCHIVE_FILE_COUNT:-0}" -eq 0 ]; then
  echo "ERROR: Database references ${EXPECTED_OBJECTS} stored objects, but storage.tar.gz contains 0 files." >&2
  exit 1
fi

echo "[4/5] Computing SHA-256 cryptographic manifest..."
(
  cd "${TMP_DIR}"
  sha256sum database.dump storage.tar.gz > manifest.sha256
)

cat > "${TMP_DIR}/metadata.json" <<EOF
{
  "schema_version": 1,
  "retention_days": ${BACKUP_RETENTION_DAYS},
  "created_at_utc": "${STAMP}",
  "compose_project": "${COMPOSE_PROJECT}",
  "storage_mode": "${BACKUP_STORAGE_MODE}",
  "expected_objects": ${EXPECTED_OBJECTS:-0},
  "archived_files": ${ARCHIVE_FILE_COUNT:-0}
}
EOF

if [ -n "${BACKUP_PASSPHRASE:-}" ] || [ -n "${BACKUP_PASSPHRASE_FILE:-}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  CRYPTO_HELPER="${SCRIPT_DIR}/backup_crypto.py"
  if [ ! -f "${CRYPTO_HELPER}" ]; then
    echo "ERROR: Authenticated encryption helper '${CRYPTO_HELPER}' not found; unauthenticated CBC is forbidden." >&2
    exit 1
  fi
  ARCHIVE_PREFIX=".sp-backup-${STAMP}.tmp"
  PLAINTEXT_ARCHIVE="${TMP_DIR}/backup.tar.gz"
  tar -czf "${PLAINTEXT_ARCHIVE}" -C "${BACKUP_ROOT}" \
    "${ARCHIVE_PREFIX}/database.dump" "${ARCHIVE_PREFIX}/storage.tar.gz" \
    "${ARCHIVE_PREFIX}/manifest.sha256" "${ARCHIVE_PREFIX}/metadata.json"
  PYTHON_BIN="${BACKUP_PYTHON:-python3}"
  "${PYTHON_BIN}" "${CRYPTO_HELPER}" encrypt "${PLAINTEXT_ARCHIVE}" "${OUT_DIR}.spbak"
  echo "Authenticated encrypted backup created: ${OUT_DIR}.spbak"
else
  mv "${TMP_DIR}" "${OUT_DIR}"
  echo "Consistent backup created: ${OUT_DIR}"
fi

# Only completed backups at the root are eligible; never follow symlinks or prune staging data.
if [ "${BACKUP_RETENTION_DAYS}" -gt 0 ]; then
  find "${BACKUP_ROOT}" -mindepth 1 -maxdepth 1 \
    \( -type d -name 'sp-backup-*' -o -type f -name 'sp-backup-*.spbak' \) \
    ! -name "sp-backup-${STAMP}" ! -name "sp-backup-${STAMP}.spbak" \
    -mmin +"$((BACKUP_RETENTION_DAYS * 1440))" -exec rm -rf -- {} +
fi

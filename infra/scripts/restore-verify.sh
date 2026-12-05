#!/bin/sh
# SupplierPilot AI — Isolated Backup Restore & Per-Object Integrity Verification Drill (ADR-012)
# Supports both plain backup directories and AEAD-encrypted .spbak files.
set -eu

BACKUP_TARGET="${1:?Usage: restore-verify.sh <backup_dir_or_spbak_file>}"
PG_CONTAINER="${PG_CONTAINER:-supplierpilot-ai-postgres-1}"
PG_USER="${PG_SUPERUSER:-postgres}"
PYTHON_BIN="${BACKUP_PYTHON:-python3}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VERIFY_DB="sp_restore_verify_$(date -u +%s)_$$"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/sp-restore-verify-XXXXXX")"
T0="$(date +%s)"

cleanup() {
  docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d postgres \
    -c "DROP DATABASE IF EXISTS ${VERIFY_DB} WITH (FORCE);" >/dev/null 2>&1 || true
  rm -rf "${WORK_DIR}" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

BACKUP_DIR=""
if [ -f "${BACKUP_TARGET}" ]; then
  echo "[1/5] Decrypting AEAD backup archive (.spbak)..."
  DECRYPTED_TAR="${WORK_DIR}/decrypted.tar.gz"
  "${PYTHON_BIN}" "${SCRIPT_DIR}/backup_crypto.py" decrypt "${BACKUP_TARGET}" "${DECRYPTED_TAR}"
  mkdir -p "${WORK_DIR}/unpacked"
  tar -xzf "${DECRYPTED_TAR}" -C "${WORK_DIR}/unpacked"
  BACKUP_DIR="$(find "${WORK_DIR}/unpacked" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
  if [ -z "${BACKUP_DIR}" ] || [ ! -f "${BACKUP_DIR}/manifest.sha256" ]; then
    echo "ERROR: Decrypted archive does not contain a valid backup directory." >&2
    exit 1
  fi
elif [ -d "${BACKUP_TARGET}" ]; then
  BACKUP_DIR="${BACKUP_TARGET}"
else
  echo "ERROR: Backup target not found: ${BACKUP_TARGET}" >&2
  exit 1
fi

echo "[2/5] Verifying SHA-256 cryptographic manifest..."
(
  cd "${BACKUP_DIR}"
  sha256sum -c manifest.sha256
)

echo "[3/5] Creating isolated verification database ${VERIFY_DB} and restoring dump..."
docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d postgres -v ON_ERROR_STOP=1 \
  -c "CREATE DATABASE ${VERIFY_DB};" >/dev/null
docker exec -i "${PG_CONTAINER}" pg_restore -U "${PG_USER}" -d "${VERIFY_DB}" \
  --no-owner --exit-on-error --single-transaction < "${BACKUP_DIR}/database.dump"

echo "[4/5] Verifying schema revision and FORCE RLS coverage..."
REV="$(docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${VERIFY_DB}" -tAc "SELECT version_num FROM alembic_version LIMIT 1;" | tr -d '[:space:]')"
RLS_COUNT="$(docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${VERIFY_DB}" -tAc "SELECT COUNT(*) FROM pg_class WHERE relforcerowsecurity = true;" | tr -d '[:space:]')"
if [ -z "${REV}" ] || [ "${RLS_COUNT:-0}" -lt 30 ]; then
  echo "ERROR: Restored DB failed schema/RLS check (revision='${REV}', force_rls_tables=${RLS_COUNT})." >&2
  exit 1
fi

echo "[5/5] Unpacking storage archive and verifying every DB-referenced object's size & SHA-256..."
STORAGE_EXTRACT="${WORK_DIR}/storage"
mkdir -p "${STORAGE_EXTRACT}"
tar -xzf "${BACKUP_DIR}/storage.tar.gz" -C "${STORAGE_EXTRACT}"

OBJ_MANIFEST="${WORK_DIR}/db_objects.tsv"
docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${VERIFY_DB}" -tAF '	' -c "
  SELECT 'document_version', id::text, storage_key, byte_size::text, encode(content_sha256, 'hex')
  FROM document_versions
  WHERE upload_status = 'ready'
  UNION ALL
  SELECT 'audit_report', id::text, storage_key, byte_size::text, encode(content_sha256, 'hex')
  FROM audit_reports;
" > "${OBJ_MANIFEST}"

VERIFIED_COUNT="$("${PYTHON_BIN}" - "${STORAGE_EXTRACT}" "${OBJ_MANIFEST}" <<'PY'
import hashlib, pathlib, sys

root = pathlib.Path(sys.argv[1]).resolve()
manifest = pathlib.Path(sys.argv[2])
checked = 0
for raw in manifest.read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if not line:
        continue
    kind, obj_id, storage_key, expected_size_s, expected_sha = line.split("\t")
    rel = storage_key.lstrip("/")
    target = (root / rel).resolve()
    if not str(target).startswith(str(root)):
        raise SystemExit(f"ERROR: Path traversal detected in storage_key: {storage_key}")
    if target.is_symlink() or not target.is_file():
        raise SystemExit(f"ERROR: Missing stored object ({kind} {obj_id}): {storage_key}")
    h = hashlib.sha256()
    actual_size = 0
    with target.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            actual_size += len(chunk)
            h.update(chunk)
    actual_sha = h.hexdigest()
    expected_size = int(expected_size_s)
    if expected_size > 0 and actual_size != expected_size:
        raise SystemExit(
            f"ERROR: Size mismatch for {kind} {obj_id} ({storage_key}): expected {expected_size}, got {actual_size}"
        )
    if actual_sha.lower() != expected_sha.lower():
        raise SystemExit(
            f"ERROR: SHA-256 mismatch for {kind} {obj_id} ({storage_key}): expected {expected_sha}, got {actual_sha}"
        )
    checked += 1
print(checked)
PY
)"

T1="$(date +%s)"
RTO="$((T1 - T0))"
echo "RESTORE_VERIFY_OK revision=${REV} force_rls_tables=${RLS_COUNT} verified_objects=${VERIFIED_COUNT} rto_seconds=${RTO}"

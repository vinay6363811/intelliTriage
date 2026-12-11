#!/bin/sh
# Verified PostgreSQL custom-format restore utility for IntelliTriage
# Always inspect/restore into a temporary verification database before replacing primary!
# Usage:
#   TARGET_DB=intellitriage_restore_test ./infra/scripts/restore_postgres.sh ./backups/intellitriage_20261211T000000Z.dump
set -eu

if [ "$#" -lt 1 ]; then
  echo "Usage: $0 <path-to-custom-dump-file>" >&2
  exit 1
fi

DUMP_FILE="$1"
if [ ! -f "${DUMP_FILE}" ]; then
  echo "[restore] Backup file not found: ${DUMP_FILE}" >&2
  exit 1
fi

if [ -n "${PGDATABASE_URL:-}" ]; then
  echo "[restore] Verifying archive integrity before restore..."
  pg_restore --list "${DUMP_FILE}" >/dev/null
  echo "[restore] Restoring to target PGDATABASE_URL..."
  pg_restore --clean --if-exists --no-owner --no-privileges -d "${PGDATABASE_URL}" "${DUMP_FILE}"
else
  CONTAINER="${POSTGRES_CONTAINER:-intellitriage-postgres}"
  PG_USER="${POSTGRES_USER:-intellitriage}"
  TARGET_DB="${TARGET_DB:-intellitriage_restore_test}"
  echo "[restore] Verifying archive integrity via pg_restore --list..."
  docker exec -i "${CONTAINER}" pg_restore --list < "${DUMP_FILE}" >/dev/null
  echo "[restore] Ensuring target database ${TARGET_DB} exists..."
  docker exec "${CONTAINER}" psql -U "${PG_USER}" -d postgres -tc \
    "SELECT 1 FROM pg_database WHERE datname = '${TARGET_DB}'" | grep -q 1 \
    || docker exec "${CONTAINER}" createdb -U "${PG_USER}" "${TARGET_DB}"
  echo "[restore] Restoring ${DUMP_FILE} into ${TARGET_DB}..."
  docker exec -i "${CONTAINER}" pg_restore -U "${PG_USER}" -d "${TARGET_DB}" --clean --if-exists --no-owner --no-privileges < "${DUMP_FILE}"
fi

echo "[restore] Restore complete."

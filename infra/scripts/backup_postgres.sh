#!/bin/sh
# Verified PostgreSQL custom-format backup utility for IntelliTriage
# Usage (Docker):
#   POSTGRES_CONTAINER=intellitriage-postgres BACKUP_DIR=./backups ./infra/scripts/backup_postgres.sh
# Usage (Remote/Managed Postgres via DATABASE_URL without printing secrets):
#   PGDATABASE_URL="postgresql://..." BACKUP_DIR=/var/backups/intellitriage ./infra/scripts/backup_postgres.sh
set -eu

BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/intellitriage_${STAMP}.dump"

mkdir -p "${BACKUP_DIR}"

if [ -n "${PGDATABASE_URL:-}" ]; then
  echo "[backup] Running pg_dump against managed PostgreSQL instance..."
  pg_dump --format=custom --no-owner --no-privileges --file="${OUT_FILE}" "${PGDATABASE_URL}"
  pg_restore --list "${OUT_FILE}" >/dev/null
else
  CONTAINER="${POSTGRES_CONTAINER:-intellitriage-postgres}"
  PG_USER="${POSTGRES_USER:-intellitriage}"
  PG_DB="${POSTGRES_DB:-intellitriage}"
  TMP_PATH="/tmp/intellitriage_${STAMP}.dump"
  echo "[backup] Dumping ${PG_DB} from container ${CONTAINER}..."
  docker exec "${CONTAINER}" pg_dump -U "${PG_USER}" -d "${PG_DB}" -Fc -f "${TMP_PATH}"
  docker cp "${CONTAINER}:${TMP_PATH}" "${OUT_FILE}"
  docker exec "${CONTAINER}" rm -f "${TMP_PATH}"
  docker exec -i "${CONTAINER}" pg_restore --list < "${OUT_FILE}" >/dev/null
fi

echo "[backup] Verified backup archive created: ${OUT_FILE}"

if command -v find >/dev/null 2>&1; then
  find "${BACKUP_DIR}" -maxdepth 1 -name "intellitriage_*.dump" -type f -mtime +"${RETENTION_DAYS}" -delete || true
fi

#!/usr/bin/env bash
# Taegliches DB-Backup mit Rotation. Wird per systemd-Timer gestartet (siehe README_STRATO.md).
#   BACKUP_DIR           Ziel (Standard /data/sites/backups)
#   KEEP_DAYS            Aufbewahrung in Tagen (Standard 14)
#   BACKUP_RSYNC_TARGET  optional, externes Ziel (z. B. backup@dev01:/data/backups/afd-monitor/) -- ein Backup auf demselben Server ist keins
set -euo pipefail

APP_DIR="${APP_DIR:-/data/sites/afd-monitor}"
BACKUP_DIR="${BACKUP_DIR:-$(dirname "${APP_DIR}")/backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
DB_SERVICE="${DB_SERVICE:-db}"
FILE="${BACKUP_DIR}/afd-$(date +%Y%m%d-%H%M).dump"

mkdir -p "${BACKUP_DIR}"
cd "${APP_DIR}"
docker compose exec -T "${DB_SERVICE}" sh -c \
  "pg_dump -U \"${PG_USER:-\$POSTGRES_USER}\" -d \"${PG_DB:-\$POSTGRES_DB}\" -Fc" > "${FILE}.tmp"
[ -s "${FILE}.tmp" ] || { rm -f "${FILE}.tmp"; echo "Backup leer, abgebrochen." >&2; exit 1; }
mv "${FILE}.tmp" "${FILE}"
chmod 600 "${FILE}"
find "${BACKUP_DIR}" -name 'afd-*.dump' -mtime "+${KEEP_DAYS}" -delete
echo "Backup: ${FILE} ($(du -h "${FILE}" | cut -f1))"

if [ -n "${BACKUP_RSYNC_TARGET:-}" ]; then
  rsync -a --partial "${FILE}" "${BACKUP_RSYNC_TARGET}"
  echo "Kopiert nach ${BACKUP_RSYNC_TARGET}"
fi

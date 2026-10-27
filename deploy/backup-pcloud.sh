#!/usr/bin/env bash
# Verschluesseltes Offsite-Backup nach pCloud: tar | zstd | age  ->  rclone.
# Laeuft taeglich per systemd-Timer (deploy/afd-backup-pcloud.timer), als root.
#
# Der Server kennt nur die OEFFENTLICHEN age-Schluessel (Empfaenger). Wer den Server uebernimmt,
# kann neue Backups schreiben, aber kein einziges altes lesen. Entschluesselt wird nur auf dem MacBook.
#
# Was gesichert wird:
#   1. frischer PostgreSQL-Dump (ueber backup-db.sh)
#   2. Tor-Schluessel (Docker-Volume afd-monitor_tor-keys) -- ohne sie ist die .onion-Adresse weg
#   3. Projektordner (.env, docker-compose.yml, deploy/, Nitter-Sessions ...) ohne .git und Caches
#   4. Blog-Checkout (falls vorhanden), Server-Konfiguration (nftables, ufw, cloudflared, systemd-Units)
# Nicht gesichert: Ollama-Modelle, Docker-Images, Redis (alles neu herstellbar).
#
# Einstellungen in /etc/afd-backup.env, siehe README_EINSPIELEN.md Abschnitt 35.
set -euo pipefail
umask 077

[ -f /etc/afd-backup.env ] && . /etc/afd-backup.env
APP_DIR="${APP_DIR:-/data/sites/afd-monitor}"
BACKUP_DIR="${BACKUP_DIR:-$(dirname "${APP_DIR}")/backups}"
BLOG_DIR="${BLOG_DIR:-/data/sites/blog}"
TOR_VOLUME="${TOR_VOLUME:-afd-monitor_tor-keys}"
AGE_RECIPIENTS="${AGE_RECIPIENTS:-/etc/afd-backup.recipients}"   # eine age-Public-Key-Zeile je Empfaenger
REMOTE="${REMOTE:-pcloud:server-backup/afd}"
KEEP_DAILY_DAYS="${KEEP_DAILY_DAYS:-14}"
KEEP_MONTHLY_DAYS="${KEEP_MONTHLY_DAYS:-400}"
ZSTD_LEVEL="${ZSTD_LEVEL:-6}"
HEALTHCHECK_URL="${HEALTHCHECK_URL:-}"      # optional, z. B. https://hc-ping.com/<uuid>

for cmd in age rclone zstd tar docker; do
  command -v "$cmd" >/dev/null || { echo "$cmd fehlt (apt install age rclone zstd)" >&2; exit 1; }
done
[ -s "$AGE_RECIPIENTS" ] || { echo "Empfaengerdatei fehlt oder leer: $AGE_RECIPIENTS" >&2; exit 1; }
grep -q '^AGE-SECRET-KEY' "$AGE_RECIPIENTS" && { echo "In $AGE_RECIPIENTS steht ein PRIVATER Schluessel -- nur oeffentliche (age1...) eintragen!" >&2; exit 1; }

# 1. Datenbank-Dump (lokale Rotation macht backup-db.sh selbst)
APP_DIR="$APP_DIR" BACKUP_DIR="$BACKUP_DIR" "$(dirname "$0")/backup-db.sh"
LATEST_DUMP="$(ls -1t "$BACKUP_DIR"/afd-*.dump | head -n 1)"

# 2.-4. Pfade sammeln, nur was existiert. Nur der NEUESTE Dump kommt ins Archiv, nicht alle 14.
PATHS=("$LATEST_DUMP" "$APP_DIR")
TOR_PATH="$(docker volume inspect -f '{{ .Mountpoint }}' "$TOR_VOLUME" 2>/dev/null || true)"
if [ -n "$TOR_PATH" ] && [ -d "$TOR_PATH" ]; then PATHS+=("$TOR_PATH"); else echo "WARNUNG: Tor-Volume $TOR_VOLUME nicht gefunden" >&2; fi
for p in "$BLOG_DIR" /etc/nftables.conf /etc/ufw /etc/cloudflared /etc/afd-backup.env "$AGE_RECIPIENTS" /etc/systemd/system/afd-*; do
  [ -e "$p" ] && PATHS+=("$p")
done

STAMP="$(date +%Y%m%d-%H%M)"
NAME="afd-$(hostname -s)-${STAMP}.tar.zst.age"
TMP="${BACKUP_DIR}/.${NAME}.part"
trap 'rm -f "$TMP"' EXIT

# Archiv bauen und direkt verschluesseln -- unverschluesselt landet nichts auf der Platte
# Pfade relativ zu / ablegen: beim Entpacken mit -C landet alles unter dem Zielordner
REL=(); for p in "${PATHS[@]}"; do REL+=("${p#/}"); done
tar --create --one-file-system -C / \
    --exclude='.git' --exclude='__pycache__' --exclude='*.pyc' --exclude='node_modules' \
    --exclude="${BLOG_DIR#/}/.site-build" --exclude="${BLOG_DIR#/}/.site-old" \
    "${REL[@]}" \
  | zstd -q -T0 "-${ZSTD_LEVEL}" \
  | age --encrypt -R "$AGE_RECIPIENTS" -o "$TMP"
[ -s "$TMP" ] || { echo "Archiv leer, abgebrochen." >&2; exit 1; }
SIZE="$(stat -c %s "$TMP")"

# Hochladen; rclone prueft danach Groesse und (wo pCloud es anbietet) die Pruefsumme
rclone copyto --retries 5 --low-level-retries 10 "$TMP" "${REMOTE}/daily/${NAME}"
REMOTE_SIZE="$(rclone lsjson "${REMOTE}/daily/${NAME}" | sed -n 's/.*"Size":\([0-9]*\).*/\1/p')"
[ "$REMOTE_SIZE" = "$SIZE" ] || { echo "Groesse auf pCloud ($REMOTE_SIZE) != lokal ($SIZE)" >&2; exit 1; }

# Am Monatsersten zusaetzlich eine Monatskopie (serverseitig kopiert, kein zweiter Upload)
if [ "$(date +%d)" = "01" ]; then
  rclone copyto "${REMOTE}/daily/${NAME}" "${REMOTE}/monthly/${NAME}"
fi

# Aufbewahrung: alte Tages- und Monatsstaende loeschen -- aber nie den gerade hochgeladenen
rclone delete --min-age "${KEEP_DAILY_DAYS}d" --include 'afd-*.tar.zst.age' "${REMOTE}/daily"
rclone delete --min-age "${KEEP_MONTHLY_DAYS}d" --include 'afd-*.tar.zst.age' "${REMOTE}/monthly" 2>/dev/null || true

if [ -n "$HEALTHCHECK_URL" ]; then curl -fsS -m 10 --retry 3 "$HEALTHCHECK_URL" >/dev/null || true; fi
echo "pCloud-Backup fertig: ${REMOTE}/daily/${NAME} ($(numfmt --to=iec "$SIZE"))"

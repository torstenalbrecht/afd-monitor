#!/usr/bin/env bash
# Holt den Stand von GitLab in den Blog-Checkout und baut die Seite neu, wenn sich etwas geaendert hat.
# Laeuft auf dem Server per systemd-Timer (siehe README_EINSPIELEN.md, Abschnitt 34). Braucht keinen Zugriff von aussen:
# der Server holt, GitLab muss ihn nicht erreichen.
#   BLOG_DIR      Checkout (Standard /data/sites/blog)
#   APP_DIR       Projektordner des Monitors mit der docker-compose.yml (Standard /data/sites/afd-monitor)
#   BLOG_BRANCH   Standard main
#   FORCE=1       auch ohne Aenderung neu bauen
set -euo pipefail

BLOG_DIR="${BLOG_DIR:-/data/sites/blog}"
APP_DIR="${APP_DIR:-/data/sites/afd-monitor}"
BRANCH="${BLOG_BRANCH:-main}"

cd "${BLOG_DIR}"
git fetch --quiet origin "${BRANCH}"
LOCAL="$(git rev-parse HEAD)"
REMOTE="$(git rev-parse "origin/${BRANCH}")"
if [ "${LOCAL}" = "${REMOTE}" ] && [ -z "${FORCE:-}" ]; then
  exit 0
fi

# Nur versionierte Dateien werden angeglichen. Nicht versionierte Dateien (z. B. posts/_drafts/) bleiben unangetastet;
# eine Datei, die der Agent schon geschrieben und nach GitLab gespiegelt hat, wird durch die identische aus dem Repo ersetzt.
git reset --hard --quiet "origin/${BRANCH}"
echo "Blog: ${LOCAL:0:8} -> ${REMOTE:0:8}"

cd "${APP_DIR}"
docker compose exec -T app python -m app.blog.rebuild

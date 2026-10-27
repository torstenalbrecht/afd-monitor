#!/usr/bin/env bash
# Erzeugt je Job eine systemd-Service- und Timer-Datei aus deploy/jobs.conf.
#   sudo ./deploy/install-timers.sh [--dry-run] [--out DIR] [--disable-old]
# --dry-run     nur anzeigen, was erzeugt wuerde (schreibt nichts, startet nichts)
# --project-dir D  Projektordner erzwingen (sonst: Ordner mit docker-compose.yml oberhalb des Skripts)
# --conf FILE   andere jobs.conf
# --out DIR     Units nach DIR statt /etc/systemd/system schreiben (zum Pruefen)
# --disable-old alte Sammel-Units (afd-monitor-extended.*, afd-monitor-health.*) stoppen und deaktivieren
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR=""
CONF=""
OUT=/etc/systemd/system
DRY=0; DISABLE_OLD=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --disable-old) DISABLE_OLD=1 ;;
    --out) OUT="$2"; shift ;;
    --project-dir) PROJECT_DIR="$2"; shift ;;
    --conf) CONF="$2"; shift ;;
    *) echo "Unbekannte Option: $1" >&2; exit 2 ;;
  esac; shift
done
# Projektordner = naechster Ordner oberhalb dieses Skripts mit docker-compose.yml (egal, in welchem Unterordner es liegt)
if [ -z "$PROJECT_DIR" ]; then
  d="$HERE"
  while [ "$d" != / ]; do
    for f in docker-compose.yml docker-compose.yaml compose.yml compose.yaml; do [ -f "$d/$f" ] && PROJECT_DIR="$d" && break 2; done
    d="$(dirname "$d")"
  done
fi
[ -n "$PROJECT_DIR" ] || { echo "Projektordner (mit docker-compose.yml) nicht gefunden -> --project-dir /pfad angeben" >&2; exit 2; }
[ -n "$CONF" ] || CONF="$HERE/jobs.conf"
[ -f "$CONF" ] || { echo "jobs.conf nicht gefunden: $CONF (neben dem Skript ablegen oder --conf angeben)" >&2; exit 2; }
echo "Projektordner: $PROJECT_DIR"
DOCKER="$(command -v docker || echo /usr/bin/docker)"
FLOCK="$(command -v flock || echo /usr/bin/flock)"
[ "$DRY" = 1 ] || mkdir -p "$OUT"

trim() { local v="$*"; v="${v#"${v%%[![:space:]]*}"}"; echo "${v%"${v##*[![:space:]]}"}"; }
written=(); skipped=()

while IFS='|' read -r name cal cmd tmo; do
  name="$(trim "$name")"; [[ -z "$name" || "$name" == \#* ]] && continue
  cal="$(trim "$cal")"; cmd="$(trim "$cmd")"; tmo="$(trim "$tmo")"
  if [ "$cmd" = auto ]; then
    if [ ! -f "$PROJECT_DIR/scripts/run_${name}.py" ]; then skipped+=("$name (scripts/run_${name}.py fehlt)"); continue; fi
    cmd="python3 scripts/run_${name}.py"
  fi
  unit="afd-job-${name}"
  svc="[Unit]
Description=AfD-Monitor Job: ${name}
After=docker.service
Requires=docker.service
OnFailure=afd-monitor-failure@%n.service

[Service]
Type=oneshot
WorkingDirectory=${PROJECT_DIR}
# Fester Containername: Bricht systemd den Job ab (Timeout), beendet es nur den compose-Client --
# der Container liefe weiter und stapelte sich mit den naechsten Laeufen. Deshalb vorher und
# nachher den Container dieses Jobs hart entfernen.
ExecStartPre=-${DOCKER} rm -f ${unit}
# flock: laeuft der Job noch (z. B. nach Neustart), startet kein zweiter
ExecStart=${FLOCK} -n /run/lock/${unit}.lock ${DOCKER} compose run --rm -T --name ${unit} -e PYTHONPATH=/app app ${cmd}
ExecStopPost=-${DOCKER} rm -f ${unit}
TimeoutStartSec=${tmo:-30}min
Nice=5
"
  tmr="[Unit]
Description=AfD-Monitor Timer: ${name}

[Timer]
OnCalendar=${cal}
Persistent=true
RandomizedDelaySec=45
AccuracySec=30s
Unit=${unit}.service

[Install]
WantedBy=timers.target
"
  if [ "$DRY" = 1 ]; then
    printf '%-14s %-22s %s\n' "$name" "$cal" "$cmd"
  else
    printf '%s' "$svc" > "$OUT/${unit}.service"; printf '%s' "$tmr" > "$OUT/${unit}.timer"
  fi
  written+=("$name")
done < "$CONF"

if [ "$DRY" != 1 ]; then
  sed -e "s|__PROJECT_DIR__|${PROJECT_DIR}|g" -e "s|__DOCKER__|${DOCKER}|g" "$HERE/afd-monitor-failure@.service" > "$OUT/afd-monitor-failure@.service"
fi

# scripts/run_*.py, die in jobs.conf nicht vorkommen
for f in "$PROJECT_DIR"/scripts/run_*.py; do
  [ -e "$f" ] || continue; b="$(basename "$f" .py)"; b="${b#run_}"
  grep -Eq "^[[:space:]]*${b}[[:space:]]*\|" "$CONF" || echo "HINWEIS: scripts/run_${b}.py hat keinen Eintrag in jobs.conf (kein Timer)"
done
for s in "${skipped[@]:-}"; do [ -n "$s" ] && echo "uebersprungen: $s"; done

if [ "$DRY" = 1 ]; then echo "(dry-run: nichts geschrieben)"; exit 0; fi
[ "$OUT" = /etc/systemd/system ] || { echo "Units liegen in $OUT (nicht aktiviert)."; exit 0; }

if [ "$DISABLE_OLD" = 1 ]; then
  for u in afd-monitor-extended.timer afd-monitor-extended.service afd-monitor-health.timer afd-monitor-health.service; do
    systemctl disable --now "$u" 2>/dev/null || true
  done
fi
systemctl daemon-reload
for n in "${written[@]}"; do systemctl enable --now "afd-job-${n}.timer"; done
echo; systemctl list-timers 'afd-job-*' --no-pager

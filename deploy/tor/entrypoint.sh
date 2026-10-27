#!/bin/sh
# Tor akzeptiert in HiddenServicePort nur IP:Port. Hier wird der Compose-Dienstname beim Start aufgeloest.
set -eu
HOST="${TOR_TARGET_HOST:-app}"
PORT="${TOR_TARGET_PORT:-8000}"
IP=""
for i in $(seq 1 30); do
  IP="$(getent hosts "$HOST" | awk '{print $1; exit}')" || true
  [ -n "$IP" ] && break
  sleep 2
done
[ -n "$IP" ] || { echo "Konnte $HOST nicht aufloesen (laeuft der Dienst?)" >&2; exit 1; }
sed "s|__TARGET__|${IP}:${PORT}|" /etc/tor/torrc.template > /tmp/torrc
echo "Hidden Service -> ${IP}:${PORT}"
exec tor -f /tmp/torrc

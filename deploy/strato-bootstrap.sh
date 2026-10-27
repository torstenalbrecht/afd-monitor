#!/usr/bin/env bash
# Grundeinrichtung eines frischen Debian/Ubuntu-Servers fuer afd-monitor.
# Als root ausfuehren:
#   SSH_PUBKEY="$(cat ~/.ssh/id_ed25519.pub)" DEPLOY_USER=toddi bash strato-bootstrap.sh
#
# Variablen (alle optional ausser SSH_PUBKEY):
#   SSH_PUBKEY    oeffentlicher SSH-Schluessel des Deploy-Benutzers (ohne ihn wird sshd NICHT gehaertet)
#   DEPLOY_USER   Benutzer, der den Stack betreibt (Standard: deploy)
#   SSH_PORT      SSH-Port (Standard: 22)
#   TZ_NAME       Zeitzone (Standard: Europe/Berlin -- muss zu dev02 passen, siehe jobs.conf)
#   APP_DIR       Projektordner (Standard: /data/sites/afd-monitor)
#
# Idempotent: kann erneut laufen. Aendert die SSH-Konfiguration erst nach `sshd -t`.
set -euo pipefail

DEPLOY_USER="${DEPLOY_USER:-deploy}"
SSH_PORT="${SSH_PORT:-22}"
TZ_NAME="${TZ_NAME:-Europe/Berlin}"
APP_DIR="${APP_DIR:-/data/sites/afd-monitor}"
SSH_PUBKEY="${SSH_PUBKEY:-}"

[ "$(id -u)" -eq 0 ] || { echo "Bitte als root ausfuehren." >&2; exit 1; }
. /etc/os-release
case "${ID}" in debian|ubuntu) ;; *) echo "Nur Debian/Ubuntu getestet (gefunden: ${ID})." >&2; exit 1;; esac
export DEBIAN_FRONTEND=noninteractive

step() { printf '\n==> %s\n' "$*"; }

step "System aktualisieren und Pakete installieren"
apt-get update -y
apt-get upgrade -y
apt-get install -y ca-certificates curl gnupg ufw fail2ban unattended-upgrades chrony \
  git unzip rsync screen htop jq sudo apt-transport-https

step "Zeitzone ${TZ_NAME}"
timedatectl set-timezone "${TZ_NAME}"

step "Benutzer ${DEPLOY_USER}"
if ! id "${DEPLOY_USER}" >/dev/null 2>&1; then
  adduser --disabled-password --gecos "" "${DEPLOY_USER}"
fi
usermod -aG sudo "${DEPLOY_USER}"
if [ -n "${SSH_PUBKEY}" ]; then
  install -d -m 700 -o "${DEPLOY_USER}" -g "${DEPLOY_USER}" "/home/${DEPLOY_USER}/.ssh"
  AK="/home/${DEPLOY_USER}/.ssh/authorized_keys"
  touch "${AK}"
  grep -qxF "${SSH_PUBKEY}" "${AK}" || echo "${SSH_PUBKEY}" >> "${AK}"
  chown "${DEPLOY_USER}:${DEPLOY_USER}" "${AK}"; chmod 600 "${AK}"
fi

step "Docker (offizielles Repository)"
if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL "https://download.docker.com/linux/${ID}/gpg" -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${ID} ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -y
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
usermod -aG docker "${DEPLOY_USER}"
install -d /etc/docker
if [ ! -f /etc/docker/daemon.json ]; then
  cat > /etc/docker/daemon.json <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "3" }
}
EOF
  systemctl restart docker
fi
systemctl enable --now docker

step "Projektordner ${APP_DIR}"
install -d -o "${DEPLOY_USER}" -g "${DEPLOY_USER}" "${APP_DIR}"
install -d -o "${DEPLOY_USER}" -g "${DEPLOY_USER}" "$(dirname "${APP_DIR}")/backups"

step "journald: Logs dauerhaft, aber begrenzt"
install -d /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/afd.conf <<'EOF'
[Journal]
Storage=persistent
SystemMaxUse=1G
EOF
systemctl restart systemd-journald

step "Automatische Sicherheitsupdates"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF

step "Firewall (ufw): nur SSH eingehend"
# Cloudflare Tunnel baut die Verbindung selbst nach aussen auf: 80/443 muessen NICHT offen sein.
ufw default deny incoming
ufw default allow outgoing
ufw allow "${SSH_PORT}/tcp" comment 'ssh'
ufw --force enable
# ufw legt die Regeln neu an; Docker muss seine Ketten (DOCKER-FORWARD u. a.) danach neu aufbauen
systemctl restart docker

step "fail2ban (sshd)"
cat > /etc/fail2ban/jail.d/sshd.local <<EOF
[sshd]
enabled = true
port = ${SSH_PORT}
maxretry = 5
findtime = 10m
bantime = 1h
EOF
systemctl enable --now fail2ban
systemctl restart fail2ban

step "SSH haerten"
if [ -n "${SSH_PUBKEY}" ]; then
  cat > /etc/ssh/sshd_config.d/99-afd-hardening.conf <<EOF
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
MaxAuthTries 3
EOF
  if sshd -t; then
    systemctl reload ssh 2>/dev/null || systemctl reload sshd
    echo "sshd neu geladen: root-Login und Passwort-Login sind AUS."
    echo ">>> JETZT in einem ZWEITEN Terminal pruefen: ssh ${DEPLOY_USER}@<server>  -- erst danach diese Sitzung schliessen!"
  else
    rm -f /etc/ssh/sshd_config.d/99-afd-hardening.conf
    echo "sshd -t schlug fehl, Haertung zurueckgenommen." >&2
  fi
else
  echo "SSH_PUBKEY nicht gesetzt: sshd bleibt unveraendert (Passwort-Login bleibt moeglich!)."
fi

step "cloudflared (Cloudflare Tunnel)"
if ! command -v cloudflared >/dev/null 2>&1; then
  curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
  echo "deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main" \
    > /etc/apt/sources.list.d/cloudflared.list
  apt-get update -y
  apt-get install -y cloudflared
fi
echo "cloudflared installiert, Dienst noch NICHT eingerichtet (erst beim Umschalten, siehe README_STRATO.md)."

step "Pruefung"
echo "Docker:      $(docker --version)"
echo "Compose:     $(docker compose version)"
echo "Zeitzone:    $(timedatectl show -p Timezone --value)"
echo "RAM / Swap:  $(free -h | awk '/Mem:/ {print $2}') / $(free -h | awk '/Swap:/ {print $2}')"
echo "Platz /:     $(df -h / | awk 'NR==2 {print $4}') frei"
ufw status verbose | sed -n 1,12p
echo
echo "Fertig. Naechster Schritt: README_STRATO.md, Abschnitt 'Daten von dev02 uebernehmen'."

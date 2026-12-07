#!/bin/sh
# First setup of the production server (SECURITY_BASELINE §12; ARCHITECTURE §11). Ubuntu 24.04
# LTS on Zone VPS III. The owner runs it as root, once, by the runbook (D-72):
#
#   sh /opt/kts/platform/deploy/prod/server/setup.sh <deploy user> <SSH public key file> [admin address]
#
# From the release unpacked by root (runbook, section 2): /opt/kts/releases/<tag>, with the link
# /opt/kts/platform to it. The files it checks first, before any change.
#
# KEEP THE CURRENT SSH SESSION OPEN until a new login as the deploy user (key, sudo) works:
# the script turns off root and password logins. It is idempotent: a second run changes nothing.
#
# What it does:
#   - security updates: unattended-upgrades;
#   - the deploy user with sudo and the given key;
#   - sshd: key only, no root, no passwords (validated with sshd -t before the reload);
#   - ufw: incoming 80 and 443, 22 (from the admin address if given), nothing else;
#   - fail2ban for SSH;
#   - Docker from Docker's own repository, daemon defaults (log limits, no-new-privileges);
#   - /etc/kts (root, 0700) with an empty platform.env (0600) and monitor.env (0600);
#   - systemd units: the nightly backup and the disk check (deploy/prod/server/systemd).
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "setup: run as root (sudo)" >&2
  exit 1
fi
if [ $# -lt 2 ]; then
  echo "usage: sudo sh setup.sh <deploy user> <ssh public key file> [admin address]" >&2
  exit 1
fi
user=$1
key_file=$2
admin_address=${3:-}
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../../.." && pwd)

. /etc/os-release
if [ "$ID" != ubuntu ] || [ "$VERSION_ID" != "24.04" ]; then
  echo "setup: expected Ubuntu 24.04, found $ID $VERSION_ID" >&2
  exit 1
fi
if ! grep -Eq '^(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) ' "$key_file"; then
  echo "setup: $key_file does not look like an SSH public key" >&2
  exit 1
fi
if ! printf '%s' "$user" | grep -Eq '^[a-z][a-z0-9_-]{1,30}$'; then
  echo "setup: unusual user name: $user" >&2
  exit 1
fi
# Everything this script, the timers and the runbook's next steps need is checked before anything
# changes, above all before SSH is closed to root (review of Gate 5): the release folder as the
# runbook unpacks it. The timers run the scripts through /bin/sh, so no execute bit is needed;
# each script must parse.
scripts="deploy/prod/kts-compose.sh deploy/prod/server/report.sh deploy/prod/server/disk-check.sh
deploy/prod/server/verify.sh deploy/prod/server/scan.sh deploy/prod/server/release.sh
deploy/prod/backup/backup.sh deploy/prod/initdb/01-roles.sh"
for needed in $scripts compose.prod.yml Dockerfile deploy/prod/platform.env.example \
  deploy/prod/backup/Dockerfile deploy/prod/caddy/Dockerfile deploy/prod/caddy/Caddyfile \
  deploy/prod/postgres/Dockerfile deploy/prod/server/monitor.env.example \
  deploy/prod/server/systemd/kts-backup.service deploy/prod/server/systemd/kts-backup.timer \
  deploy/prod/server/systemd/kts-disk.service deploy/prod/server/systemd/kts-disk.timer \
  deploy/prod/server/systemd/kts-backup-failed.service; do
  if [ ! -f "$repo/$needed" ]; then
    echo "setup: $repo/$needed is missing: unpack the whole release (runbook, section 2)" >&2
    exit 1
  fi
done
for script in $scripts; do
  if ! sh -n "$repo/$script"; then
    echo "setup: $repo/$script does not parse: unpack the release again (runbook, section 2)" >&2
    exit 1
  fi
done
# Root runs these files from its timers: they and every folder above them belong to root and
# nobody else may write there (review of Gate 5).
real=$(cd "$repo" && pwd -P)
writable=$(find "$real" \( ! -user root -o \( ! -type l -perm /022 \) \) -print | head -5)
if [ -n "$writable" ]; then
  echo "setup: $real must belong to root and be writable by root only; first offenders:" >&2
  echo "$writable" >&2
  exit 1
fi
for start in "$repo" "$real"; do
  dir=$start
  while [ "$dir" != / ]; do
    if [ "$(stat -c %U "$dir")" != root ] || [ -n "$(find "$dir" -maxdepth 0 ! -type l -perm /022)" ]; then
      echo "setup: $dir must belong to root and be writable by root only" >&2
      exit 1
    fi
    dir=$(dirname "$dir")
  done
done

export DEBIAN_FRONTEND=noninteractive
echo "== packages"
apt-get update -q
apt-get upgrade -y -q
apt-get install -y -q ufw fail2ban unattended-upgrades ca-certificates curl git gnupg

echo "== security updates"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF

echo "== deploy user $user"
if ! id "$user" > /dev/null 2>&1; then
  adduser --disabled-password --gecos "" "$user"
fi
usermod -aG sudo "$user"
install -d -m 0700 -o "$user" -g "$user" "/home/$user/.ssh"
install -m 0600 -o "$user" -g "$user" "$key_file" "/home/$user/.ssh/authorized_keys"

echo "== sshd"
cat > /etc/ssh/sshd_config.d/10-kts.conf <<'EOF'
# SECURITY_BASELINE §12: key only, no root.
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
PermitEmptyPasswords no
X11Forwarding no
MaxAuthTries 3
EOF
sshd -t
systemctl reload ssh

echo "== firewall"
ufw default deny incoming
ufw default allow outgoing
if [ -n "$admin_address" ]; then
  ufw allow from "$admin_address" to any port 22 proto tcp
  # A first run without the address allowed 22 to everyone: that rule goes (IPv4 and IPv6),
  # otherwise it would keep SSH open next to the narrow one (review of Gate 5).
  ufw delete allow 22/tcp > /dev/null 2>&1 || true
else
  ufw allow 22/tcp
fi
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable

echo "== fail2ban"
cat > /etc/fail2ban/jail.d/kts.local <<'EOF'
[sshd]
enabled = true
maxretry = 5
findtime = 10m
bantime = 1h
EOF
systemctl enable --now fail2ban
systemctl restart fail2ban

echo "== docker"
if ! command -v docker > /dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $VERSION_CODENAME stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
# Containers cannot gain privileges; logs are limited even outside Compose.
cat > /etc/docker/daemon.json <<'EOF'
{
  "no-new-privileges": true,
  "live-restore": true,
  "log-driver": "json-file",
  "log-opts": {"max-size": "5m", "max-file": "5"}
}
EOF
systemctl enable docker
systemctl restart docker

echo "== /etc/kts"
install -d -m 0700 -o root -g root /etc/kts
if [ ! -e /etc/kts/platform.env ]; then
  install -m 0600 -o root -g root "$repo/deploy/prod/platform.env.example" /etc/kts/platform.env
fi
if [ ! -e /etc/kts/monitor.env ]; then
  install -m 0600 -o root -g root "$here/monitor.env.example" /etc/kts/monitor.env
fi
chmod 0600 /etc/kts/platform.env /etc/kts/monitor.env

echo "== systemd units"
for unit in "$here"/systemd/*; do
  sed "s|@REPO@|$repo|g" "$unit" > "/etc/systemd/system/$(basename "$unit")"
done
systemctl daemon-reload
systemctl enable --now kts-disk.timer
# The backup timer is neither enabled nor started here: a reboot before the first backup would
# start it with an empty platform.env, and every night would report a failure. The runbook enables
# it right after the first backup by hand succeeded (section 2, step 7); verify.sh checks that it
# is active and has its next run.

echo "== done. Next: a new SSH login as $user (key, sudo), then the runbook, section Install."

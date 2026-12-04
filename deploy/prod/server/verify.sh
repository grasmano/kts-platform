#!/bin/sh
# Server checklist, automated part (SECURITY_BASELINE §12, §15 items 4 and 7;
# docs/SERVER_CHECKLIST.md). The owner runs it on the server and may send the output to the
# agent: it prints check names and OK/FAIL only, never a value from platform.env.
#
#   sudo sh deploy/prod/server/verify.sh
set -u
failed=0
check() {  # check <name> <command...>
  name=$1
  shift
  if "$@" > /dev/null 2>&1; then
    echo "OK   $name"
  else
    echo "FAIL $name"
    failed=1
  fi
}
sshd_is() { sshd -T 2>/dev/null | grep -qx "$1 $2"; }
only_public_ports() {
  # Listening TCP sockets not on loopback: only 22, 80 and 443.
  ss -Htln | awk '{print $4}' | grep -Ev '^(127\.|\[::1\]|::1)' \
    | sed -E 's/.*:([0-9]+)$/\1/' | sort -u | grep -Evx '22|80|443' | grep -q . && return 1
  return 0
}
ufw_allows_only() {
  ufw status | grep -E 'ALLOW' | awk '{print $1}' | sed 's|/tcp||' | sort -u \
    | grep -Evx '22|80|443' | grep -q . && return 1
  return 0
}
published_only_web() {
  # Docker publishes only Caddy's 80 and 443, on IPv4 (D-73).
  docker ps --format '{{.Ports}}' | tr ',' '\n' | grep -- '->' | sed 's/ //g' \
    | grep -Evx '0\.0\.0\.0:(80->8080|443->8443)/tcp' | grep -q . && return 1
  return 0
}
mode_is() { [ "$(stat -c '%a %U' "$2")" = "$1 root" ]; }
env_filled() {
  for key in KTS_RELEASE KTS_DOMAIN KTS_CADDY_TLS KTS_PG_SUPERUSER_PASSWORD KTS_OWNER_DB_PASSWORD \
    KTS_WEB_DB_PASSWORD KTS_BACKUP_DB_PASSWORD KTS_TOTP_KEYS KTS_SECRET_KEYS \
    KTS_BACKUP_AGE_RECIPIENT KTS_BACKUP_REMOTE; do
    grep -Eq "^$key=.+" /etc/kts/platform.env || return 1
  done
}
no_private_age_key() { ! grep -rqs 'AGE-SECRET-KEY-' /etc/kts /root /home; }

check "ubuntu 24.04" grep -qx 'VERSION_ID="24.04"' /etc/os-release
check "ssh: no root login" sshd_is permitrootlogin no
check "ssh: no passwords" sshd_is passwordauthentication no
check "ssh: no keyboard-interactive" sshd_is kbdinteractiveauthentication no
check "security updates on" sh -c 'apt-config dump | grep -q "APT::Periodic::Unattended-Upgrade \"1\""'
check "ufw active, incoming denied" sh -c 'ufw status verbose | grep -q "Status: active" && ufw status verbose | grep -q "deny (incoming)"'
check "ufw allows only 22, 80, 443" ufw_allows_only
check "fail2ban guards ssh" fail2ban-client status sshd
check "listening only on 22, 80, 443" only_public_ports
check "docker: no-new-privileges" sh -c 'grep -q "\"no-new-privileges\": true" /etc/docker/daemon.json'
check "docker publishes only 80 and 443 (IPv4)" published_only_web
check "/etc/kts is root 700" mode_is 700 /etc/kts
check "platform.env is root 600" mode_is 600 /etc/kts/platform.env
check "monitor.env is root 600" mode_is 600 /etc/kts/monitor.env
check "platform.env filled" env_filled
check "no private age key on the server" no_private_age_key
check "backup timer on" systemctl is-enabled kts-backup.timer
check "disk timer on" systemctl is-enabled kts-disk.timer
check "last backup succeeded" sh -c '[ "$(systemctl show -p Result --value kts-backup.service)" = success ]'
exit $failed

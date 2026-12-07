#!/bin/sh
# Server checklist, automated part (SECURITY_BASELINE §12, §15 items 4 and 7;
# docs/SERVER_CHECKLIST.md). The owner runs it on the server and may send the output to the
# agent: it prints check names and OK/FAIL only, never a value from platform.env.
#
#   sudo sh /opt/kts/platform/deploy/prod/server/verify.sh [admin address for SSH]
#
# With the admin address, SSH must be allowed from that address only (review of Gate 5).
set -u
admin_address=${1:-}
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
ssh_only_from_admin() {
  # Every ufw rule for 22 names the admin address as its source (IPv4 and IPv6 rules alike).
  rules=$(ufw status | grep -E '^22(/tcp)?( \(v6\))? +ALLOW')
  [ -n "$rules" ] || return 1
  printf '%s\n' "$rules" | awk '{print $NF}' | grep -vxF "$admin_address" | grep -q . && return 1
  return 0
}
code_owned_by_root() {
  # The release that root's timers run: no file and no folder above it writable by anyone else.
  real=$(readlink -f /opt/kts/platform) || return 1
  [ -n "$(find "$real" \( ! -user root -o \( ! -type l -perm /022 \) \) -print | head -1)" ] \
    && return 1
  for dir in /opt/kts/platform /opt/kts /opt "$real" "$(dirname "$real")"; do
    [ "$(stat -c %U "$dir")" = root ] || return 1
    [ -z "$(find "$dir" -maxdepth 0 ! -type l -perm /022)" ] || return 1
  done
}
images_scanned() {
  # The images of the release are the ones scan.sh recorded, and the record says PASS.
  release=$(sed -n 's/^KTS_RELEASE=//p' /etc/kts/platform.env | tail -1)
  record="/var/log/kts/trivy-$release.txt"
  [ -n "$release" ] && [ -f "$record" ] && grep -qx 'result: PASS' "$record" || return 1
  for image in kts-platform kts-caddy kts-postgres kts-backup; do
    id=$(docker image inspect --format '{{.Id}}' "$image:$release") || return 1
    grep -qx "image $image:$release $id" "$record" || return 1
  done
  # Every running container of the stack runs an image that some record of this server scanned
  # with PASS (review of Gate 5): a container left on an older build of the same tag fails here.
  # After a rollback without the migrator (runbook, section 4) caddy and postgres may keep the
  # images of the newer release: those were scanned too, under that release's record.
  passed=$(grep -lx 'result: PASS' /var/log/kts/trivy-*.txt) || return 1
  containers=$(docker ps -q --filter label=com.docker.compose.project=kts)
  [ -n "$containers" ] || return 1
  for container in $containers; do
    id=$(docker inspect --format '{{.Image}}' "$container") || return 1
    # shellcheck disable=SC2086  # one argument per record file
    grep -qE "^image [^ ]+ $id\$" $passed || return 1
  done
}
backup_timer_scheduled() {
  systemctl is-active --quiet kts-backup.timer || return 1
  next=$(systemctl show -p NextElapseUSecRealtime --value kts-backup.timer)
  [ -n "$next" ] && [ "$next" != 0 ] && [ "$next" != "n/a" ]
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
if [ -n "$admin_address" ]; then
  check "ssh only from $admin_address" ssh_only_from_admin
fi
check "fail2ban guards ssh" fail2ban-client status sshd
check "listening only on 22, 80, 443" only_public_ports
check "docker: no-new-privileges" sh -c 'grep -q "\"no-new-privileges\": true" /etc/docker/daemon.json'
check "docker publishes only 80 and 443 (IPv4)" published_only_web
check "/etc/kts is root 700" mode_is 700 /etc/kts
check "platform.env is root 600" mode_is 600 /etc/kts/platform.env
check "monitor.env is root 600" mode_is 600 /etc/kts/monitor.env
check "platform.env filled" env_filled
check "no private age key on the server" no_private_age_key
check "backups leave the server (no local-only mode)" sh -c '! grep -Eq "^KTS_BACKUP_LOCAL_ONLY=1" /etc/kts/platform.env'
check "code of the release belongs to root" code_owned_by_root
check "images of the release scanned by Trivy here, PASS" images_scanned
check "backup timer on, next run scheduled" backup_timer_scheduled
check "disk timer on" sh -c 'systemctl is-enabled kts-disk.timer && systemctl is-active kts-disk.timer'
check "last backup succeeded" sh -c '[ "$(systemctl show -p Result --value kts-backup.service)" = success ]'
exit $failed

#!/bin/sh
# A backup into an SFTP storage whose pinned host key is no key (review of Gate 5): an ECDSA key
# whose point lies off its curve. backup.sh's format check cannot tell such a point (its fields
# have the right lengths); the real rclone of the backup image must refuse it while it reads the
# pinned key, before any connection, and nothing may be dumped. On a running production stack (CI
# job prod-stack; the local staging the same way):
#
#   KTS_ENV_FILE=<platform.env> sh tools/ci/sftp_host_key.sh <work folder> <release tag>
#
# No SFTP server is needed: the address is a documentation one (RFC 5737) that nobody answers.
# Throwaway values only.
set -eu
work=$1
release=$2
env_file=${KTS_ENV_FILE:?set KTS_ENV_FILE}
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
kc() { sh deploy/prod/kts-compose.sh "$@"; }
mkdir -p "$work"

# The key of tests/unit/test_backup_script.py (OFF_CURVE): the right fields, 0x04 then 64 bytes of
# 0x02 - not a point of P-256.
key=$(python3 -c '
import base64, struct
s = lambda b: struct.pack(">I", len(b)) + b
blob = s(b"ecdsa-sha2-nistp256") + s(b"nistp256") + s(b"\x04" + b"\x02" * 64)
print(base64.b64encode(blob).decode())')
# A password rclone can reveal: the run must fail on the key, not on the password.
pass=$(docker run --rm --network none --entrypoint rclone "kts-backup:$release" obscure ci-throwaway)

sftp_env="$work/sftp.env"
{
  grep -v -e '^KTS_BACKUP_LOCAL_ONLY=' -e '^KTS_BACKUP_REMOTE=' -e '^KTS_OFFSITE_' "$env_file"
  echo "KTS_BACKUP_REMOTE=offsite:kts-copies"
  echo "KTS_OFFSITE_TYPE=sftp"
  echo "KTS_OFFSITE_HOST=192.0.2.1"
  echo "KTS_OFFSITE_PORT=23"
  echo "KTS_OFFSITE_USER=ci-throwaway"
  echo "KTS_OFFSITE_PASS=$pass"
  echo "KTS_OFFSITE_KNOWN_HOSTS=[192.0.2.1]:23 ecdsa-sha2-nistp256 $key"
} > "$sftp_env"
chmod 600 "$sftp_env"

copies() {
  KTS_ENV_FILE="$sftp_env" kc --profile backup run --rm --no-deps --entrypoint ls backup -A /backups
}
before=$(copies)

echo "== backup into an SFTP storage pinned to a key off its curve"
if KTS_ENV_FILE="$sftp_env" kc --profile backup run --rm backup > "$work/sftp.log" 2>&1; then
  cat "$work/sftp.log" >&2
  echo "sftp: the backup succeeded with a host key that is no key" >&2
  exit 1
fi
for expected in "ssh: invalid curve point" "nothing was dumped"; do
  if ! grep -q "$expected" "$work/sftp.log"; then
    cat "$work/sftp.log" >&2
    echo "sftp: expected \"$expected\" in the output of the backup" >&2
    exit 1
  fi
done
after=$(copies)
if [ "$before" != "$after" ]; then
  echo "sftp: the backup folder changed: before [$before], after [$after]" >&2
  exit 1
fi
echo "sftp: the key off its curve refused by rclone; nothing dumped, no copy added"

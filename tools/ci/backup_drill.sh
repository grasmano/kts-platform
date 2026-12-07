#!/bin/sh
# S14 end to end on a running production stack (CI job prod-stack; the local staging the same way):
#
#   KTS_ENV_FILE=<platform.env> sh tools/ci/backup_drill.sh <work folder> <release tag>
#
# 1. synthetic records (an encrypted TOTP secret and integration password, a stored import file),
#    then a backup with a throwaway age key (KTS_BACKUP_LOCAL_ONLY=1 must be in the environment
#    file): copy A;
# 2. rotation of all three keys as the runbook does it (section 5): TOTP and integration secrets
#    (new versions first, re-encryption), then a new age key for the copies; a second backup,
#    copy B, under the new keys;
# 3. copy A with the NEW versions of the application keys only: must be refused;
# 4. copy A with the NEW age key only: must be refused, nothing restored;
# 5. copy A with the age key and the key versions of its own manifest: must pass, and both
#    decryption checks must have seen the synthetic records (review of Gate 5: zero decrypted
#    records proved nothing);
# 6. copy B with the new keys only: must pass.
# Everything here is throwaway: keys, passwords, records.
set -eu
work=$1
release=$2
env_file=${KTS_ENV_FILE:?set KTS_ENV_FILE}
root=$(cd "$(dirname "$0")/../.." && pwd)
python=${PYTHON:-python}
kc() { sh "$root/deploy/prod/kts-compose.sh" "$@"; }
key() { "$python" -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"; }
age_key() {  # age_key <file>: a new age identity; prints its public key
  docker run --rm --entrypoint age-keygen "kts-backup:$release" > "$1" 2>/dev/null
  grep -o 'age1[0-9a-z]*' "$1" | head -1
}
drill() {  # drill <copy> <identity> <environment file>
  "$python" "$root/deploy/prod/restore_drill.py" --copy "$1" --identity "$2" --env-file "$3" \
    --release "$release"
}
grep -qx 'KTS_BACKUP_LOCAL_ONLY=1' "$env_file" || { echo "drill: KTS_BACKUP_LOCAL_ONLY=1 missing" >&2; exit 1; }
mkdir -p "$work"

kc --profile backup build backup
recipient=$(age_key "$work/age-identity.txt")
sed -i "s|^KTS_BACKUP_AGE_RECIPIENT=.*|KTS_BACKUP_AGE_RECIPIENT=$recipient|" "$env_file"

echo "== 1. synthetic encrypted records, backup (copy A)"
kc exec -T web python - < "$root/tools/ci/seed_encrypted.py"
kc --profile backup run --rm backup
cp "$env_file" "$work/before-rotation.env"

echo "== 2. rotation of all three keys, backup (copy B)"
new_totp=$(key)
new_secret=$(key)
sed -i -e "s|^KTS_TOTP_KEYS=\(.*\)|KTS_TOTP_KEYS=r2:$new_totp,\1|" \
  -e "s|^KTS_SECRET_KEYS=\(.*\)|KTS_SECRET_KEYS=r2:$new_secret,\1|" "$env_file"
kc up -d --wait --wait-timeout 300
kc exec -T web python -m app.cli rotate-totp-key
kc exec -T web python -m app.cli rotate-secret-key
kc exec -T web python -m app.cli verify-mfa-secrets
kc exec -T web python -m app.cli verify-secrets
new_recipient=$(age_key "$work/age-identity-2.txt")
sed -i "s|^KTS_BACKUP_AGE_RECIPIENT=.*|KTS_BACKUP_AGE_RECIPIENT=$new_recipient|" "$env_file"
sleep 1  # copies are named by the second
kc --profile backup run --rm backup
{
  grep -v -e '^KTS_TOTP_KEYS=' -e '^KTS_SECRET_KEYS=' "$env_file"
  echo "KTS_TOTP_KEYS=r2:$new_totp"
  echo "KTS_SECRET_KEYS=r2:$new_secret"
} > "$work/new-only.env"

copies="$work/copies"
mkdir -p "$copies"
# As root inside the container: the copies belong to the backup user (999). They are handed to
# the user running the drill, who writes the report into the copy's folder (on a Linux runner a
# folder copied by root stays root's otherwise).
docker run --rm --user 0:0 -e "OWNER=$(id -u):$(id -g)" \
  --mount type=volume,source=kts_backups,target=/b,readonly \
  --mount "type=bind,source=$copies,target=/out" --entrypoint sh "kts-backup:$release" \
  -c 'cp -r /b/2* /out/ && chown -R "$OWNER" /out && chmod -R u+rwX /out'
copy_a=$(ls -d "$copies"/2* | sort | sed -n 1p)
copy_b=$(ls -d "$copies"/2* | sort | sed -n 2p)
[ -n "$copy_a" ] && [ -n "$copy_b" ] || { echo "drill: expected two copies" >&2; exit 1; }
report_of() { ls "$1"/restore-report-*.md | head -1; }

echo "== 3. copy A, new versions of the application keys only: refused"
if drill "$copy_a" "$work/age-identity.txt" "$work/new-only.env"; then
  echo "drill: a copy from before the rotation was restored with the new keys only" >&2
  exit 1
fi
report=$(report_of "$copy_a")
grep -q '| key versions of the manifest present | KTS_TOTP_KEYS lacks' "$report"
grep -q '| TOTP secrets decrypt (0 ok) | 1 failed |' "$report"

echo "== 4. copy A, the new age key only: refused"
if drill "$copy_a" "$work/age-identity-2.txt" "$work/before-rotation.env"; then
  echo "drill: a copy was decrypted with an age key it was not made for" >&2
  exit 1
fi
grep -q '| database restored | database restore failed' "$report"

echo "== 5. copy A with the keys of its own manifest: passes"
drill "$copy_a" "$work/age-identity.txt" "$work/before-rotation.env"
grep -q '| TOTP secrets decrypt (1 ok) | OK |' "$report"
grep -q '| integration credentials decrypt (1 ok) | OK |' "$report"
grep -q '| stored files present and intact (1) | OK |' "$report"
# The manifest itself counts the one synthetic import (review of Gate 5).
grep -q '| stored files counted in the manifest | OK |' "$report"
"$python" -c "import json, sys; assert json.load(open(sys.argv[1]))['stored_files'] == 1" \
  "$copy_a/manifest.json"

echo "== 6. copy B, made after the rotation, with the new keys only: passes"
drill "$copy_b" "$work/age-identity-2.txt" "$work/new-only.env"
report=$(report_of "$copy_b")
grep -q '| TOTP secrets decrypt (1 ok) | OK |' "$report"
grep -q '| integration credentials decrypt (1 ok) | OK |' "$report"
echo "drill: S14 mechanics passed"

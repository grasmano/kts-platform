#!/bin/sh
# S14 end to end on a running production stack (CI job prod-stack; the local staging the same way):
#
#   KTS_ENV_FILE=<platform.env> sh tools/ci/backup_drill.sh <work folder> <release tag>
#
# 1. synthetic records (an encrypted TOTP secret and integration password, a stored import file),
#    then a backup with a throwaway age key (KTS_BACKUP_LOCAL_ONLY=1 must be in the environment
#    file);
# 2. rotation of both keys as the runbook does it (section 5): new versions first, re-encryption;
# 3. the copy from before the rotation, restored with the NEW versions only: must be refused;
# 4. the same copy with the versions of its manifest: must pass, and both decryption checks must
#    have seen the synthetic records (review of Gate 5: zero decrypted records proved nothing).
# Everything here is throwaway: keys, passwords, records.
set -eu
work=$1
release=$2
env_file=${KTS_ENV_FILE:?set KTS_ENV_FILE}
root=$(cd "$(dirname "$0")/../.." && pwd)
python=${PYTHON:-python}
kc() { sh "$root/deploy/prod/kts-compose.sh" "$@"; }
key() { "$python" -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"; }
grep -qx 'KTS_BACKUP_LOCAL_ONLY=1' "$env_file" || { echo "drill: KTS_BACKUP_LOCAL_ONLY=1 missing" >&2; exit 1; }
mkdir -p "$work"

kc --profile backup build backup
docker run --rm --entrypoint age-keygen "kts-backup:$release" > "$work/age-identity.txt" 2>/dev/null
recipient=$(grep -o 'age1[0-9a-z]*' "$work/age-identity.txt" | head -1)
sed -i "s|^KTS_BACKUP_AGE_RECIPIENT=.*|KTS_BACKUP_AGE_RECIPIENT=$recipient|" "$env_file"

echo "== 1. synthetic encrypted records, backup"
kc exec -T web python - < "$root/tools/ci/seed_encrypted.py"
kc --profile backup run --rm backup
cp "$env_file" "$work/before-rotation.env"

echo "== 2. rotation of both keys"
new_totp=$(key)
new_secret=$(key)
sed -i -e "s|^KTS_TOTP_KEYS=\(.*\)|KTS_TOTP_KEYS=r2:$new_totp,\1|" \
  -e "s|^KTS_SECRET_KEYS=\(.*\)|KTS_SECRET_KEYS=r2:$new_secret,\1|" "$env_file"
kc up -d --wait --wait-timeout 300
kc exec -T web python -m app.cli rotate-totp-key
kc exec -T web python -m app.cli rotate-secret-key
kc exec -T web python -m app.cli verify-mfa-secrets
kc exec -T web python -m app.cli verify-secrets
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
copy=$(ls -d "$copies"/2* | head -1)

echo "== 3. the copy from before the rotation, new key versions only: refused"
if "$python" "$root/deploy/prod/restore_drill.py" --copy "$copy" \
  --identity "$work/age-identity.txt" --env-file "$work/new-only.env" --release "$release"; then
  echo "drill: a copy from before the rotation was restored with the new keys only" >&2
  exit 1
fi
report=$(ls "$copy"/restore-report-*.md | head -1)
grep -q '| key versions of the manifest present | KTS_TOTP_KEYS lacks' "$report"
grep -q '| TOTP secrets decrypt (0 ok) | 1 failed |' "$report"

echo "== 4. the same copy with the versions of its manifest: passes"
"$python" "$root/deploy/prod/restore_drill.py" --copy "$copy" \
  --identity "$work/age-identity.txt" --env-file "$work/before-rotation.env" --release "$release"
grep -q '| TOTP secrets decrypt (1 ok) | OK |' "$report"
grep -q '| integration credentials decrypt (1 ok) | OK |' "$report"
grep -q '| stored files present and intact (1) | OK |' "$report"
echo "drill: S14 mechanics passed"

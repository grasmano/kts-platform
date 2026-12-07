#!/bin/sh
# A backup into an S3 storage that grants write-only access (Q-30, review of Gate 5), on a running
# production stack (CI job prod-stack, after backup_drill.sh; the local staging the same way):
#
#   KTS_ENV_FILE=<platform.env> sh tools/ci/write_only_s3.sh <work folder> <release tag>
#
# tools/ci/write_only_s3.py answers 403 to every read, listing and delete, as a bucket policy of
# PutObject only does. The copy must arrive whole (its SHA256SUMS checked on the storage's side)
# with no request refused, through a single upload and a multipart one alike (a dump past the
# upload cutoff goes in parts). Throwaway credentials and data only.
set -eu
work=$1
release=$2
env_file=${KTS_ENV_FILE:?set KTS_ENV_FILE}
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
kc() { sh deploy/prod/kts-compose.sh "$@"; }
server=kts-ci-s3
mkdir -p "$work"

docker rm -f "$server" > /dev/null 2>&1 || true
# The application image has Python; no mount: the script is copied in, the objects stay inside.
docker create --name "$server" --network kts_egress --entrypoint python "kts-platform:$release" \
  /tmp/s3.py 9000 /tmp/s3 > /dev/null
trap 'docker rm -f "$server" > /dev/null 2>&1' EXIT INT TERM
docker cp tools/ci/write_only_s3.py "$server:/tmp/s3.py"
docker start "$server" > /dev/null
tries=0
until docker exec "$server" python -c \
  "import socket; socket.create_connection(('127.0.0.1', 9000), 1)" > /dev/null 2>&1; do
  tries=$((tries + 1))
  [ "$tries" -lt 30 ] || { echo "s3: the endpoint did not start" >&2; exit 1; }
  sleep 1
done

s3_env="$work/s3.env"
{
  grep -v -e '^KTS_BACKUP_LOCAL_ONLY=' -e '^KTS_BACKUP_REMOTE=' -e '^KTS_OFFSITE_' "$env_file"
  echo "KTS_BACKUP_REMOTE=offsite:kts-copies"
  echo "KTS_OFFSITE_TYPE=s3"
  echo "KTS_OFFSITE_PROVIDER=Other"
  echo "KTS_OFFSITE_ENDPOINT=http://$server:9000"
  echo "KTS_OFFSITE_REGION=us-east-1"
  echo "KTS_OFFSITE_ACCESS_KEY_ID=ci-write-only"
  echo "KTS_OFFSITE_SECRET_ACCESS_KEY=ci-throwaway"
} > "$s3_env"
chmod 600 "$s3_env"

echo "== backup into a write-only S3 storage"
# A cutoff of 100 KB: the dump goes as a multipart upload, the small files as single ones.
KTS_ENV_FILE="$s3_env" kc --profile backup run --rm -e RCLONE_S3_UPLOAD_CUTOFF=100k backup

log=$(docker exec "$server" cat /tmp/s3/requests.log)
refused=$(printf '%s\n' "$log" | grep -cv ' 200$' || true)
if [ "$refused" -ne 0 ]; then
  echo "s3: $refused request(s) beyond write-only access:" >&2
  printf '%s\n' "$log" | grep -v ' 200$' >&2
  exit 1
fi
printf '%s\n' "$log" | grep -q '^POST ' || { echo "s3: no multipart upload was made" >&2; exit 1; }
docker exec "$server" sh -c \
  'cd /tmp/s3/kts-copies/2* && ls manifest.json > /dev/null && sha256sum -c SHA256SUMS'
echo "s3: copy arrived whole, no request refused ($(printf '%s\n' "$log" | wc -l) requests)"

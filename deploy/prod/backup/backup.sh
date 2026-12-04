#!/bin/sh
# One backup (SECURITY_BASELINE §14, §6.1): the database and the uploads volume, encrypted with
# age, a manifest without secrets, the last copies kept on the server, one sent to the external
# storage. Started by the server's timer (02:00 Europe/Tallinn) through
# `kts-compose.sh run --rm backup`, and by hand before every release with a migration (runbook).
#
# Environment (compose.prod.yml names each one):
#   PGHOST, PGDATABASE, PGUSER=kts_backup, PGPASSWORD - the read-only backup login;
#   KTS_BACKUP_AGE_RECIPIENT - the age public key; the private key is never on the server;
#   KTS_BACKUP_REMOTE        - rclone destination ("remote:bucket/path"), required;
#   KTS_BACKUP_LOCAL_ONLY    - "1": no external storage, the copy stays here (CI, staging only);
#   RCLONE_CONFIG_*          - the remote, with write-only credentials (Q-30);
#   KTS_OFFSITE_KNOWN_HOSTS  - for an SFTP remote (Storage Box): its host key, known_hosts lines;
#   KTS_BACKUP_KEEP_LOCAL    - copies kept on the server (default 2: the disk is 50 GB).
#
# Review of Gate 5:
#   - the dump, the manifest (key versions, rows per table) and the list of stored files all come
#     from ONE snapshot of the database: a read-only transaction exports it and stays open until
#     the three are read; pg_dump imports it;
#   - no plain text ever lands on a disk: pg_dump and tar stream straight into age, so a run cut
#     off by a power loss leaves at most encrypted pieces, which the next run removes;
#   - success means the copy reached the external storage, unless KTS_BACKUP_LOCAL_ONLY=1;
#   - rclone never reads the destination (write-only credentials cannot).
# The output names files, sizes and counts only.
set -eu
umask 077

recipient=${KTS_BACKUP_AGE_RECIPIENT:-}
if ! printf '%s' "$recipient" | grep -Eq '^age1[0-9a-z]{58}$'; then
  echo "backup: KTS_BACKUP_AGE_RECIPIENT is not an age public key" >&2
  exit 1
fi
keep=${KTS_BACKUP_KEEP_LOCAL:-2}
case $keep in ''|*[!0-9]*|0) echo "backup: KTS_BACKUP_KEEP_LOCAL must be 1 or more" >&2; exit 1;; esac
remote=${KTS_BACKUP_REMOTE:-}
if [ -z "$remote" ] && [ "${KTS_BACKUP_LOCAL_ONLY:-}" != 1 ]; then
  echo "backup: KTS_BACKUP_REMOTE is empty: a copy that never leaves the server is no backup" \
    "(KTS_BACKUP_LOCAL_ONLY=1 is for CI and staging only)" >&2
  exit 1
fi
# An SFTP storage (Storage Box) is reached only with its host key pinned: rclone without a
# known_hosts file accepts any server, and a man in the middle would get the storage password
# (security review of Gate 5, owner 04.12.2026). Checked before anything is dumped.
known_hosts=${KTS_OFFSITE_KNOWN_HOSTS:-}
host_key='^[^ ]+ (ssh-ed25519|ecdsa-sha2-nistp(256|384|521)|rsa-sha2-(256|512)|ssh-rsa) [A-Za-z0-9+/]+=*$'
if [ -n "$remote" ] && [ "${RCLONE_CONFIG_OFFSITE_TYPE:-}" = sftp ]; then
  if [ -z "$known_hosts" ] || printf '%s\n' "$known_hosts" | grep -Evq "$host_key"; then
    echo "backup: KTS_OFFSITE_KNOWN_HOSTS must hold the storage's host key (known_hosts lines)" >&2
    exit 1
  fi
fi

root=/backups
# Pieces of a run that was cut off: encrypted only, but no copy; gone before a new one starts.
for old in "$root"/.work-*; do
  [ -e "$old" ] && rm -rf "$old" && echo "backup: removed the unfinished $(basename "$old")"
done
stamp=$(date -u +%Y%m%dT%H%M%SZ)
work="$root/.work-$stamp"
final="$root/$stamp"
mkdir "$work"
psql_pid=""
cleanup() {
  [ -n "$psql_pid" ] && kill "$psql_pid" 2>/dev/null
  rm -rf "$work"
}
trap cleanup EXIT INT TERM

# 1. The snapshot. A psql session reads its commands from a pipe; its transaction exports the
#    snapshot and stays open until COMMIT at the end. Its answers go to session.out.
mkfifo "$work/session"
psql --no-password --quiet --tuples-only --no-align --set=ON_ERROR_STOP=1 \
  < "$work/session" > "$work/session.out" &
psql_pid=$!
exec 3> "$work/session"
printf '%s\n' "BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY;" \
  "SELECT 'snapshot=' || pg_export_snapshot();" >&3
snapshot=""
tries=0
while [ -z "$snapshot" ]; do
  snapshot=$(sed -n 's/^snapshot=//p' "$work/session.out")
  [ -n "$snapshot" ] && break
  tries=$((tries + 1))
  if [ "$tries" -gt 600 ] || ! kill -0 "$psql_pid" 2>/dev/null; then
    echo "backup: the database gave no snapshot" >&2
    exit 1
  fi
  sleep 0.1
done

# 2. Database: custom format from that snapshot, streamed into age. The exit status of pg_dump is
#    kept apart: the status of a pipeline is its last command's.
{ pg_dump --format=custom --no-password --snapshot="$snapshot"; echo "$?" > "$work/dump.status"; } \
  | age --encrypt --recipient "$recipient" --output "$work/db.dump.age"
if [ "$(cat "$work/dump.status" 2>/dev/null)" != 0 ]; then
  echo "backup: pg_dump failed" >&2
  exit 1
fi

# 3. The stored files the snapshot refers to (Logistics Audit imports that keep their file,
#    services/imports.py FILE_KEEPING_STATUSES): each must be in the uploads archive.
printf '%s\n' "\\o $work/files.txt" \
  "SELECT 'logistics_audit/files/' || sha256 || '.xlsx' FROM logistics_audit.import_file
     WHERE status IN ('imported', 'pending_review') ORDER BY 1;" \
  "\\o" >&3

# 4. Uploads (read-only mount), streamed into age; tar lists what it took.
{ tar -C /srv/kts/data --index-file="$work/uploads.list" -cvf - . ; echo "$?" > "$work/tar.status"; } \
  | age --encrypt --recipient "$recipient" --output "$work/uploads.tar.age"
if [ "$(cat "$work/tar.status" 2>/dev/null)" != 0 ]; then
  echo "backup: tar of the uploads failed" >&2
  exit 1
fi
(cd "$work" && sha256sum db.dump.age uploads.tar.age > SHA256SUMS)

# 5. Manifest without secrets (SECURITY_BASELINE §6.1), in the same transaction: when, for which
#    recipient, the schema revision, the key versions the secrets of THIS dump are encrypted with
#    (a restore needs exactly these from the offline key copies) and the rows per table of THIS
#    dump (the restore drill expects the same numbers).
fingerprint=$(printf '%s' "$recipient" | sha256sum | cut -c1-16)
db_sha256=$(cut -d' ' -f1 "$work/SHA256SUMS" | sed -n 1p)
uploads_sha256=$(cut -d' ' -f1 "$work/SHA256SUMS" | sed -n 2p)
stored=$(grep -c . "$work/files.txt" 2>/dev/null || true)
{
  printf '\\set created_at %s\n\\set fingerprint %s\n' "$stamp" "$fingerprint"
  printf '\\set db_sha256 %s\n\\set uploads_sha256 %s\n' "$db_sha256" "$uploads_sha256"
  printf '\\set stored_files %s\n' "${stored:-0}"
  printf '\\o %s\n' "$work/manifest.json"
  cat <<'SQL'
SELECT json_build_object(
  'created_at', :'created_at',
  'age_recipient_sha256_16', :'fingerprint',
  'files', json_build_object('db.dump.age', :'db_sha256', 'uploads.tar.age', :'uploads_sha256'),
  'schema_revision', (SELECT string_agg(version_num, ',') FROM core.alembic_version),
  'totp_key_ids', (
    SELECT coalesce(json_agg(DISTINCT key_id ORDER BY key_id), '[]'::json) FROM (
      SELECT totp_key_id AS key_id FROM core.app_user WHERE totp_key_id IS NOT NULL
      UNION SELECT pending_totp_key_id FROM core.user_session WHERE pending_totp_key_id IS NOT NULL
    ) AS used
  ),
  'secret_key_ids', (
    SELECT coalesce(json_agg(DISTINCT key_id ORDER BY key_id), '[]'::json)
    FROM core.integration_credential WHERE key_id IS NOT NULL
  ),
  'postgres_version', (SELECT current_setting('server_version')),
  'stored_files', :stored_files,
  -- Rows per table of the snapshot of the dump: the restore drill expects exactly these.
  'row_counts', (
    SELECT json_object_agg(name, rows ORDER BY name) FROM (
      SELECT table_schema || '.' || table_name AS name,
             (xpath('/row/c/text()', query_to_xml(
               format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name),
               false, true, '')))[1]::text::bigint AS rows
      FROM information_schema.tables
      WHERE table_type = 'BASE TABLE'
        AND table_schema IN ('core', 'catalog', 'erply', 'supply_planner', 'logistics_audit')
    ) AS counted
  )
);
SQL
  printf '\\o\nCOMMIT;\n'
} >&3
exec 3>&-
wait "$psql_pid"
psql_pid=""
if [ ! -s "$work/manifest.json" ]; then
  echo "backup: the manifest was not written" >&2
  exit 1
fi

# Every stored file of the snapshot is in the archive. A file deleted between the snapshot and the
# archive (an import removed at that very moment) fails this copy; the next run takes a new one.
missing=0
while read -r path; do
  [ -n "$path" ] || continue
  grep -qxF "./$path" "$work/uploads.list" || missing=$((missing + 1))
done < "$work/files.txt"
if [ "$missing" -ne 0 ]; then
  echo "backup: $missing stored file(s) of the database are not in the uploads archive" >&2
  exit 1
fi
rm -f "$work/session" "$work/session.out" "$work/dump.status" "$work/tar.status" \
  "$work/files.txt" "$work/uploads.list"

mv "$work" "$final"
trap - EXIT INT TERM
echo "backup: $stamp db $(wc -c < "$final/db.dump.age") bytes," \
  "uploads $(wc -c < "$final/uploads.tar.age") bytes, stored files ${stored:-0}"

# 6. Only the newest copies stay on the server; the rest live in the external storage.
ls -1d "$root"/2*/ 2>/dev/null | sort | head -n "-$keep" | while read -r old; do
  rm -rf "$old"
  echo "backup: removed local $(basename "$old")"
done

# 7. External storage, write-only credentials: rclone neither lists, nor reads, nor deletes there
#    (--no-check-dest: no HEAD or listing before the upload; --s3-no-head: none after it).
#    Retention is the storage's own lifecycle rule (runbook, Q-30).
if [ -n "$remote" ]; then
  if [ "${RCLONE_CONFIG_OFFSITE_TYPE:-}" = sftp ]; then
    hosts=$(mktemp)
    trap 'rm -f "$hosts"' EXIT INT TERM
    printf '%s\n' "$known_hosts" > "$hosts"
    export RCLONE_CONFIG_OFFSITE_KNOWN_HOSTS_FILE="$hosts"
  fi
  rclone copy --no-check-dest --s3-no-check-bucket --s3-no-head "$final" "$remote/$stamp"
  echo "backup: sent $stamp"
else
  echo "backup: KTS_BACKUP_LOCAL_ONLY=1, the copy stays on this server only" >&2
fi

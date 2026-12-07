#!/bin/sh
# One backup (SECURITY_BASELINE §14, §6.1): the database and the uploads volume, encrypted with
# age, a manifest without secrets, the last copies kept on the server, one sent to the external
# storage. Started by the server's timer (02:00 Europe/Tallinn) through
# `kts-compose.sh run --rm backup`, and by hand before every release with a migration (runbook).
#
# Environment (compose.prod.yml names each one):
#   PGHOST, PGDATABASE, PGUSER=kts_backup, PGPASSWORD - the read-only backup login;
#   KTS_BACKUP_AGE_RECIPIENT - the age public key; the private key is never on the server;
#   KTS_BACKUP_REMOTE        - "offsite:<bucket/path>", the external storage, required;
#   KTS_BACKUP_LOCAL_ONLY    - "1": no external storage, the copy stays here (CI, staging only);
#   RCLONE_CONFIG_*          - the remote, with write-only credentials (Q-30);
#   KTS_OFFSITE_KNOWN_HOSTS  - for an SFTP remote (Storage Box): its host key, known_hosts lines;
#   KTS_BACKUP_KEEP_LOCAL    - copies kept on the server (default 2: the disk is 50 GB);
#   KTS_BACKUP_DIR, KTS_BACKUP_DATA_DIR - tests only (tests/unit/test_backup_run.py): the copies
#                              and the uploads, mounted at /backups and /srv/kts/data otherwise.
#
# Review of Gate 5:
#   - the dump, the manifest (key versions, rows per table) and the list of stored files all come
#     from ONE snapshot of the database: a read-only transaction exports it and stays open until
#     the three are read; pg_dump imports it;
#   - no plain text ever lands on a disk: pg_dump and tar stream straight into age, so a run cut
#     off by a power loss leaves at most encrypted pieces, which the next run removes;
#   - success means the copy reached the external storage, unless KTS_BACKUP_LOCAL_ONLY=1;
#   - rclone never reads the destination (write-only credentials cannot);
#   - the dump is read back (pg_restore --list) on its way into age: a copy whose dump does not
#     read is no copy (SECURITY_BASELINE §14).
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
# The destination is the external storage and nothing else (review of Gate 5): rclone would take
# a path, or a remote of type "local", as a folder on this very server, and a lost server would
# take both copies with it.
offsite_type=${RCLONE_CONFIG_OFFSITE_TYPE:-}
if [ -n "$remote" ]; then
  case $remote in offsite:?*) ;; *) remote_ok=no ;; esac
  case $offsite_type in s3|sftp) ;; *) remote_ok=no ;; esac
  if [ "${remote_ok:-yes}" = no ]; then
    echo "backup: KTS_BACKUP_REMOTE must be offsite:<path>, an external storage of type s3 or" \
      "sftp (KTS_OFFSITE_TYPE)" >&2
    exit 1
  fi
fi
# An SFTP storage (Storage Box) is reached only with its host key pinned: rclone without a
# known_hosts file accepts any server, and a man in the middle would get the storage password
# (security review of Gate 5, owner 04.12.2026). Checked before anything is dumped: each line is
# "<host> <type> <key>", and the key must be a key of that type (its blob names the type and has
# the length of one), not any base64 (review of Gate 5).
known_hosts=${KTS_OFFSITE_KNOWN_HOSTS:-}
ssh_fields() {  # ssh_fields <base64 blob>: the lengths of its SSH strings, or a failure
  # A key blob is a run of strings, each a 4-byte big-endian length and that many bytes, with
  # nothing left over (RFC 4253 §6.6). A length that does not fit fails the whole blob.
  # The decoding is checked on its own: inside a pipeline its failure would be lost (review of
  # Gate 5), and the bytes decoded before a bad character would pass.
  printf '%s' "$1" | base64 -d > /dev/null 2>&1 || return 1
  bytes=$(printf '%s' "$1" | base64 -d 2>/dev/null | od -An -v -tu1) || return 1
  # shellcheck disable=SC2086  # one argument per byte
  set -- $bytes
  [ $# -gt 0 ] || return 1
  lengths=""
  while [ $# -gt 0 ]; do
    [ $# -ge 4 ] || return 1
    n=$(( ($1 << 24) + ($2 << 16) + ($3 << 8) + $4 ))
    shift 4
    [ "$n" -le $# ] || return 1
    lengths="$lengths $n"
    shift "$n"
  done
  echo "$lengths"
}
ssh_text() {  # ssh_text <base64 blob> <offset> <length>: bytes of the blob as text
  printf '%s' "$1" | base64 -d 2>/dev/null | head -c $(($2 + $3)) | tail -c "$3"
}
host_key_ok() {  # host_key_ok <type> <base64 blob>
  # The blob of a key of the type named, field by field: its type string first, then the key
  # material of exactly that type's size (review of Gate 5: a total length alone let a broken
  # inner length through).
  fields=$(ssh_fields "$2") || return 1
  [ "$(ssh_text "$2" 4 "${#1}")" = "$1" ] || return 1
  case $1 in
    ssh-ed25519) [ "$fields" = " 11 32" ] ;;
    ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521)
      curve=${1#ecdsa-sha2-}
      [ "$(ssh_text "$2" 27 8)" = "$curve" ] || return 1
      case $curve in
        nistp256) [ "$fields" = " 19 8 65" ] ;;
        nistp384) [ "$fields" = " 19 8 97" ] ;;
        nistp521) [ "$fields" = " 19 8 133" ] ;;
      esac ;;
    ssh-rsa)
      # shellcheck disable=SC2086  # the three lengths
      set -- $fields
      [ $# -eq 3 ] && [ "$1" -eq 7 ] && [ "$2" -ge 1 ] && [ "$2" -le 8 ] && [ "$3" -ge 257 ] ;;
    *) return 1 ;;
  esac
}
if [ -n "$remote" ] && [ "$offsite_type" = sftp ]; then
  lines=0
  bad=0
  while read -r host type blob extra; do
    [ -n "$host" ] || continue
    lines=$((lines + 1))
    { [ -z "$extra" ] && host_key_ok "$type" "$blob"; } || bad=$((bad + 1))
  done <<EOF
$known_hosts
EOF
  if [ "$lines" -eq 0 ] || [ "$bad" -ne 0 ]; then
    echo "backup: KTS_OFFSITE_KNOWN_HOSTS must hold the storage's host key (known_hosts lines)" >&2
    exit 1
  fi
fi

root=${KTS_BACKUP_DIR:-/backups}
data=${KTS_BACKUP_DATA_DIR:-/srv/kts/data}
# Pieces of a run that was cut off: encrypted only, but no copy; gone before a new one starts.
for old in "$root"/.work-*; do
  [ -e "$old" ] && rm -rf "$old" && echo "backup: removed the unfinished $(basename "$old")"
done
stamp=$(date -u +%Y%m%dT%H%M%SZ)
work="$root/.work-$stamp"
final="$root/$stamp"
mkdir "$work"
psql_pid=""
toc_pid=""
hosts=""
cleanup() {
  [ -n "$psql_pid" ] && kill "$psql_pid" 2>/dev/null
  [ -n "$toc_pid" ] && kill "$toc_pid" 2>/dev/null
  [ -n "$hosts" ] && rm -f "$hosts"
  rm -rf "$work"
}
trap cleanup EXIT INT TERM

# 0. An SFTP storage is reached before anything is dumped (review of Gate 5): the SSH library of
#    rclone parses the pinned host key in full - the format check above cannot tell a point off
#    its curve - and the server must present that very key. The folder of this copy is made
#    there (a write, as the credentials allow). A refused key, address or password fails the run
#    with nothing dumped.
if [ -n "$remote" ] && [ "$offsite_type" = sftp ]; then
  hosts=$(mktemp)
  printf '%s\n' "$known_hosts" > "$hosts"
  export RCLONE_CONFIG_OFFSITE_KNOWN_HOSTS_FILE="$hosts"
  if ! rclone mkdir "$remote/$stamp"; then
    echo "backup: the external storage refused the connection (host key, address or" \
      "password); nothing was dumped" >&2
    exit 1
  fi
fi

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

# 2. Database: custom format from that snapshot, streamed into age. On the way, tee hands the same
#    bytes to pg_restore --list through a pipe: the dump must read back (SECURITY_BASELINE §14),
#    with no plain file on a disk. pg_restore stops after the table of contents; cat takes the
#    rest, so tee never writes into a closed pipe. Each exit status is kept apart: the status of
#    a pipeline is its last command's.
mkfifo "$work/toc"
# set -e holds in these groups too: a failing command is caught by if, never ends its group early.
{
  if pg_restore --list > /dev/null 2>&1; then s=0; else s=1; fi
  echo "$s" > "$work/toc.status"
  cat > /dev/null
} < "$work/toc" &
toc_pid=$!
{
  if pg_dump --format=custom --no-password --snapshot="$snapshot"; then s=0; else s=1; fi
  echo "$s" > "$work/dump.status"
} | {
  if tee "$work/toc"; then s=0; else s=1; fi
  echo "$s" > "$work/tee.status"
} | age --encrypt --recipient "$recipient" --output "$work/db.dump.age"
wait "$toc_pid" || true
toc_pid=""
if [ "$(cat "$work/dump.status" 2>/dev/null)" != 0 ]; then
  echo "backup: pg_dump failed" >&2
  exit 1
fi
if [ "$(cat "$work/tee.status" 2>/dev/null)" != 0 ] \
  || [ "$(cat "$work/toc.status" 2>/dev/null)" != 0 ]; then
  echo "backup: the dump does not read back (pg_restore --list)" >&2
  exit 1
fi

# 3. The stored files the snapshot refers to (Logistics Audit imports that keep their file,
#    services/imports.py FILE_KEEPING_STATUSES): each must be in the uploads archive.
printf '%s\n' "\\o $work/files.txt" \
  "SELECT 'logistics_audit/files/' || sha256 || '.xlsx' FROM logistics_audit.import_file
     WHERE status IN ('imported', 'pending_review') ORDER BY 1;" \
  "\\o" >&3

# 4. Uploads (read-only mount), streamed into age; tar lists what it took.
{ tar -C "$data" --index-file="$work/uploads.list" -cvf - . ; echo "$?" > "$work/tar.status"; } \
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
{
  printf '\\set created_at %s\n\\set fingerprint %s\n' "$stamp" "$fingerprint"
  printf '\\set db_sha256 %s\n\\set uploads_sha256 %s\n' "$db_sha256" "$uploads_sha256"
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
  -- Counted here, in the snapshot, not from the list above: that one may still be on its way.
  'stored_files', (
    SELECT count(*) FROM logistics_audit.import_file
    WHERE status IN ('imported', 'pending_review')
  ),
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
# psql has ended (wait above), so the list is complete.
stored=$(grep -c . "$work/files.txt" 2>/dev/null || true)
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
  "$work/toc" "$work/toc.status" "$work/tee.status" "$work/files.txt" "$work/uploads.list"

mv "$work" "$final"
trap '[ -n "$hosts" ] && rm -f "$hosts"' EXIT INT TERM
echo "backup: $stamp db $(wc -c < "$final/db.dump.age") bytes," \
  "uploads $(wc -c < "$final/uploads.tar.age") bytes, stored files ${stored:-0}"

# 6. Only the newest copies stay on the server; the rest live in the external storage.
ls -1d "$root"/2*/ 2>/dev/null | sort | head -n "-$keep" | while read -r old; do
  rm -rf "$old"
  echo "backup: removed local $(basename "$old")"
done

# 7. External storage, write-only credentials: rclone neither lists, nor reads, nor deletes there
#    (--no-check-dest: no HEAD or listing before the upload; --s3-no-head: none after it;
#    --s3-no-head-object and the trailing "/": no HEAD on the destination path itself, which
#    rclone makes to tell a file from a folder - a write-only key gets 403 there, and rclone took
#    the folder for a file: CI 07.12.2026, tools/ci/write_only_s3.sh).
#    Retention is the storage's own lifecycle rule (runbook, Q-30).
if [ -n "$remote" ]; then
  # For SFTP the pinned host key is still in RCLONE_CONFIG_OFFSITE_KNOWN_HOSTS_FILE (step 0).
  rclone copy --no-check-dest --s3-no-check-bucket --s3-no-head --s3-no-head-object \
    "$final" "$remote/$stamp/"
  echo "backup: sent $stamp"
else
  echo "backup: KTS_BACKUP_LOCAL_ONLY=1, the copy stays on this server only" >&2
fi

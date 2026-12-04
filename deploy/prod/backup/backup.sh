#!/bin/sh
# One backup (SECURITY_BASELINE §14, §6.1): the database and the uploads volume, encrypted with
# age, a manifest without secrets, the last copies kept on the server, one sent to the external
# storage. Started by the server's timer (02:00 Europe/Tallinn) through
# `kts-compose.sh run --rm backup`, and by hand before every release with a migration (runbook).
#
# Environment (compose.prod.yml names each one):
#   PGHOST, PGDATABASE, PGUSER=kts_backup, PGPASSWORD - the read-only backup login;
#   KTS_BACKUP_AGE_RECIPIENT - the age public key; the private key is never on the server;
#   KTS_BACKUP_REMOTE        - rclone destination ("remote:bucket/path"); empty: local only;
#   RCLONE_CONFIG_*          - the remote, with write-only credentials (Q-30);
#   KTS_OFFSITE_KNOWN_HOSTS  - for an SFTP remote (Storage Box): its host key, known_hosts lines;
#   KTS_BACKUP_KEEP_LOCAL    - copies kept on the server (default 2: the disk is 50 GB).
#
# Plain text exists only in the work folder of this run, which is removed on every exit. The
# output names files, sizes and counts only.
set -eu
umask 077

recipient=${KTS_BACKUP_AGE_RECIPIENT:-}
if ! printf '%s' "$recipient" | grep -Eq '^age1[0-9a-z]{58}$'; then
  echo "backup: KTS_BACKUP_AGE_RECIPIENT is not an age public key" >&2
  exit 1
fi
keep=${KTS_BACKUP_KEEP_LOCAL:-2}
case $keep in ''|*[!0-9]*|0) echo "backup: KTS_BACKUP_KEEP_LOCAL must be 1 or more" >&2; exit 1;; esac
# An SFTP storage (Storage Box) is reached only with its host key pinned: rclone without a
# known_hosts file accepts any server, and a man in the middle would get the storage password
# (security review of Gate 5, owner 04.12.2026). Checked before anything is dumped.
known_hosts=${KTS_OFFSITE_KNOWN_HOSTS:-}
host_key='^[^ ]+ (ssh-ed25519|ecdsa-sha2-nistp(256|384|521)|rsa-sha2-(256|512)|ssh-rsa) [A-Za-z0-9+/]+=*$'
if [ -n "${KTS_BACKUP_REMOTE:-}" ] && [ "${RCLONE_CONFIG_OFFSITE_TYPE:-}" = sftp ]; then
  if [ -z "$known_hosts" ] || printf '%s
' "$known_hosts" | grep -Evq "$host_key"; then
    echo "backup: KTS_OFFSITE_KNOWN_HOSTS must hold the storage's host key (known_hosts lines)" >&2
    exit 1
  fi
fi

root=/backups
stamp=$(date -u +%Y%m%dT%H%M%SZ)
work="$root/.work-$stamp"
final="$root/$stamp"
mkdir "$work"
trap 'rm -rf "$work"' EXIT INT TERM

# 1. Database: custom format, one consistent snapshot; readable by pg_restore before it is
#    encrypted (after that only the offline key can read it).
pg_dump --format=custom --no-password --file="$work/db.dump"
pg_restore --list "$work/db.dump" > /dev/null

# 2. Uploads (stored files of the modules, read-only mount).
tar -C /srv/kts/data -cf "$work/uploads.tar" .

# 3. Encrypt; the plain files go with the work folder.
age --encrypt --recipient "$recipient" --output "$work/db.dump.age" "$work/db.dump"
age --encrypt --recipient "$recipient" --output "$work/uploads.tar.age" "$work/uploads.tar"
rm -f "$work/db.dump" "$work/uploads.tar"
(cd "$work" && sha256sum db.dump.age uploads.tar.age > SHA256SUMS)

# 4. Manifest without secrets (SECURITY_BASELINE §6.1): when, for which recipient, the schema
#    revision and the key versions that the secrets in this copy are encrypted with: a restore
#    needs exactly these versions from the offline key copies.
fingerprint=$(printf '%s' "$recipient" | sha256sum | cut -c1-16)
psql --no-password --quiet --tuples-only --no-align --set=ON_ERROR_STOP=1 \
  --set=created_at="$stamp" --set=fingerprint="$fingerprint" \
  --set=db_sha256="$(cut -d' ' -f1 "$work/SHA256SUMS" | sed -n 1p)" \
  --set=uploads_sha256="$(cut -d' ' -f1 "$work/SHA256SUMS" | sed -n 2p)" \
  > "$work/manifest.json" <<'SQL'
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
  -- Rows per table, counted just after the dump (not in its snapshot): the restore drill
  -- compares them with the restored database (SECURITY_BASELINE §14, step 3).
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

mv "$work" "$final"
trap - EXIT INT TERM
echo "backup: $stamp db $(wc -c < "$final/db.dump.age") bytes," \
  "uploads $(wc -c < "$final/uploads.tar.age") bytes"

# 5. Only the newest copies stay on the server; the rest live in the external storage.
ls -1d "$root"/2*/ 2>/dev/null | sort | head -n "-$keep" | while read -r old; do
  rm -rf "$old"
  echo "backup: removed local $(basename "$old")"
done

# 6. External storage. Write-only credentials: rclone neither lists nor deletes there; retention
#    is the storage's own lifecycle rule (runbook, Q-30).
if [ -n "${KTS_BACKUP_REMOTE:-}" ]; then
  if [ "${RCLONE_CONFIG_OFFSITE_TYPE:-}" = sftp ]; then
    hosts=$(mktemp)
    trap 'rm -f "$hosts"' EXIT INT TERM
    printf '%s
' "$known_hosts" > "$hosts"
    export RCLONE_CONFIG_OFFSITE_KNOWN_HOSTS_FILE="$hosts"
  fi
  rclone copy --immutable --no-traverse --s3-no-check-bucket "$final" "$KTS_BACKUP_REMOTE/$stamp"
  echo "backup: sent $stamp"
else
  echo "backup: KTS_BACKUP_REMOTE is empty, the copy stays on this server only" >&2
fi

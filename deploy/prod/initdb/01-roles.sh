#!/bin/sh
# Production database roles (SECURITY_BASELINE §9). Runs once, when the data volume is created.
#
#   kts_owner  - owns the database and its schemas; migrations only (the migrate service);
#   kts_app    - NOLOGIN, the rights the application acts with (granted by migration 0002);
#   kts_web    - the application's login (web and worker), a member of kts_app, nothing else;
#   kts_backup - read only, for pg_dump (pg_read_all_data).
#
# The superuser "postgres" may connect only through the container's Unix socket: a TCP login as
# postgres is rejected by pg_hba.conf.
#
# Passwords are hex strings (the runbook generates them with openssl rand -hex 32): they go into
# connection URLs unescaped. They never enter the SQL text through the shell, and never a command
# line (the process list would show them; review of Gate 5): psql reads them from its own
# environment with \getenv and quotes them as literals (:'name' and format(%L)); the heredoc is
# quoted, the shell expands nothing.
set -eu

value=""
for name in KTS_OWNER_DB_PASSWORD KTS_WEB_DB_PASSWORD KTS_BACKUP_DB_PASSWORD; do
  eval "value=\${$name:-}"
  if ! printf '%s' "$value" | grep -Eq '^[0-9a-f]{32,128}$'; then
    echo "01-roles.sh: $name must be 32 to 128 lowercase hex characters" >&2
    exit 1
  fi
done

psql -v ON_ERROR_STOP=1 -v VERBOSITY=terse --username "$POSTGRES_USER" --dbname postgres <<'SQL'
\getenv owner_password KTS_OWNER_DB_PASSWORD
\getenv web_password KTS_WEB_DB_PASSWORD
\getenv backup_password KTS_BACKUP_DB_PASSWORD
SELECT format(
  'CREATE ROLE kts_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD %L',
  :'owner_password'
) \gexec
-- Created here, not by migration 0002 (which skips an existing role), so that kts_owner needs
-- no CREATEROLE.
CREATE ROLE kts_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
SELECT format(
  'CREATE ROLE kts_web LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION IN ROLE kts_app '
  'PASSWORD %L',
  :'web_password'
) \gexec
SELECT format(
  'CREATE ROLE kts_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD %L',
  :'backup_password'
) \gexec
GRANT pg_read_all_data TO kts_backup;

CREATE DATABASE kts OWNER kts_owner;
REVOKE ALL ON DATABASE kts FROM PUBLIC;
GRANT CONNECT ON DATABASE kts TO kts_web, kts_backup;
SQL

# The schema "public" of the new database: no object creation by anyone but its owner.
psql -v ON_ERROR_STOP=1 -v VERBOSITY=terse --username "$POSTGRES_USER" --dbname kts <<'SQL'
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SQL

# No TCP login as the superuser: pg_hba.conf is read top to bottom, the first match wins.
hba="$PGDATA/pg_hba.conf"
{
  echo "# 01-roles.sh: the superuser connects only through the local socket."
  echo "host all postgres all reject"
  cat "$hba"
} > "$hba.new"
mv "$hba.new" "$hba"

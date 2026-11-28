#!/bin/sh
# The application's own database login (SECURITY_BASELINE §9): not the superuser the container
# was created with. kts_web is a member of kts_app, whose rights migration 0002 grants.
#
# The password never goes into the SQL text through the shell: it is a psql variable, quoted as
# a literal by psql (:'app_password') and by format(%L), so a quote or backslash in it is safe.
# The heredoc is quoted: the shell expands nothing inside. Errors are printed tersely.
set -eu
psql -v ON_ERROR_STOP=1 -v VERBOSITY=terse --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set=app_password="$KTS_DEV_APP_DB_PASSWORD" <<'SQL'
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'kts_app') THEN
    CREATE ROLE kts_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
  END IF;
END $$;
SELECT format(
  'CREATE ROLE kts_web LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE IN ROLE kts_app PASSWORD %L',
  :'app_password'
)
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'kts_web') \gexec
SQL

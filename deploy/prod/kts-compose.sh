#!/bin/sh
# docker compose for the production stack: compose.prod.yml with its environment file.
#
#   sudo deploy/prod/kts-compose.sh up -d --build --wait
#   sudo deploy/prod/kts-compose.sh run --rm web python -m app.cli verify-mfa-secrets
#
# The environment file is /etc/kts/platform.env (root, 0600, SECURITY_BASELINE §6), hence sudo.
# KTS_ENV_FILE points elsewhere for the local staging and CI. The project's .env is never read:
# an explicit --env-file replaces it.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
env_file=${KTS_ENV_FILE:-/etc/kts/platform.env}
if [ ! -r "$env_file" ]; then
  echo "kts-compose: cannot read $env_file (run with sudo, or set KTS_ENV_FILE)" >&2
  exit 1
fi
exec docker compose --project-directory "$root" -f "$root/compose.prod.yml" \
  --env-file "$env_file" "$@"

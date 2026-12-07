#!/bin/sh
# Is a folder a whole release of the platform? Everything the server's scripts, its timers, the
# runbook and the four image builds take from it (review of Gate 5): checked by setup.sh before it
# changes SSH, and by release.sh before a release is unpacked into place.
#
#   sh release_check.sh <release folder>
#
# Exit 0: whole; 1: something is missing or a script does not parse (the names are printed).
# The timers run the scripts through /bin/sh, so no execute bit is needed.
set -u
repo=${1:?usage: release_check.sh <release folder>}

scripts="deploy/prod/kts-compose.sh deploy/prod/server/report.sh deploy/prod/server/disk-check.sh
deploy/prod/server/verify.sh deploy/prod/server/scan.sh deploy/prod/server/release.sh
deploy/prod/server/release_check.sh deploy/prod/backup/backup.sh deploy/prod/initdb/01-roles.sh"
# The builds: the Dockerfiles and every source their COPY lines take from the build context, and
# the module each service of compose.prod.yml starts - web, worker, migrate (review of Gate 5)
# (tests/integration/test_deploy_prod.py keeps this list in step with both files).
build="compose.prod.yml Dockerfile requirements.lock app/__init__.py app/main.py app/worker.py
app/cli.py migrations/env.py deploy/prod/backup/Dockerfile deploy/prod/caddy/Dockerfile
deploy/prod/caddy/Caddyfile deploy/prod/postgres/Dockerfile"
folders="app migrations migrations/versions deploy/prod/initdb"
other="deploy/prod/platform.env.example deploy/prod/server/monitor.env.example
deploy/prod/server/systemd/kts-backup.service deploy/prod/server/systemd/kts-backup.timer
deploy/prod/server/systemd/kts-disk.service deploy/prod/server/systemd/kts-disk.timer
deploy/prod/server/systemd/kts-backup-failed.service"

missing=0
for needed in $scripts $build $other; do
  if [ ! -f "$repo/$needed" ]; then
    echo "release: $needed is missing" >&2
    missing=1
  fi
done
for needed in $folders; do
  if [ ! -d "$repo/$needed" ]; then
    echo "release: folder $needed is missing" >&2
    missing=1
  fi
done
# The migrations themselves: without one, migrate has nothing to build the schema from.
if [ -d "$repo/migrations/versions" ] && ! ls "$repo"/migrations/versions/*.py > /dev/null 2>&1; then
  echo "release: migrations/versions holds no migration" >&2
  missing=1
fi
if [ "$missing" -ne 0 ]; then
  echo "release: $repo is not a whole release (git archive of a tag, runbook section 2)" >&2
  exit 1
fi
for script in $scripts; do
  if ! sh -n "$repo/$script"; then
    echo "release: $script does not parse" >&2
    exit 1
  fi
done

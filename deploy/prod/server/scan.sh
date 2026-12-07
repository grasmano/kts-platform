#!/bin/sh
# Trivy on the images built on THIS server for the current release (SECURITY_BASELINE §10, §15
# item 5). CI scans its own builds; the server builds again, and packages of the build day may
# differ, so the images that run are scanned here, after every build and before `up` (review of
# Gate 5). The owner runs it by the runbook:
#
#   sudo sh /opt/kts/platform/deploy/prod/server/scan.sh
#
# The record /var/log/kts/trivy-<release>.txt names each image with its ID and the result:
# PASS - no High or Critical with a fix; FAIL - at least one: do not start this build. Those
# without a fix are listed as well, for the launch gate. verify.sh checks that the images
# present are the ones recorded.
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "scan: run as root (sudo)" >&2
  exit 1
fi
release=$(sed -n 's/^KTS_RELEASE=//p' /etc/kts/platform.env | tail -1)
if ! printf '%s' "$release" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$'; then
  echo "scan: KTS_RELEASE in /etc/kts/platform.env is missing or unusual" >&2
  exit 1
fi
# The same image as CI (.github/workflows/ci.yml); a test keeps the two equal.
TRIVY=aquasec/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb
trivy() {
  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v kts-trivy-cache:/root/.cache \
    "$TRIVY" image --scanners vuln --severity HIGH,CRITICAL --no-progress "$@"
}
install -d -m 0750 -o root -g root /var/log/kts
record="/var/log/kts/trivy-$release.txt"
work=$(mktemp)
trap 'rm -f "$work"' EXIT INT TERM

echo "scanned (UTC): $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$work"
for image in kts-platform kts-caddy kts-postgres kts-backup; do
  echo "image $image:$release $(docker image inspect --format '{{.Id}}' "$image:$release")" >> "$work"
done
result=PASS
for image in kts-platform kts-caddy kts-postgres kts-backup; do
  echo "== $image:$release, High and Critical with a fix" >> "$work"
  trivy --ignore-unfixed --exit-code 1 "$image:$release" >> "$work" 2>&1 || result=FAIL
done
for image in kts-platform kts-caddy kts-postgres kts-backup; do
  echo "== $image:$release, all High and Critical (without a fix: for the launch gate)" >> "$work"
  # --exit-code 0: findings do not fail this pass, so any other exit is the scanner failing, and
  # the list for the launch gate would be missing (review of Gate 5).
  if ! trivy --exit-code 0 "$image:$release" >> "$work" 2>&1; then
    echo "== the scanner failed on $image:$release: the list is incomplete" >> "$work"
    result=FAIL
  fi
done
echo "result: $result" >> "$work"
install -m 0640 -o root -g root "$work" "$record"
echo "scan: $result, record $record"
[ "$result" = PASS ]

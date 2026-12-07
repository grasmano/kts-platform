#!/bin/sh
# Releases on the server, owned by root (review of Gate 5: root's timers must never run a file
# that another user can change). The owner runs it with sudo, by the runbook (D-72):
#
#   sudo sh /opt/kts/platform/deploy/prod/server/release.sh unpack <archive.tar.gz> <tag>
#   sudo sh /opt/kts/platform/deploy/prod/server/release.sh switch <tag>
#
# unpack: the archive made by `git archive` on the administrator's machine goes into
#   /opt/kts/releases/<tag>, owned by root, writable by root only. An existing tag is never
#   overwritten. No Git credentials on the server: it never fetches anything itself.
# switch: /opt/kts/platform points to that release, in one atomic step. The same command rolls
#   back: the previous release folder is still there, unchanged.
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "release: run as root (sudo)" >&2
  exit 1
fi
base=/opt/kts
command=${1:-}
case $command in
  unpack) [ $# -eq 3 ] || { echo "usage: release.sh unpack <archive.tar.gz> <tag>" >&2; exit 1; }
          archive=$2; tag=$3 ;;
  switch) [ $# -eq 2 ] || { echo "usage: release.sh switch <tag>" >&2; exit 1; }
          tag=$2 ;;
  *) echo "usage: release.sh unpack <archive.tar.gz> <tag> | switch <tag>" >&2; exit 1 ;;
esac
if ! printf '%s' "$tag" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$'; then
  echo "release: unusual tag: $tag" >&2
  exit 1
fi
install -d -m 0755 -o root -g root "$base" "$base/releases"
target="$base/releases/$tag"

if [ "$command" = unpack ]; then
  if [ -e "$target" ]; then
    echo "release: $target exists; a release is never overwritten" >&2
    exit 1
  fi
  work=$(mktemp -d "$base/releases/.unpack-XXXXXX")
  trap 'rm -rf "$work"' EXIT INT TERM
  # Owner and modes from root, not from the archive.
  tar -xzf "$archive" -C "$work" --no-same-owner --no-same-permissions
  # Only files and folders (review of Gate 5): root runs files of the release below, and a link
  # would take it outside the tree just made. A release from git archive has none.
  others=$(find "$work" ! -type f ! -type d -print | head -5)
  if [ -n "$others" ]; then
    echo "release: $archive holds more than files and folders; first others:" >&2
    echo "$others" >&2
    exit 1
  fi
  chown -R root:root "$work"
  chmod -R go-w "$work"
  chmod 0755 "$work"
  # The release checks itself with its own list: what it needs, it knows (review of Gate 5).
  # Root runs that file only now, when nobody else can have written to it.
  if [ ! -f "$work/deploy/prod/server/release_check.sh" ] \
    || ! sh "$work/deploy/prod/server/release_check.sh" "$work"; then
    echo "release: $archive is not a whole release of the platform (git archive of a tag)" >&2
    exit 1
  fi
  mv "$work" "$target"
  trap - EXIT INT TERM
  echo "release: unpacked $tag into $target"
  exit 0
fi

if [ ! -f "$target/deploy/prod/kts-compose.sh" ]; then
  echo "release: $target is not an unpacked release" >&2
  exit 1
fi
ln -sfn "releases/$tag" "$base/platform.next"
mv -T "$base/platform.next" "$base/platform"
echo "release: $base/platform -> releases/$tag"

#!/bin/sh
# Disk usage of / against the limit in /etc/kts/monitor.env; reports ok or fail.
set -u
. /etc/kts/monitor.env
limit=${KTS_MONITOR_DISK_LIMIT:-80}
used=$(df --output=pcent / | tail -1 | tr -dc '0-9')
here=$(cd "$(dirname "$0")" && pwd)
if [ "$used" -ge "$limit" ]; then
  echo "disk: / is ${used}% full (limit ${limit}%)"
  sh "$here/report.sh" DISK fail
  exit 1
fi
echo "disk: / is ${used}% full"
sh "$here/report.sh" DISK ok

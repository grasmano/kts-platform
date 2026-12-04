#!/bin/sh
# Report one result to the monitoring service (Q-31): report.sh <BACKUP|DISK> <ok|fail>.
# The URLs come from /etc/kts/monitor.env; an empty URL sends nothing. Never fails the caller.
set -u
. /etc/kts/monitor.env
what=$1
result=$2
case $result in
  ok) eval "url=\${KTS_MONITOR_${what}_OK_URL:-}" ;;
  fail) eval "url=\${KTS_MONITOR_${what}_FAIL_URL:-}" ;;
  *) exit 0 ;;
esac
if [ -n "$url" ]; then
  curl -fsS -m 10 --retry 3 -o /dev/null "$url" || echo "report: $what $result not delivered" >&2
fi
exit 0

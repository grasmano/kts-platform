#!/bin/sh
# Report one result to the monitoring service (Q-31): report.sh <BACKUP|DISK> <ok|fail>.
# The URLs come from /etc/kts/monitor.env; an empty URL sends nothing. Never fails the caller.
set -u
. /etc/kts/monitor.env
what=$1
result=$2
case $what in BACKUP|DISK) ;; *) exit 0 ;; esac
case $result in
  ok) eval "url=\${KTS_MONITOR_${what}_OK_URL:-}" ;;
  fail) eval "url=\${KTS_MONITOR_${what}_FAIL_URL:-}" ;;
  *) exit 0 ;;
esac
# The URL may carry the monitoring service's token: it goes to curl on its standard input
# (printf is built into the shell), never on a command line that the process list shows (review
# of Gate 5).
if [ -n "$url" ]; then
  printf 'url = "%s"\n' "$url" | curl -fsS -m 10 --retry 3 -o /dev/null --config - \
    || echo "report: $what $result not delivered" >&2
fi
exit 0

#!/usr/bin/env bash
set -euo pipefail

if ! command -v timedatectl >/dev/null 2>&1; then
    echo "ERROR: timedatectl is not available on this system." >&2
    exit 2
fi

sync_state="$(timedatectl show --property=NTPSynchronized --value 2>/dev/null || true)"

echo "=== System clock status ==="
timedatectl status

echo
echo "=== NTP synchronization details ==="
if timedatectl timesync-status; then
    :
else
    echo "WARNING: detailed NTP status is unavailable." >&2
fi

echo
if [[ "${sync_state,,}" == "yes" ]]; then
    echo "OK: system clock is synchronized."
    exit 0
fi

echo "WARNING: system clock is not currently confirmed as NTP-synchronized." >&2
exit 1

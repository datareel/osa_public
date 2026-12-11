#!/bin/bash
# osa_early_close.sh - US market early closes (half days) for cron lines (python/osa_sip/osa_sip/market_calendar.py:
# the built-in NYSE list merged with "early_closes" in the SIP manager's config.json, the same list the managers use).
#
#   osa_early_close.sh early [YYYY-MM-DD]    exit 0 when the day (default today, US Eastern) closes early, else 1;
#                                            an error = 1 (an early-close twin cron line then does not run)
#   osa_early_close.sh normal [YYYY-MM-DD]   exit 0 when the day closes at 16:00, else 1; an error = 0 (the normal
#                                            cron line still runs)
#   osa_early_close.sh show [YYYY-MM-DD]     print the day's close and after-hours end, e.g. "2026-11-27 13:00 17:00"
#   osa_early_close.sh no-switch [YYYY-MM-DD] print the day's no-switch windows as HHMM-HHMM (they move with an
#                                            early close; automate/osa_steps/_lib.sh), e.g. "0350-0415 0925-0935
#                                            1250-1305 1645-1705" on a 13:00 close (osa_prod: osa_calendar no-switch)
#   osa_early_close.sh list                  print the early close list
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${OSA_PUBLIC_REPO:-$(dirname "$HERE")}"
PY="${OSA_PYTHON:-python3}"
cmd="${1:-show}"
day="${2:-$(TZ=America/New_York date +%F)}"

ask() {
  PYTHONPATH="$REPO/python/osa_sip" "$PY" - "$@" <<'PYEOF'
import sys
try:
    from osa_sip import market_calendar as mc
    cmd, day = sys.argv[1], sys.argv[2]
    table = mc.early_closes_from()
except Exception as error:                  # noqa: BLE001 - exit 3: neither yes nor no
    print(f"osa_early_close.sh: {error}", file=sys.stderr)
    sys.exit(3)
if cmd == 'no-switch':
    print(' '.join(a.replace(':', '') + '-' + b.replace(':', '') for a, b in mc.no_switch_windows(day, table)))
    sys.exit(0)
if cmd == 'list':
    for d in sorted(table):
        print(d, f"{table[d] // 60:02d}:{table[d] % 60:02d}")
    sys.exit(0)
c, e = mc.close_minute(day, table), mc.extended_end_minute(day, table)
if cmd == 'show':
    print(day, f"{c // 60:02d}:{c % 60:02d}", f"{e // 60:02d}:{e % 60:02d}")
    sys.exit(0)
print('early' if c != mc.REGULAR_CLOSE else 'normal')
PYEOF
}

case "$cmd" in
  early)  [ "$(ask kind "$day" 2>/dev/null)" = early ] ;;          # unknown: not early (the twin does not run)
  normal) [ "$(ask kind "$day" 2>/dev/null)" != early ] ;;         # unknown: normal (the 16:00 line still runs)
  show|list|no-switch) ask "$cmd" "$day" ;;
  *) echo "usage: osa_early_close.sh early|normal|show|no-switch [YYYY-MM-DD] | list" >&2; exit 2 ;;
esac

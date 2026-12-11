#!/bin/bash
#
# manual_flatten - one-off PAPER sell of positions carried overnight (cpp/bin/osa_trader manual-flatten, the C++ port of
# osa_public's automate/osa_manual_flatten.py): cancels the stale flatten orders, sells at bid - 3% (session ALL),
# re-prices twice at bid - 5%, reports by email + push.
# STEP_ABOUT=one-off paper flatten of carried positions (paper only; the owner's go)
# STEP_LATE_OK=10
# STEP_TIMEOUT=900
#
#   manual_flatten.sh [--dry-run] --day YYYY-MM-DD --stale-prefix osaYYMMDD TICKER:SHARES ...
# The step places the orders (osa_trader manual-flatten --place) unless --dry-run; the tool on its own is a dry run
# unless --place. The Webull paper keys come from the EPDB (osa_keys.sh webull, through osa_trader.sh) in this step's
# shell only. Refused while osa_update.sh has cron paused.
# Exit: osa_trader manual-flatten's (0 all sold, 1 unsold / error, 2 no bid, 3 node gate or core check refused, 64 usage).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

source "$(dirname "$0")/_lib.sh"
ARGS=()
for a in "$@"; do
    case "${a}" in
        --dry-run) DRY_RUN=1; ARGS+=(--dry-run) ;;
        --place) ;;                                   # the step decides (placing unless --dry-run)
        *live*|*LIVE*) echo "REFUSED - ${a}: paper only"; exit 64 ;;
        *) ARGS+=("${a}") ;;
    esac
done
[ ${#ARGS[@]} -eq 0 ] && { sed -n '2,/^# Exit:/s/^# \{0,1\}//p' "$0"; exit 64; }
if [ -f "${OSAvar}/osa_update/paused" ]; then
    say "REFUSED - osa_update.sh has cron paused (an update is in progress): finish it first (osa_update.sh status)"
    exit 2
fi
[ ${DRY_RUN} -eq 0 ] && ARGS+=(--place)
say "manual_flatten: ${ARGS[*]}"
"${TRADER}" manual-flatten "${ARGS[@]}"
RC=$?
say "manual_flatten: exit ${RC}"
exit ${RC}

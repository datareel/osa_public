#!/bin/bash
#
# manual_flatten - one-off PAPER sell of positions carried overnight (automate/osa_manual_flatten.py): cancels the
# stale flatten orders, sells at bid - 3% (session ALL), re-prices twice at bid - 5%, reports by email + push.
# STEP_ABOUT=one-off paper flatten of carried positions (paper only; the owner's go)
# STEP_LATE_OK=10
# STEP_TIMEOUT=900
#
#   manual_flatten.sh [--dry-run] --day YYYY-MM-DD --stale-prefix osaYYMMDD TICKER:SHARES ...
# The step places the orders (osa_manual_flatten.py --place) unless --dry-run; the tool on its own is a dry run
# unless --place (as PROD's step and osa_trader manual-flatten).
# The Webull paper keys come from the EPDB (osa_keys.sh webull) in this step's shell only.
# Exit: osa_manual_flatten.py's (0 all sold, 1 unsold / error, 2 no bid, 3 node gate refused, 64 usage); 3 also when
# flags/writers/trading does not name this repo (osa_data_flags.sh osa_dev_trading_gate).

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
[ ${DRY_RUN} -eq 0 ] && ARGS+=(--place)
say "manual_flatten: ${ARGS[*]}"
# the data flags (osa_data_flags.sh): the tool writes the main root's trading/ folder (its log, even a dry run) and
# acts on the production paper account, so it runs only when flags/writers/trading lets this repo, and loads the
# Webull keys only when that flag names it (refused = exit 3, as the node gate)
source "${OSA_PUBLIC_REPO}/automate/osa_data_flags.sh"
if ! osa_dev_trading_gate osa_manual_flatten 0 || [ "${OSA_DEV_WEBULL_KEYS}" != "1" ]; then
    say "manual_flatten refused: flags/writers/trading does not let this repo trade the production account"
    exit 3
fi
source "${OSA_PUBLIC_REPO}/automate/osa_keys.sh" webull > /dev/null
env -u DISPLAY -u WAYLAND_DISPLAY ${OSA_PYTHON:-python3} "${OSA_PUBLIC_REPO}/automate/osa_manual_flatten.py" "${ARGS[@]}"
RC=$?
say "manual_flatten rc ${RC}"
exit ${RC}

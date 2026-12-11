#!/bin/bash
# The nightly core scoreboard (cpp/bin/osa_core_scoreboard): every core's trades side by side, by market state
# (drawdown + trend from var/market_regime/regime.json), time of day and book, with a recommend-only promote line
# (the owner 11/23: "everyday we can see how other strategies do [and] make the right adjustments to the PROD core").
# Reads the ledgers only; writes $OSA_DATA/var/osa_core_scoreboard (trades.csv, scoreboard.json / .html,
# history.jsonl) and sends the one-line summary to Pushover at normal priority (OSA_SCOREBOARD_PUSH=0: no push).
#   osa_core_scoreboard.sh [osa_core_scoreboard options]
# Cron (after the 20:25 regime refresh): 35 20 * * mon-fri  automate/osa_core_scoreboard.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=${OSA_REPO:-$(cd "$(dirname "$0")/.." && pwd)}
DATA=${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}
OUT=$(timeout 300 nice -n 10 "${REPO}/cpp/bin/osa_core_scoreboard" --data "${DATA}" --summary "$@") || {
    echo "$(date '+%F %T') ERROR osa_core_scoreboard failed"; exit 1; }
echo "$(date '+%F %T') ${OUT}"
if [ "${OSA_SCOREBOARD_PUSH:-1}" != 0 ] && [ -n "${OUT}" ]; then
    printf '%s\n' "${OUT}" | OSA_ALERT_PUSH_PRIORITY=0 "${REPO}/automate/osa_alert_push.sh" || true
fi
exit 0

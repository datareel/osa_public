#!/bin/bash
#
# osa_sip_journal.sh - the trading journal's scorer (cpp/bin/osa_journal): every refusal of every account with what the
# stock did afterwards, the scorecard of the trader's rules, the session list picks no trader took, and the day's loss
# review ($OSA_DATA/journal/losses/<day>.jsonl / .md). Writes $OSAvar/osa_monitor/journal and publishes the changed
# results to $OSA_DATA/db/journal (the cockpit reads them). Internal only, never uploaded.
#   osa_sip_journal.sh [--from DAY] [--to DAY] [--data DIR] [--out DIR] [--publish-to DIR] [--no-publish] [--loop N]
#   osa_sip_journal.sh loss-review [--day DAY] [--force] [--data DIR] [--cache DIR]      the loss review alone
# Cron every 5 minutes 4-23 (one at a time: a flock; a second start exits 0). Exit 0, 64 bad options.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
case "$1" in
    -h|--help) sed -n '2,/^# Cron/s/^# \{0,1\}//p' "$0"; exit 0 ;;
esac
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
# the data flags (osa_data_flags.sh): who writes journal
source ${OSA_REPO}/automate/osa_data_flags.sh
osa_data_gate osa_sip_journal write journal || exit 0
export OSA_DATA=${OSAdata}
export OSAvar OSAetc OSAproc OSAlogs
source ${OSA_REPO}/automate/osa_market_keys.sh            # the Alpaca market data key (minute bars)
LOCK=${OSAvar}/osa_sip_journal.lock
mkdir -p ${OSAvar}
exec 9> ${LOCK}
if ! flock -n 9; then
    echo "The journal scorer is already running"
    exit 0
fi
LOGFILE=${OSAlogs}/osa_sip_journal_$(date +%Y%m%d).log
echo "$(date +"%m/%d/%Y %I:%M:%S %p %Z") journal scorer $*" >> ${LOGFILE}
# the trade driver scorecard the journal shows (osa_core_scoreboard: drivers.jsonl), fresh every run; no Pushover here
if [ $# -eq 0 ] && [ -x ${OSA_REPO}/cpp/bin/osa_core_scoreboard ]; then
    timeout 120 nice -n 10 ${OSA_REPO}/cpp/bin/osa_core_scoreboard --data ${OSA_DATA} >> ${LOGFILE} 2>&1 || true
fi
${OSA_REPO}/cpp/bin/osa_journal "$@" 2>&1 | tee -a ${LOGFILE}
exit ${PIPESTATUS[0]}

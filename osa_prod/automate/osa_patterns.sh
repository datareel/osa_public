#!/bin/bash
#
# osa_patterns.sh - the nightly pattern database collect, 20:25 Mon-Fri (cpp/bin/osa_patterns_collect, the C++ twin of
# osa_public's `osa_patterns.py collect`): the day's tickers (archived SIP lists and gainers scans), our own 1 minute
# candles, session candles, detections on 1m / 5m / daily bars, labels, the baseline and the Finviz Elite daily pattern
# screens into $OSAdata/patterns. With no options it collects today with --finviz; any options go to the program:
#   osa_patterns.sh                                             # today (the nightly run)
#   osa_patterns.sh --from 2026-11-16 --to 2026-11-18           # back-fill (keys are written once)
#   osa_patterns.sh study --fit 2026-10-19:2026-11-15 --test 2026-11-16:2026-11-19   # the walk-forward study (20:55):
#        cpp/bin/osa_pattern_study writes patterns/edges.json + edge_patterns.json (the traders read them)
#   osa_patterns.sh catalog | show --day D [--ticker T] [--pattern P] [--tf TF] [--limit N] [--json]
#                   | signal --ticker T --day D [--at HH:MM] [--tf 1m|5m] [--bars N]
#        the operator commands (cpp/bin/osa_patterns_tool; osa_public osa_patterns.py catalog / show / signal):
#        catalog writes the definitions into patterns/catalog.jsonl, show and signal only read
# Reads only market data; never places or changes an order.
# Cron: 25 20 * * mon,tue,wed,thu,fri ${DRTRADE_GATE:-~/git/osa_prod/automate/drtrade_node_gate.sh} osa_patterns.sh || exit 0; .../osa_prod/automate/osa_patterns.sh &> $OSAlogs/osa_patterns_cron.log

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
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
# the data flags (osa_data_flags.sh): the bars and Finviz screens are a primary download; the job writes patterns/
source ${OSA_REPO}/automate/osa_data_flags.sh
if [ "$1" = "show" ] || [ "$1" = "signal" ]; then
    :                                                                  # read only: no gate
elif [ "$1" = "catalog" ]; then
    osa_data_gate osa_patterns write patterns || exit 0
elif [ "$1" = "study" ]; then
    osa_data_gate osa_pattern_study write patterns || exit 0          # the study downloads nothing
else
    osa_data_gate osa_patterns download || exit 0
    osa_data_gate osa_patterns write patterns || exit 0
fi
export OSA_DATA=${OSAdata}
unset OSA_CORE OSA_CORE_MAIN_DATA
case "$1" in      # the operator commands: their output only, no log
    catalog|show|signal) exec ${OSA_REPO}/cpp/bin/osa_patterns_tool "$@" ;;
esac
mkdir -p ${OSAlogs}
source ${OSA_REPO}/automate/osa_market_keys.sh 2> /dev/null      # the Alpaca market data key (environment only)
[ -z "${FINVIZ_AUTH_TOKEN}" ] && source ${OSA_REPO}/automate/osa_keys.sh finviz   # the Finviz Elite token (secrets database)

LOGFILE=${OSAlogs}/osa_patterns_$(date +%Y%m%d_%H%M%S).log
START=$(date +%s)
echo "Starting OSA patterns (C++) at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
PROG=osa_patterns_collect
if [ $# -eq 0 ]; then
    set -- --from $(date +%F) --finviz
elif [ "$1" = "study" ]; then
    PROG=osa_pattern_study
    shift
fi
nice -n 10 ${OSA_REPO}/cpp/bin/${PROG} "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
if [ ${RC} -ne 0 ]; then
    echo "WARNING - ${PROG} exit code ${RC}" | tee -a ${LOGFILE}
fi
echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"), run time $(( $(date +%s) - START ))s" | tee -a ${LOGFILE}
exit ${RC}

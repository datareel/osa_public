#!/bin/bash
#
# osa_analogs.sh: the setup analogs, "the past setups most like this one, and how they ended", from the pattern
# database's own 1 minute candles (cpp/bin/osa_analogs, cpp/osa_analogs/README.md; the C++ version of osa_public's
# python/osa_sip/osa_analogs.py, docs/automation/osa_analogs.md there). Options go to cpp/bin/osa_analogs:
#   osa_analogs.sh build --from 2026-10-19 --to 2026-11-09     # the corpus (one file a day, var/osa_analogs)
#   osa_analogs.sh study --fit 2026-10-19 --test 2026-10-29 --to 2026-11-09
#   osa_analogs.sh query --ticker AMTX --day 2026-11-09 --at 09:45
#   osa_analogs.sh status
# With no options: build yesterday and today (after 20:00 ET), the nightly step once it is wanted. No cron line.
#
# Reads only local files; no keys, no data fetch; never places or changes an order. Runs at nice 10.
# Exit codes: the program's (0 done, 1 nothing to do or no data, 2 bad options).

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
    -h|--help) sed -n '2,/^# Exit codes/s/^# \{0,1\}//p' "$0"; exit 0 ;;
esac
_keep_data=${OSAdata:-${OSA_DATA}}
_keep_logs=${OSAlogs}
if [ -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
fi
if [ -n "${_keep_data}" ]; then          # a data root given by the caller (a core, a test) wins
    export OSAdata=${_keep_data}
fi
export OSA_DATA=${OSAdata:-${HOME}/osa_data}
OSAlogs=${_keep_logs:-${OSA_DATA}/logs}    # the logs follow the data root (a test never logs into the live one)
BIN=${OSA_ANALOGS_BIN:-${OSA_REPO}/cpp/bin/osa_analogs}
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (make -C cpp/build osa_analogs)"
    exit 1
fi

mkdir -p ${OSAlogs}
STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_analogs_${STAMP}.log
START=$(date +%s)
echo "Starting OSA analogs at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}

if [ $# -eq 0 ]; then
    set -- build --from $(date -d yesterday +%F) --to $(date +%F)
fi
nice -n 10 ${BIN} "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
if [ ${RC} -ne 0 ]; then
    echo "WARNING - osa_analogs exit code ${RC}" | tee -a ${LOGFILE}
fi
echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"), run time $(( $(date +%s) - START ))s" | tee -a ${LOGFILE}
exit ${RC}

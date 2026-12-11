#!/bin/bash
#
# OSA setup analogs prototype (python/osa_sip/osa_analogs.py, docs/automation/osa_analogs.md): "the past setups
# most like this one, and how they ended", from the pattern database's own 1 minute candles. Options go to
# osa_analogs.py:
#   osa_analogs.sh build --from 2026-10-19 --to 2026-11-09     # the corpus (one file a day, var/osa_analogs)
#   osa_analogs.sh study --fit 2026-10-19 --test 2026-10-29 --to 2026-11-09
#   osa_analogs.sh query --ticker AMTX --day 2026-11-09 --at 09:45
#   osa_analogs.sh status
# With no options: build yesterday and today (after 20:00 ET), the nightly step once it is wanted. No cron line.
#
# Reads only local files; no keys, no data fetch; never places or changes an order. Runs at nice 10.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}

mkdir -p ${OSAlogs}
STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_analogs_${STAMP}.log
START=$(date +%s)
echo "Starting OSA analogs at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}

if [ $# -eq 0 ]; then
    set -- build --from $(date -d yesterday +%F) --to $(date +%F)
fi
nice -n 10 ${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME:-${OSA_PUBLIC_REPO}/python}/osa_sip/osa_analogs.py "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
if [ ${RC} -ne 0 ]; then
    echo "WARNING - osa_analogs.py exit code ${RC}" | tee -a ${LOGFILE}
fi
echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"), run time $(( $(date +%s) - START ))s" | tee -a ${LOGFILE}
exit ${RC}

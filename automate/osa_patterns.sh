#!/bin/bash
#
# OSA patterns: the candlestick / chart / day trade setup pattern database (python/osa_sip/osa_patterns.py,
# docs/automation/osa_patterns.md). Any options go to osa_patterns.py; with none it collects today (after
# 20:00 ET the day's labels and baseline are written too) and imports the Finviz Elite daily screens:
#   osa_patterns.sh                                           # today (the nightly run)
#   osa_patterns.sh collect --from 2026-10-19 --to 2026-10-30 # back-fill
#   osa_patterns.sh study --fit 2026-10-19:2026-10-28 --test 2026-10-29:2026-11-02
# Proposed cron line (commented in osa_models_prod2.crontab until the go-live thread installs it):
# 25 20 * * mon,tue,wed,thu,fri ${HOME}/git/osa_public/automate/osa_patterns.sh &> /dev/null
#
# The data flags gate it as in osa_prod (osa_data_flags.sh): show / signal read only; catalog and study need the
# patterns writer flag; a collect also needs the primary download flag (a "not run" INFO line and exit 0 otherwise).
# Reads only market data; never places or changes an order.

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
# the data flags (osa_data_flags.sh; the same gate as osa_prod's osa_patterns.sh): the bars and Finviz screens are a
# primary download; the job writes patterns/
source ${OSA_PUBLIC_REPO}/automate/osa_data_flags.sh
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
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh 2> /dev/null    # the Alpaca market data key
# The Finviz Elite token from the encrypted secrets database (automate/osa_keys.sh; no plain-text file)
[ -z "${FINVIZ_AUTH_TOKEN}" ] && source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh finviz

mkdir -p ${OSAlogs}
STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_patterns_${STAMP}.log
START=$(date +%s)
echo "Starting OSA patterns at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}

if [ $# -eq 0 ]; then
    set -- collect --from $(date +%F) --finviz
fi
${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME:-${OSA_PUBLIC_REPO}/python}/osa_sip/osa_patterns.py "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
if [ ${RC} -ne 0 ]; then
    echo "WARNING - osa_patterns.py exit code ${RC}" | tee -a ${LOGFILE}
fi
echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"), run time $(( $(date +%s) - START ))s" | tee -a ${LOGFILE}
exit ${RC}

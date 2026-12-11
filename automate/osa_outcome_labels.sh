#!/bin/bash
#
# osa_outcome_labels.sh: the outcome labels of the session gainers and losers (python/osa_sip/osa_sip/outcome_labels.py):
# what each listed stock did in its next session (max up / down, close to close, +3 % before -5 %), into
# $OSA_DATA/screeners/sip/labels/<day>.jsonl for the bounce and runner studies. Options go to the module (default:
# the last 3 days, labelling only what is new and finished). Cron 20:12 mon-fri (osa_models_prod2.crontab).
#
# Reads market data only; never places or changes an order.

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
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh 2> /dev/null    # the Alpaca market data key
mkdir -p ${OSAlogs}
LOGFILE=${OSAlogs}/osa_outcome_labels_$(date +%Y%m%d_%H%M%S).log
cd ${OSA_PUBLIC_REPO}/python/osa_sip || exit 1
PYTHONPATH=${OSA_PUBLIC_REPO}/python/osa_sip:${OSA_PUBLIC_REPO}/python/osa_news python3 -m osa_sip.outcome_labels "$@" \
    2>&1 | tee ${LOGFILE}
exit ${PIPESTATUS[0]}

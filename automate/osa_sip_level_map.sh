#!/bin/bash
#
# The bot toolkit level map (python/osa_sip/osa_sip/bots/levels.py; SHADOW ONLY, no orders): per premium name and
# selected 3x ETF the prior-day high / low / close, the pre-market high / low (the 09:20 run), round numbers, the
# largest call / put open interest strikes (Yahoo's chains, Alpaca's OPRA snapshots by volume as the fallback), the
# 5 minute and daily ATR and the typical sweep depth per level type over the last 5 sessions
# -> ${OSA_DATA}/var/osa_sip_run_cpp/level_map.json, which the SIP trader's bot_toolkit 'shadow' reads.
# Refuses a fetch in market hours (09:30-16:00 ET). Options go to `python -m osa_sip.bots.levels build`
# (--day YYYY-MM-DD, --lookback N, --no-options, --out DIR).
#
# Cron (osa_models_prod2.crontab): 45 20 * * mon-fri (after the 20:30 ETF list and the 20:35 premium list) for the
# next session, and 20 9 * * mon-fri for today's pre-market levels.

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
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (environment only)

STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_level_map_${STAMP}.log
cd ${OSA_PYTHON_HOME}/osa_sip || exit 1
nice -n 10 ${OSA_PYTHON:-python3} -m osa_sip.bots.levels build --data "${OSA_DATA}" "$@" 2>&1 | tee ${LOGFILE}
exit ${PIPESTATUS[0]}

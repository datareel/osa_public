#!/bin/bash
#
# osa_sip_level_map.sh - the bot toolkit's level map in C++ (cpp/bin/osa_sip_level_map build): the obvious levels per
# premium name and selected 3x ETF for the next session -> $OSA_DATA/var/osa_sip_run_cpp/level_map.json (shadow only).
# Cron: 20:45 (the next session) and 09:20 (today's pre-market levels). Options go to the program (--day, --lookback,
# --no-options, --out). It refuses to fetch 09:30-16:00 ET.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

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
export OSA_DATA=${OSAdata}
source ${OSA_REPO}/automate/osa_market_keys.sh          # the Alpaca market data key (environment only)
BIN=${OSA_REPO}/cpp/bin/osa_sip_level_map
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_sip_level_map)"
    exit 1
fi
STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_level_map_${STAMP}.log
nice -n 10 "${BIN}" build --data "${OSA_DATA}" "$@" 2>&1 | tee ${LOGFILE}
exit ${PIPESTATUS[0]}

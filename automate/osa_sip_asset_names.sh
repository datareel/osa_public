#!/bin/bash
#
# The trader's ETF guard name cache (python/osa_sip/osa_sip/asset_names.py): every active US equity / ETF of Alpaca's
# assets endpoint (GET /v2/assets?status=active&asset_class=us_equity, trading API) -> ${OSA_DATA}/var/osa_sip_run_cpp/
# asset_names.json, {TICKER: name}. etf_policy.trader_exclusion names a ticker from it when the row has no Company and
# the Finviz profile table lacks it (11/05: BEZ, a 2x fund, bought on a candle row with no name); a ticker with no name
# from any source is refused on the slot / news / candle / pick paths (trade setting etf_unnamed_refuse).
# Keys: the EPDB only (osa_market_keys.sh -> osa_keys.sh news: APCA_API_KEY_ID / APCA_API_SECRET_KEY, environment only);
# Alpaca unreachable = the paper API with a core's own paper pair, then the SIP gainers' asset day cache merged over
# the old file. A short answer (< 5,000 names) never replaces the file. Options go to `python -m osa_sip.asset_names
# refresh` (e.g. --data DIR, --out DIR).
#
# Cron (osa_models_prod2.crontab): 40 20 * * mon-fri, after the 20:30 ETF list and the 20:35 premium list.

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
# the data flags (osa_data_flags.sh, design rule 11/18): who downloads the primary data
source "$(dirname "${BASH_SOURCE[0]}")/osa_data_flags.sh"       # osa_public's own copy: this repo is "osa_public"
osa_data_gate osa_sip_asset_names download || exit 0
export OSA_DATA=${OSAdata}
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca key (environment only)

STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_asset_names_${STAMP}.log
mkdir -p "${OSAlogs}"

# Python only (11/23/2026: osa_public is Python; the C++ twin and its switch are osa_prod's)

cd ${OSA_PYTHON_HOME}/osa_sip || exit 1
${OSA_PYTHON:-python3} -m osa_sip.asset_names refresh --data "${OSA_DATA}" "$@" 2>&1 | tee -a ${LOGFILE}
exit ${PIPESTATUS[0]}

#!/bin/bash
# The multi-day bounce prospects (cpp/bin/osa_bounce_list; the owner 11/24): premium stocks after losing days, carried
# until they bounce or break down, handed off to the TAM / FAM models (profiles/<user>/watchlists/bounce.txt) and, in the
# morning, to the SIP as hot picks for the regular session (the trader buys them only on a confirmed turn).
#   osa_bounce_list.sh refresh        nightly, after the premium list (var/osa_bounce/prospects.json / .csv)
#   osa_bounce_list.sh picks [--top N] the morning hand-off to the SIP picks (default top 3)
# Cron: 45 20 * * mon-fri  osa_bounce_list.sh refresh     05 9 * * mon-fri  osa_bounce_list.sh picks

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

export TZ=${TZ:-America/New_York}
REPO=${OSA_REPO:-$(cd "$(dirname "$0")/.." && pwd)}
source ${REPO}/bash/env/set_vars.sh > /dev/null 2>&1
DATA=${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}
source ${REPO}/automate/osa_market_keys.sh            # the Alpaca market data key (environment only)
set -u
CMD=${1:-refresh}; shift || true
case "${CMD}" in
    refresh) timeout 600 nice -n 10 ${REPO}/cpp/bin/osa_bounce_list refresh --data "${DATA}" --osa-fetch ${REPO}/cpp/bin/osa_fetch "$@" ;;
    picks)   OSA_DATA="${DATA}" timeout 120 ${REPO}/cpp/bin/osa_bounce_list picks --data "${DATA}" --picks ${REPO}/cpp/bin/osa_sip_picks "$@" ;;
    *) echo "usage: osa_bounce_list.sh refresh | picks [--top N]"; exit 64 ;;
esac

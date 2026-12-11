#!/bin/bash
# The nightly shared market regime (S&P 500 drawdown state) in C++: cpp/bin/osa_market_regime refresh (SPY's 2 year
# daily bars through osa_fetch) written to $OSA_DATA/var/market_regime/regime.json (temp file + rename). The trader
# (osa_trader/regime.h) and the SIP run (for-run, live price during the day) read it. It replaced osa_public's
# market_regime.py nightly run (osa_prod has no Python fallback; review 11/20: nothing in osa_prod refreshed the
# file, its sma50/sma200 dated from 11/07). A refresh that fails or looks wrong leaves the old file and exits 1.
#   osa_market_regime.sh [--dry-run]     (--dry-run: print the new record, write nothing)
#   osa_market_regime.sh show            the regime now (one line, then regime.json with today's config; exit 1: none)
# Cron (after the 20:00 SIP run): 25 20 * * mon-fri  . automate/osa_keys.sh; automate/osa_market_regime.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=${OSA_REPO:-$(cd "$(dirname "$0")/.." && pwd)}
DATA=${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}
if [ "${1:-}" == "show" ]; then exec "${REPO}/cpp/bin/osa_market_regime" show --data "${DATA}"; fi
DRY=0; [ "${1:-}" == "--dry-run" ] && DRY=1
DIR=${DATA}/var/market_regime
ERR=$(mktemp); trap 'rm -f "${ERR}"' EXIT
# stderr apart from the JSON (review round 3: a "config refused" note on stderr made every refresh fail the check)
OUT=$(timeout 300 "${REPO}/cpp/bin/osa_market_regime" refresh --data "${DATA}" --osa-fetch "${REPO}/cpp/bin/osa_fetch" 2> "${ERR}") || {
    echo "$(date '+%F %T') ERROR osa_market_regime refresh failed: $(head -c 300 "${ERR}")"; exit 1; }
[ -s "${ERR}" ] && echo "$(date '+%F %T') note: $(head -c 300 "${ERR}")"
# a sane, fresh record: a state, a symbol, at least 200 sessions (the 200 day average) and a last bar from the last
# 5 days (cached or stale bars are refused)
OLDEST=$(date -d '5 days ago' +%F)
if ! jq -e --arg oldest "${OLDEST}" '(.state | type == "string") and (.symbol | type == "string") and (.sessions >= 200) and (.last_close > 0) and (.last_date >= $oldest)' <<< "${OUT}" > /dev/null 2>&1; then
    echo "$(date '+%F %T') ERROR the refresh looks wrong, regime.json kept: ${OUT:0:300}"; exit 1
fi
TEXT=$(jq -S --indent 1 . <<< "${OUT}")
if [ ${DRY} -eq 1 ]; then printf '%s\n' "${TEXT}"; exit 0; fi
mkdir -p "${DIR}"
printf '%s\n' "${TEXT}" > "${DIR}/regime.json.tmp" && mv "${DIR}/regime.json.tmp" "${DIR}/regime.json" || {
    echo "$(date '+%F %T') ERROR regime.json not written"; exit 1; }
echo "$(date '+%F %T') regime $(jq -r '"\(.state) drawdown \(.drawdown_pct)% sma50 \(.sma50) sma200 \(.sma200) last \(.last_date)"' <<< "${OUT}")"

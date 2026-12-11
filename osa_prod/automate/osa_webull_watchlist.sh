#!/bin/bash
#
# osa_webull_watchlist.sh - push a SIP core's current picks to the Webull watchlist its etc/webull_watchlist.json names
# (python/osa_webull_watchlist/watchlist.py; the core's SIP manager runs it after each of the core's list runs), and
# with etc/options_flow.on the option-chain read of the picks (python/osa_options/options_flow.py).
#
#   osa_webull_watchlist.sh [--core NAME] [--dry-run]       (NAME: a dev core; none / main = production)
#
# The Webull live app key is loaded here (automate/osa_keys.sh webull: the live key rule of 12/10/2026 applies) for the
# watchlist calls only: never an order.
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then export TZ="America/New_York"; fi
if [ -z "${OSA_REPO}" ]; then export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd); fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
core=main; args=()
while [ $# -gt 0 ]; do
    case "$1" in
        --core) core=$2; shift 2 ;;
        --core=*) core=${1#--core=}; shift ;;
        *) args+=("$1"); shift ;;
    esac
done
# a dev core's processes run with OSAdata = the core's own root and OSA_CORE_MAIN_DATA = production's
main=${OSA_CORE_MAIN_DATA:-${OSAdata}}
root=${main}
[ "${core}" != "main" ] && [ "${core}" != "public" ] && root=${main}/cores/${core}
if [ ! -f "${root}/etc/webull_watchlist.json" ] && [ ! -f "${root}/etc/today_list.json" ]; then
    echo "no ${root}/etc/webull_watchlist.json or today_list.json: nothing to do"; exit 0
fi
# the option-chain read of the core's picks (etc/options_flow.on, personal 11/25; tags and logs only, never a gate):
# the Alpaca OPRA keys only, in a subshell, so the Webull keys below never meet them
if [ -f "${root}/etc/options_flow.on" ]; then
    ( source ${OSA_REPO}/automate/drsecrets.sh news > /dev/null && \
      ${OSA_PYTHON:-python3} ${OSA_REPO}/python/osa_options/options_flow.py --root "${root}" --main "${main}" ) || echo "options_flow: failed"
fi
source ${OSA_REPO}/automate/osa_keys.sh webull
[ -n "${WEBULL_LIVE_APP_KEY:-}" ] || { echo "no Webull live app key (osa_keys.sh webull: see its ERROR line)"; exit 1; }
rc=0
# the core's own today list first (its extra stocks become the core's picks: python/osa_agents/today_list.py)
if [ -f "${root}/etc/today_list.json" ]; then
    ${OSA_PYTHON:-python3} ${OSA_REPO}/python/osa_agents/today_list.py --root "${root}" --repo "${OSA_REPO}" --main "${main}" || rc=$?
fi
if [ -f "${root}/etc/webull_watchlist.json" ]; then
    ${OSA_PYTHON:-python3} ${OSA_REPO}/python/osa_webull_watchlist/watchlist.py --root "${root}" "${args[@]}" || rc=$?
fi
exit ${rc}

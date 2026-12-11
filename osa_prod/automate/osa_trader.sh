#!/bin/bash
#
# osa_trader.sh - the SIP trader (C++, cpp/bin/osa_trader) with its environment: the OSA paths, the Webull keys from
# the encrypted secrets database (osa_keys.sh), the trader's plain switches (osa_trader_switches.sh) and the Alpaca market data
# key (osa_market_keys.sh). The same commands as osa_public's automate/osa_sip_trader.sh, for every core (--core NAME
# / OSA_CORE: a production candidate on its cores/<name> root, --mode virtual or its own paper account):
#
#   osa_trader.sh cycle|fast|flatten [--scheduled]|night|manual|manual-cancel --ticket ID --mode dry_run|paper|live
#   osa_trader.sh status|check|goal|report|fillcheck [--since DAY]|manual-status [--quote T,..]|overnight --quote T,..
#   osa_trader.sh manual-bars --ticker T [--interval 1m|5m|15m]
#   osa_trader.sh manual-check|manual-submit [--mode paper] < {"form": {...}, "last": P, "view": {manual-status}}
#   osa_trader.sh manual-tickets|manual-list [--all]|manual-history --ticket ID|manual-show --ticket ID [--mode paper]
#        the manual trade tools (osa_public osa_sip_manual_trade.py check / submit / tickets / list / history / show):
#        ticket files and the manual ledger only, no broker call; a submit writes the ticket the next run works
#   osa_trader.sh manual-flatten --day YYYY-MM-DD [--stale-prefix osaYYMMDD] TICKER:SHARES ... [--place]
#        the one-off PAPER flatten of carried positions (osa_public osa_manual_flatten.py); a dry run unless --place
#   osa_trader.sh kill [--mode M] [--flatten] [--reason TEXT] | unkill [--mode M]
#   osa_trader.sh switch [status] [--json]                                       the live / paper switches + throttles
#   osa_trader.sh switch BROKER --mode live|paper --off|--view|--on [--confirm "LIVE BROKER"]   (up needs the confirm)
#   osa_trader.sh halt [BROKER|all] [--mode live|paper|all] [--reason TEXT]      the switch-level kill: every switch off,
#        no confirm, no key (docs/safeguards.md). Then, for a live halt of Webull (or all), the live trader's kill
#        cancels its working orders (osa_trader.sh kill --mode live: a cancel passes every switch level, no new order
#        is sent) and trips the live kill switch (trading/KILL_live). To resume live: osa_trader.sh unkill --mode live,
#        then osa_trader.sh switch BROKER --mode live --on --confirm "LIVE BROKER". OSA_HALT_NO_CANCEL=1 skips the kill. The switches go off first, so a slow broker never delays the halt. Exit 4 on a node the DRCM node
#        gate says is not the active one (the local switches are off all the same; halt the active node too), as
#        kill_all_osa.sh does; exit 5 when the switches are off but the cancel step failed.
#
# After a flatten the trader page is rebuilt (report); the paper page is uploaded (osa_upload.sh; OSA_UPLOAD=0 skips).
# Webull is C++ over its OpenAPI (cpp/osa_trader/broker_webull.h); the Yahoo-style reads go to cpp/bin/osa_market_reader (Alpaca + Finviz), python/osa_yahoo (yfinance) the backup.
# Alpaca, Schwab and TradeStation (trade setting api) are C++ over their REST APIs (cpp/osa_trader/broker_*.h): paper
# trades where the broker has one (Alpaca, the TradeStation simulator), live read-only. OAuth logins: osa_broker_login.sh.
# Keys go into this job's environment only, never to a file, an argv or a log.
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
# the switches and the halt: no key, no broker; straight to the program
if [ "$1" == "switch" ] || [ "$1" == "halt" ]; then
    BIN=${OSA_REPO}/cpp/bin/osa_trader
    [ -x "${BIN}" ] || { echo "ERROR - ${BIN} is not built"; exit 1; }
    "${BIN}" "$@"
    RC=$?
    if [ "$1" == "halt" ] && [ ${RC} -eq 0 ]; then
        _gate=${DRTRADE_GATE:-${OSA_REPO}/automate/drtrade_node_gate.sh}
        _active=1
        if [ ! -x "${_gate}" ]; then
            [ -e "${OSA_DRCM_CLUSTER_INFO:-/etc/drcm/my_cluster_conf/my_cluster_info.sh}" ] && _active=0
        elif ! timeout 30 "${_gate}" osa_trader_halt < /dev/null > /dev/null 2>&1; then
            _active=0
        fi
        if [ ${_active} -eq 0 ]; then
            echo "NOT ACTIVE: the DRCM node gate says this node is not the active node: the switches above are off on THIS node only."
            echo "  The active node may still be trading: run osa_trader.sh halt on the active node too."
            RC=4
        fi
        unset _gate _active
    fi
    # PI2-1 (review 12/10): after a live halt the working live entries are cancelled (the trader's kill; it reads the
    # live ledger and sends cancels only, never a new order); every switch is already off, so nothing new goes out
    if [ "$1" == "halt" ] && { [ ${RC} -eq 0 ] || [ ${RC} -eq 1 ] || [ ${RC} -eq 4 ]; } && [ "${OSA_HALT_NO_CANCEL:-0}" != "1" ]; then
        _api=all _mode=live _reason="halt"
        shift
        while [ $# -gt 0 ]; do
            case "$1" in
                --mode) _mode=$2; shift 2 || break ;;
                --mode=*) _mode=${1#--mode=}; shift ;;
                --reason) _reason="halt: $2"; shift 2 || break ;;
                --by|--data-dir|--log-level) shift 2 || break ;;
                -*) shift ;;
                *) _api=$1; shift ;;
            esac
        done
        if { [ "${_mode}" == "live" ] || [ "${_mode}" == "all" ]; } && { [ "${_api}" == "all" ] || [ "${_api}" == "webull" ]; }; then
            echo "cancelling the live trader's working orders and tripping KILL_live (osa_trader.sh kill --mode live) ..."
            _out=$(OSA_UPLOAD=0 timeout 300 "${OSA_REPO}/automate/osa_trader.sh" kill --mode live --reason "${_reason}" 2>&1)
            _krc=$?
            printf '%s\n' "${_out}" | tail -5 | sed 's/^/  trader: /'
            if [ ${_krc} -ne 0 ]; then
                echo "FAILED   the cancel step ended with code ${_krc}: working live entries may still be at the broker (the switches are off)"
                [ ${RC} -eq 0 ] && RC=5
            else
                echo "KILL_live is tripped. To resume live: osa_trader.sh unkill --mode live, then the switch's typed confirm"
            fi
        fi
        unset _api _mode _reason _out _krc
    fi
    exit ${RC}
fi
# the core (--core NAME, else OSA_CORE; "main" or none = production): a candidate runs on its own root
# (cpp/bin/osa_core env: OSAdata / OSAvar / ..., OSA_UPLOAD, the broker variables unset) and gets broker keys only
# when it has its own account (OSA_CORE_NO_BROKER=0, core.json run_mode paper + broker_accounts)
_core=${OSA_CORE:-}
for _a in "$@"; do
    [ "${_prev}" == "--core" ] && _core=${_a}
    [[ "${_a}" == --core=* ]] && _core=${_a#--core=}
    _prev=${_a}
done
unset _a _prev
if [ -n "${_core}" ] && [ "${_core}" != "main" ]; then
    _env=$(${OSA_REPO}/cpp/bin/osa_core env --core "${_core}") || exit 2
    eval "${_env}"
    unset _env
fi
# a broker's keys only when the trader trades through it (--api NAME, or a trade settings file's "api"); a candidate
# core without its own account gets none, one with its own Alpaca paper account only that pair
_keys="webull"
[ -n "${OSA_CORE_MAIN_DATA}" ] && _keys=""
for _api in alpaca schwab tradestation; do
    if [[ " $* " == *" --api ${_api} "* ]] || grep -qsE "\"api\" *: *\"${_api}\"" ${OSAdata}/trading/trade_settings*.json; then
        case ${_api} in
            alpaca) _keys="${_keys} alpaca-paper alpaca-live" ;;
            *) _keys="${_keys} ${_api}" ;;
        esac
    fi
done
unset _api
# a candidate's own Alpaca paper account (core.json "paper_api": "alpaca"): its pair from the secrets database
if [ -n "${OSA_CORE_MAIN_DATA}" ] && grep -qsE '"paper_api" *: *"alpaca"' ${OSAdata}/core.json; then
    _keys="${_keys} alpaca-paper"
fi
if [ "${OSA_CORE_NO_BROKER:-0}" == "1" ]; then
    _keys=""
elif [ -n "${OSA_CORE_MAIN_DATA}" ]; then
    _keys=$(echo " ${_keys} " | sed 's/ alpaca-live / /g')       # a candidate is never live
fi
# a broker's session tokens are in OSA's encrypted key store (owner 12/10/2026: Webull's 2FA token, the OAuth tokens):
# the trader of a broker gets the store's password too (group osa-keys; read once, then dropped from its environment)
case " ${_keys} " in *" webull "*|*" schwab "*|*" tradestation "*) _keys="${_keys} osa-keys" ;; esac
# the kill (PI2-1): the live keys load at every switch level so it can cancel what OSA placed before a halt (a shell
# variable for osa_keys.sh only, never exported)
_OSA_KEYS_KILL_PATH=0
[ "$1" == "kill" ] && [ -z "${OSA_CORE_MAIN_DATA}" ] && _OSA_KEYS_KILL_PATH=1
[ -n "${_keys// /}" ] && source ${OSA_REPO}/automate/osa_keys.sh ${_keys}
unset _OSA_KEYS_KILL_PATH
# the key store's password goes to the one trader run below only (review 12/10 PI2-8): not to report / osa_upload
# or the book_depth sub shell; a shell variable here, never exported
_osa_kpw=${OSA_KEYS_DB_PASSWORD-}
unset OSA_KEYS_DB_PASSWORD
# a core with etc/book_depth.on (personal 11/25: Level 2 for the book narrative; production's own root too): the live
# app key as a market-data key only (OSA_DEPTH_APP_KEY / _SECRET, read by the C++ DepthReader: no account id, no
# order call). A candidate's Webull variables themselves stay unset in its process
if [ -f "${OSAdata}/etc/book_depth.on" ]; then
    _dk=$( source ${OSA_REPO}/automate/osa_keys.sh webull > /dev/null 2>&1; printf '%s\n%s' "${WEBULL_LIVE_APP_KEY}" "${WEBULL_LIVE_APP_SECRET}" )
    export OSA_DEPTH_APP_KEY=$(printf '%s' "${_dk}" | sed -n 1p) OSA_DEPTH_APP_SECRET=$(printf '%s' "${_dk}" | sed -n 2p)
    unset _dk
fi
unset _keys _core
source ${OSA_REPO}/automate/osa_trader_switches.sh       # plain OSA_* switches (not secrets); live is the data folder's switch
source ${OSA_REPO}/automate/osa_market_keys.sh
BIN=${OSA_REPO}/cpp/bin/osa_trader
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_trader)"
    exit 1
fi
if [ -n "${_osa_kpw}" ]; then
    OSA_KEYS_DB_PASSWORD="${_osa_kpw}" "${BIN}" "$@"
    RC=$?
else
    "${BIN}" "$@"
    RC=$?
fi
unset _osa_kpw
COMMAND=$1
shift
if [ ${RC} -eq 0 ] && [ "${COMMAND}" == "flatten" ]; then
    "${BIN}" report "$@"
    RC=$?
    COMMAND=report
fi
if [ ${RC} -eq 0 ] && [ "${COMMAND}" == "report" ] && [ "${OSA_UPLOAD:-1}" != "0" ] && [[ " $* " == *" --mode paper "* ]] \
        && [ -d ${OSAscreeners}/sip/trader ]; then
    source ${OSA_REPO}/automate/osa_upload.sh
    osa_upload ${OSAscreeners}/sip/trader screeners/sip
    if [ $? -ne 0 ]; then
        echo "ERROR - Upload of the trader page failed, the website shows the previous one"
        RC=1
    fi
fi
exit ${RC}

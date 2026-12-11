#!/bin/bash
#
# osa_trader.sh (PROD's name; osa_sip_trader.sh before 11/21, that old name still runs this one)
#
# OSA SIP trader - a separate process from the SIP screener. Turns the day trade top 10
# (osa_data/screeners/sip/reports/sip_daytrade_top10.csv) into Webull orders. Default mode is off;
# this version trades dry_run (no API calls) or paper (the Webull sandbox); live is OFF by default: the per-broker
# live switch (docs/safeguards.md, python/osa_sip/osa_sip/broker/live_switch.py) is off until a person turns it on:
#   osa_trader.sh switch [status]                                   the switches and the order throttles
#   osa_trader.sh switch webull --mode live --view --confirm "LIVE WEBULL"   reads only (check, status), no order
#   osa_trader.sh switch webull --mode live --on --confirm "LIVE WEBULL"     live orders (real money)
#   osa_trader.sh switch webull --mode live --off                   off again (no confirm)
#   osa_trader.sh halt [BROKER|all] [--mode live|paper|all] [--reason TEXT]   the switch-level kill: every switch off,
#        no confirm, no key (docs/safeguards.md). Then, for a live halt of Webull (or all), the live trader's kill
#        cancels its working orders (osa_trader.sh kill --mode live: a cancel passes every switch level, no new order
#        is sent) and trips the live kill switch (trading/KILL_live). To resume live: osa_trader.sh unkill --mode live,
#        then osa_trader.sh switch BROKER --mode live --on --confirm "LIVE BROKER". OSA_HALT_NO_CANCEL=1 skips the kill.
#        The switches go off first, so a slow broker never delays the halt. Exit 5 when the switches are off but the
#        cancel step failed.
# switch loads no key and calls no broker; halt's switch step neither (its kill step is the trader's own kill).
#
# Credentials come from the environment only. Keep them in a file outside git, readable by you only:
#   ~/.config/osa/webull.env   (chmod 600)
#     export WEBULL_PAPER_APP_KEY=...
#     export WEBULL_PAPER_APP_SECRET=...
#     export WEBULL_LIVE_APP_KEY=...         (live: production keys and the cash account id)
#     export WEBULL_LIVE_APP_SECRET=...
#     export WEBULL_LIVE_ACCOUNT_ID=...
# Optional: OSA_TRADER_PYTHON (default python3, e.g. ~/osa_venv_trading/bin/python3).
#
# Example crontab (America/New_York). The trader checks the time itself, so the lines can run a little wide:
#   CRON_TZ=America/New_York
#   */5 4-14,16-18 * * mon,tue,wed,thu,fri                       ~/git/osa_public/automate/osa_trader.sh cycle --mode dry_run &>/dev/null
#   0,5,10,15,20,25,30,35,40,45,50 15,19 * * mon,tue,wed,thu,fri  ~/git/osa_public/automate/osa_trader.sh cycle --mode dry_run &>/dev/null
#   55 15,19 * * mon,tue,wed,thu,fri  ~/git/osa_public/automate/osa_trader.sh flatten --scheduled --mode dry_run &>/dev/null
# (flatten --scheduled acts only at the day's own flatten time: 15:55, or 19:50 with extended_hours on
#  in trade_settings.json; then the pre-market and after-hours cycles trade those sessions' own lists)
#   58 7 * * mon,tue,wed,thu,fri      ~/git/osa_public/automate/osa_trader.sh check --mode paper &>/dev/null
#
#   */15 * * * mon,tue,wed,thu,fri   ~/git/osa_public/automate/osa_trader.sh report --mode paper &>/dev/null
# (report rebuilds the trader page from the ledgers and uploads it; flatten --scheduled does too)
#
# Stop one account: osa_trader.sh kill --mode paper [--flatten]   (clear by hand: osa_trader.sh unkill --mode paper)
# Stop every account: osa_trader.sh kill   (trading/KILL; clear with osa_trader.sh unkill)
# The validation's trader replay and fill check of a day (PROD osa_trader replay | fills; no broker, no order):
#   osa_trader.sh replay --mode paper --day YYYY-MM-DD [--replay-from HH:MM] [--now T] [--out F] [--record DIR]
#                        [--inputs DIR] [--work-dir DIR] [--settings-file F]
#   osa_trader.sh fills --day YYYY-MM-DD [--now T] [--out F] [--record DIR] [--inputs DIR]
# (the old entry points python3 -m osa_sip.validate_cpp replay | fills take the same options)
# Each mode has its own kill switch (trading/KILL_<mode>) and lock (trading/trader_<mode>.lock): a paper
# error or a running paper cycle never stops or delays live. An automatic trip from broker infrastructure
# errors or a reject storm (and on paper a daily loss) clears itself at the next 4:00 ET pre-market start;
# auth, position mismatch, live daily loss and manual kills need unkill.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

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
_OSA_DATA_GIVEN=${OSA_DATA:-}       # set by the caller (kill_all_osa.sh, a test, by hand), before set_vars.sh's default
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}

# switch / halt: the live and paper switches, no keys, no broker call (broker/live_switch.py). This is the DEV repo:
# the switches it writes are DEV's root, $OSA_DEV_DATA (~/osa_public_data), unless OSA_DATA is set explicitly
# (follow-up review P6: never production's ~/osa_data by default)
if [ "$1" == "switch" ] || [ "$1" == "halt" ]; then
    OSA_DATA=${_OSA_DATA_GIVEN:-${OSA_DEV_DATA:-${HOME}/osa_public_data}}
    _cmd=$1; shift
    if [ "${_cmd}" == "switch" ]; then
        if [ $# -eq 0 ] || [ "$1" == "status" ] || [ "$1" == "--json" ]; then
            [ "$1" == "status" ] && shift
            _cmd=status
        else
            _cmd=set
        fi
    fi
    PYTHONPATH="${OSA_PYTHON_HOME:-${OSA_PUBLIC_REPO}/python}/osa_sip${PYTHONPATH:+:${PYTHONPATH}}" \
        ${OSA_TRADER_PYTHON:-python3} -m osa_sip.broker.live_switch ${_cmd} "$@" ${OSA_DATA:+--data "${OSA_DATA}"}
    RC=$?
    # PI2-1 (review 12/10), kept by the 12/11 decision D1: after a live halt the live trader's kill cancels its working
    # orders (it reads the live ledger and sends cancels only, never a new order) and trips trading/KILL_live; every
    # switch is already off, so nothing new goes out
    if [ "${_cmd}" == "halt" ] && { [ ${RC} -eq 0 ] || [ ${RC} -eq 1 ]; } && [ "${OSA_HALT_NO_CANCEL:-0}" != "1" ]; then
        _api=all _mode=live _reason="halt"
        while [ $# -gt 0 ]; do
            case "$1" in
                --mode) _mode=$2; shift 2 || break ;;
                --mode=*) _mode=${1#--mode=}; shift ;;
                --reason) _reason="halt: $2"; shift 2 || break ;;
                --by|--data) shift 2 || break ;;
                -*) shift ;;
                *) _api=$1; shift ;;
            esac
        done
        if { [ "${_mode}" == "live" ] || [ "${_mode}" == "all" ]; } && { [ "${_api}" == "all" ] || [ "${_api}" == "webull" ]; }; then
            echo "cancelling the live trader's working orders and tripping KILL_live (osa_trader.sh kill --mode live) ..."
            _out=$(OSA_DATA="${OSA_DATA}" OSAdata="${OSA_DATA}" OSA_UPLOAD=0 \
                   timeout 300 "${OSA_PUBLIC_REPO}/automate/osa_trader.sh" kill --mode live --reason "${_reason}" 2>&1)
            _krc=$?
            printf '%s\n' "${_out}" | tail -5 | sed 's/^/  trader: /'
            if [ ${_krc} -ne 0 ]; then
                echo "FAILED   the cancel step ended with code ${_krc}: working live orders may still be at the broker (the switches are off)"
                [ ${RC} -eq 0 ] && RC=5
            elif [ -e "${OSA_DATA}/trading/KILL_live" ]; then
                echo "KILL_live is tripped. To resume live: osa_trader.sh unkill --mode live, then the switch's typed confirm"
            else
                # the DEV repo: osa_dev_trading_gate lets the kill write trading/ only when flags/writers/trading names
                # this repo (else it exits 0 having done nothing)
                echo "NOTE     the live kill did not trip ${OSA_DATA}/trading/KILL_live here (this repo does not write that trading/ folder: osa_data_flags.sh); the switches are off"
            fi
        fi
        unset _api _mode _reason _out _krc
    fi
    exit ${RC}
fi
# The SIP core (--core NAME / OSA_CORE): a dev core runs on its own root, $OSA_DEV_DATA/cores/<name>; none = today's paths
source ${OSA_PUBLIC_REPO}/automate/osa_core_env.sh "$@" || exit 64

# The data flags (osa_data_flags.sh, design rule 11/18): on the production core every command but a read-only one
# writes the main root's trading/ folder (ledgers, kill switch, token dir), so it runs only when
# flags/writers/trading lets this repo (osa_data_gate ... write trading; else exit 0, logged), as the trader
# manager's start. The production Webull keys load only when that flag names this repo (osa_dev_trading_gate).
source ${OSA_PUBLIC_REPO}/automate/osa_data_flags.sh
_TRADER_CMD=""
for _a in "$@"; do
    case " check cycle fast fast-worker flatten status goal report kill unkill manual manual-status manual-cancel night overnight manual-bars fillcheck replay fills " in
        *" ${_a} "*) _TRADER_CMD=${_a}; break ;;
    esac
done
_TRADER_RO=0
case "${_TRADER_CMD}" in
    ""|check|status|goal|manual-status|overnight|manual-bars|replay|fills) _TRADER_RO=1 ;;   # cli.py READ_ONLY, replay / fills (no trading/ file; none: the usage)
esac
osa_dev_trading_gate osa_sip_trader ${_TRADER_RO} || exit 0
_OSA_TRADER_KILL=0
[ "${_TRADER_CMD}" == "kill" ] && _OSA_TRADER_KILL=1
unset _a _TRADER_CMD _TRADER_RO

# A dev core without broker accounts of its own loads no broker credentials at all (osa_core_env.sh sets
# OSA_CORE_NO_BROKER=1; the trader drops any left in the environment too)
if [ "${OSA_DEV_WEBULL_KEYS}" != "1" ]; then
    unset WEBULL_PAPER_APP_KEY WEBULL_PAPER_APP_SECRET WEBULL_PAPER_ACCOUNT_ID WEBULL_LIVE_APP_KEY WEBULL_LIVE_APP_SECRET \
          WEBULL_LIVE_ACCOUNT_ID
elif [ "${OSA_CORE_NO_BROKER:-0}" != "1" ]; then
    # The Webull keys from the encrypted secrets database only (automate/osa_keys.sh; no plain-text file)
    # A dev core (OSA_CORE set by osa_core_env.sh) also loads its own Alpaca PAPER pair (record alpaca/paper/<core>);
    # osa_keys.sh keeps only that core's, the trader maps it to ALPACA_PAPER_KEY_ID / _SECRET (registry.broker_env)
    # the kill (PI2-1): the Webull live keys load at every switch level so it can cancel what OSA placed before a halt
    # (a shell variable for osa_keys.sh only, never exported; the production core only)
    _OSA_KEYS_KILL_PATH=0
    [ "${_OSA_TRADER_KILL:-0}" == 1 ] && [ -z "${OSA_CORE_MAIN_DATA}" ] && _OSA_KEYS_KILL_PATH=1
    source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh webull osa-keys ${OSA_CORE:+alpaca-paper}     # osa-keys: the 2FA token store's password
    unset _OSA_KEYS_KILL_PATH _OSA_TRADER_KILL
    source ${OSA_PUBLIC_REPO}/automate/osa_trader_switches.sh     # other trader switches (OSA_WEBULL_LIVE is ignored now: the live switch)
fi

# The Alpaca market data key (news slots volume test, bars): automate/osa_market_keys.sh
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh

${OSA_TRADER_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_trader.py "$@"
RC=$?

# report (cron: every 15 minutes) and the scheduled flatten rebuild the trader page from the ledgers
# (screeners/sip/trader/sip_trader.inc.html, the website's /stocks/sip/trader.php) and upload it.
# Only the paper page is uploaded. The SIP screener's upload of ${OSAscreeners} carries it too.
# OSA_UPLOAD=0 skips the upload.
COMMAND=$1
shift
if [ ${RC} -eq 0 ] && [ "${COMMAND}" == "flatten" ]; then
    ${OSA_TRADER_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_trader.py report "$@" --log-level WARNING
    RC=$?
    COMMAND=report
fi
# A dev core (OSA_UPLOAD_PREFIX: web upload on) rebuilds and uploads its virtual trader page after a cycle, at
# most every 15 minutes, under the server's cores/<name>/ (osa_upload.sh)
if [ ${RC} -eq 0 ] && [ "${COMMAND}" == "cycle" ] && [ -n "${OSA_UPLOAD_PREFIX}" ] && [ "${OSA_UPLOAD:-1}" != "0" ] \
        && [[ " $* " == *" --mode virtual "* ]]; then
    PAGE=${OSAscreeners}/sip/trader/sip_trader_virtual.inc.html
    if [ ! -f "${PAGE}" ] || [ -n "$(find "${PAGE}" -mmin +15 2>/dev/null)" ]; then
        ${OSA_TRADER_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_trader.py report "$@" --log-level WARNING
        RC=$?
        COMMAND=report
    fi
fi
if [ ${RC} -eq 0 ] && [ "${COMMAND}" == "report" ] && [ "${OSA_UPLOAD:-1}" != "0" ] \
        && { [[ " $* " == *" --mode paper "* ]] || { [ -n "${OSA_UPLOAD_PREFIX}" ] && [[ " $* " == *" --mode virtual "* ]]; }; } \
        && [ -d ${OSAscreeners}/sip/trader ]; then
    source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
    osa_upload ${OSAscreeners}/sip/trader screeners/sip
    if [ $? -ne 0 ]; then
        echo "ERROR - Upload of the trader page failed, the website shows the previous one"
        RC=1
    fi
fi
exit ${RC}

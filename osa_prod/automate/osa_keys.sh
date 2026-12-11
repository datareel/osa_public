# osa_keys.sh - SOURCED (never run): the API keys of an OSA job, from the encrypted secrets database(s) only
# (the owner 2026-11-03: "The token should be from the EPDB"; "Nothing is in plain text"; "The EPDB should be able to
# read from multiple databases per core if needed"). docs/automation/osa_keys.md.
#
#   . ~/git/osa_prod/automate/osa_keys.sh                    the SIP run's groups (OSA_KEYS_GROUPS, default: finviz news)
#   . ~/git/osa_prod/automate/osa_keys.sh finviz webull      these groups (drsecrets.sh group names)
#
# osa_prod runs the production core only: its keys come from this host's one database (DRSECRETS_DIR, default
# ~/.drsecrets), the plan osa_public's keys_plan.py gives the production core (dev cores and their manifests' "keys"
# lists stay in osa_public). The keys go into
# the environment of the job that sources this file, never to a file, an argv or a log. There is no plain-text
# fallback: a database that can't be read prints an ERROR line naming the database and groups (never a value), the
# other databases still load, and a key none of them has stays unset, so that source fails loudly and the job falls
# back to one that needs no key. A core without broker accounts gets no Webull keys; only the production core may
# hold the live ones (WEBULL_LIVE_*), and only under the live key rule below (12/10/2026: the broker's live switch, the
# primary node). docs/keys.md, docs/safeguards.md.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

_ok_known=" webull finviz coinbase coinbase-trade news upload databento alpaca-paper alpaca-live schwab tradestation osa-keys "
_ok_groups=""
# positional words that are group names (sourced as `. osa_keys.sh finviz`); anything else (the caller's own
# arguments when sourced with none, e.g. by the SIP manager's run shell) is ignored
for _ok_w in "$@"; do
    case "${_ok_known}" in *" ${_ok_w} "*) _ok_groups="${_ok_groups} ${_ok_w}" ;; esac
done
[ -z "${_ok_groups}" ] && _ok_groups=" ${OSA_KEYS_GROUPS:-finviz news}"
_ok_repo=${OSA_REPO:-${HOME}/git/osa_prod}
_ok_drs=${OSA_KEYS_DRSECRETS:-${_ok_repo}/automate/drsecrets.sh}
# the production core's plan (keys_plan.py with no manifest list): one database for every group, live and broker yes
_ok_plan=$(printf '%s|%s|%s\nlive yes\nbroker yes\n' "${DRSECRETS_DIR:-${HOME}/.drsecrets}" "" "$(echo ${_ok_groups})")
_ok_live=$(printf '%s\n' "${_ok_plan}" | awk '$1 == "live" {print $2}')
_ok_broker=$(printf '%s\n' "${_ok_plan}" | awk '$1 == "broker" {print $2}')
_ok_core=$(printf '%s\n' "${_ok_plan}" | awk '$1 == "core" {print $2}')
declare -A _ok_taken=()
while IFS='|' read -r _ok_dir _ok_db _ok_gs; do
    [ -z "${_ok_gs}" ] && continue
    _ok_name=${_ok_db:-${_ok_dir}}
    if [ ! -f "${_ok_dir}/drsecrets.conf" ]; then
        echo "ERROR - osa_keys: no secrets database setup in ${_ok_dir} (drsecrets.conf): ${_ok_gs} not loaded from it" >&2
        continue
    fi
    if [ -n "${_ok_db}" ] && [ ! -f "${_ok_db}" ]; then
        echo "ERROR - osa_keys: missing database ${_ok_db}: ${_ok_gs} not loaded from it" >&2
        continue
    fi
    # the variables these groups give (names only), and the values earlier databases already gave (kept: first wins)
    _ok_vars=$(DRSECRETS_DIR="${_ok_dir}" bash "${_ok_drs}" groups 2> /dev/null | \
               awk -v gs=" ${_ok_gs} " '!/^[[:space:]]*#/ && NF >= 2 && index(gs, " " $1 " ") > 0 && $2 !~ /[*]/ {print $2}')
    declare -A _ok_keep=()
    for _ok_v in ${_ok_vars}; do
        [ -n "${_ok_taken[${_ok_v}]:-}" ] && _ok_keep[${_ok_v}]=${!_ok_v}
    done
    _ok_save_dir=${DRSECRETS_DIR-__unset__}
    _ok_save_db=${DRSECRETS_DB-__unset__}
    export DRSECRETS_DIR="${_ok_dir}"
    if [ -n "${_ok_db}" ]; then export DRSECRETS_DB="${_ok_db}"; else unset DRSECRETS_DB; fi
    if ! source "${_ok_drs}" ${_ok_gs} > /dev/null 2>&1; then
        echo "ERROR - osa_keys: the secrets database ${_ok_name} did not load ${_ok_gs}" \
             "(DRSECRETS_DIR=${_ok_dir} ${_ok_drs} check)" >&2
    fi
    if [ "${_ok_save_dir}" == "__unset__" ]; then unset DRSECRETS_DIR; else export DRSECRETS_DIR="${_ok_save_dir}"; fi
    if [ "${_ok_save_db}" == "__unset__" ]; then unset DRSECRETS_DB; else export DRSECRETS_DB="${_ok_save_db}"; fi
    for _ok_v in "${!_ok_keep[@]}"; do
        export "${_ok_v}=${_ok_keep[${_ok_v}]}"
    done
    for _ok_v in ${_ok_vars}; do
        [ -n "${!_ok_v:-}" ] && _ok_taken[${_ok_v}]=1
    done
    unset _ok_keep
done <<< "$(printf '%s\n' "${_ok_plan}" | grep '|')"
if [ "${_ok_broker}" == "no" ]; then
    unset WEBULL_PAPER_APP_KEY WEBULL_PAPER_APP_SECRET WEBULL_PAPER_ACCOUNT_ID WEBULL_LIVE_APP_KEY WEBULL_LIVE_APP_SECRET \
          WEBULL_LIVE_ACCOUNT_ID
    unset ALPACA_LIVE_KEY_ID ALPACA_LIVE_SECRET SCHWAB_APP_KEY SCHWAB_APP_SECRET SCHWAB_ACCOUNT_NUMBER \
          TRADESTATION_CLIENT_ID TRADESTATION_CLIENT_SECRET TRADESTATION_LIVE_ACCOUNT_ID
elif [ "${_ok_live}" != "yes" ]; then
    unset WEBULL_LIVE_APP_KEY WEBULL_LIVE_APP_SECRET WEBULL_LIVE_ACCOUNT_ID       # only production may hold them
    unset ALPACA_LIVE_KEY_ID ALPACA_LIVE_SECRET
fi
# Live trading keys (12/10/2026, docs/safeguards.md: the code may accept live keys for the user's own account, from the
# encrypted secrets database only; the same setup as OCA and OOA: no owner's exception record and no source switch):
# kept only where (1) the broker's live switch is not off ($OSA_DATA/trading/live_switches.json, osa_trader.sh switch: off by default; while it is off nothing reaches
# the live host, so its keys are not even loaded), and (2) this node is the primary: it opens the secrets database
# with its master key. A backup node (a node slot: DRSECRETS_KEY_SOURCE file or kms) holds the standby store, which has
# no live record (drsecrets_standby_sync.sh); one found there anyway is dropped (DRSECRETS_LIVE_KEYS_NODE=yes in a
# node's drsecrets.conf is the owner's own override). TradeStation's app id / secret also serve its simulator
# (paper): kept; its live account id is not. COINBASE_TRADE_* has no OSA broker switch: never loaded here.
_ok_live_vars="WEBULL_LIVE_APP_KEY WEBULL_LIVE_APP_SECRET WEBULL_LIVE_ACCOUNT_ID ALPACA_LIVE_KEY_ID ALPACA_LIVE_SECRET SCHWAB_APP_KEY SCHWAB_APP_SECRET SCHWAB_ACCOUNT_NUMBER TRADESTATION_LIVE_ACCOUNT_ID COINBASE_TRADE_API_KEY COINBASE_TRADE_API_SECRET"
_ok_set=""
for _ok_v in ${_ok_live_vars}; do [ -n "${!_ok_v:-}" ] && _ok_set="${_ok_set} ${_ok_v}"; done
if [ -n "${_ok_set}" ]; then
    _ok_why=""
    _ok_node=$( _c="${DRSECRETS_DIR:-${HOME}/.drsecrets}/drsecrets.conf"; DRSECRETS_KEY_SOURCE=""; DRSECRETS_LIVE_KEYS_NODE="";
                [ -f "${_c}" ] && . "${_c}" > /dev/null 2>&1; echo "${DRSECRETS_KEY_SOURCE:-}|${DRSECRETS_LIVE_KEYS_NODE:-}" )
    # the primary = the node that opens the database with its master key, or one marked DRSECRETS_LIVE_KEYS_NODE=yes in
    # its drsecrets.conf: a primary moved off the plain master key (an RSA slot, a smart card, kms) needs that line,
    # or it is taken for a backup node (docs/DEPLOYMENT_KEYS.md; the same rule in cpp/osa_keys key_source.cpp live_key)
    if [ "${_ok_node%%|*}" != "master" ] && [ "${_ok_node#*|}" != "yes" ]; then
        _ok_why="this node is a backup node (it opens the secrets database with a node slot): live keys stay on the primary (a primary that does not use the master key: DRSECRETS_LIVE_KEYS_NODE=yes in its drsecrets.conf)"
    fi
    if [ -n "${_ok_why}" ]; then
        unset ${_ok_live_vars}
        echo "ERROR - osa_keys: ${_ok_why}: the live keys are not loaded (${_ok_set# })" >&2
    else
        # the live switch of each broker (live off -> its live keys stay unloaded; view or on -> loaded). The one
        # exception (review 12/10 PI2-1): the trader's kill (osa_trader.sh kill sets _OSA_KEYS_KILL_PATH=1 for this
        # source only) gets the Webull live keys at every level, so it can cancel the working orders OSA placed before
        # a halt; its broker sends cancels only unless the switch is on (live_switch.h GatedBroker kill path)
        _ok_sw=${OSA_LIVE_SWITCHES:-${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}/trading/live_switches.json}
        _ok_off=""
        for _ok_v in ${_ok_set}; do
            case "${_ok_v}" in
                WEBULL_*) _ok_b=webull ;; ALPACA_*) _ok_b=alpaca ;; SCHWAB_*) _ok_b=schwab ;; TRADESTATION_*) _ok_b=tradestation ;;
                *) _ok_b=none ;;
            esac
            _ok_l=off
            if [ "${_ok_b}" != none ] && [ -f "${_ok_sw}" ]; then
                _ok_l=$(jq -r --arg b "${_ok_b}" '(.switches[$b].live // "off") | if . == "on" or . == "view" then . else "off" end' \
                        "${_ok_sw}" 2> /dev/null) || _ok_l=off
            fi
            [ "${_OSA_KEYS_KILL_PATH:-0}" == 1 ] && [ "${_ok_b}" == webull ] && _ok_l=kill
            if [ "${_ok_l}" != "on" ] && [ "${_ok_l}" != "view" ] && [ "${_ok_l}" != "kill" ]; then
                unset "${_ok_v}"
                case " ${_ok_off} " in *" ${_ok_b} "*) ;; *) _ok_off="${_ok_off} ${_ok_b}" ;; esac
            fi
        done
        [ -n "${_ok_off}" ] && [ "${OSA_KEYS_QUIET_SWITCH:-0}" != 1 ] && \
            echo "NOTE - osa_keys: the live switch is off for${_ok_off/ none/ coinbase-trade}: those live keys are not loaded (osa_trader.sh switch status)" >&2
        unset _ok_sw _ok_off _ok_b _ok_l
    fi
    unset _ok_why _ok_node
fi
unset _ok_set _ok_live_vars
# Alpaca PAPER accounts (group alpaca-paper: OSA_CORE_<NAME>_ALPACA_PAPER_KEY_ID / _SECRET, records alpaca/paper/<name>):
# the production trader (C++ broker_alpaca.h, trade setting api "alpaca") gets ONE pair as ALPACA_PAPER_KEY_ID /
# ALPACA_PAPER_SECRET: OSA_ALPACA_PAPER_ACCOUNT when set, else the account attached to core main in
# $OSAetc/osa_broker/alpaca_paper.json (automate/osa_broker_accounts.sh), else none. Every OSA_CORE_* pair is dropped.
_ok_own=""
if [ "${_ok_broker}" != "no" ]; then
    _ok_acct=${OSA_ALPACA_PAPER_ACCOUNT:-}
    _ok_af=${OSA_BROKER_ACCOUNTS_FILE:-${OSAetc:-${OSAdata:-${HOME}/osa_data}/etc}/osa_broker/alpaca_paper.json}
    if [ -z "${_ok_acct}" ] && [ -f "${_ok_af}" ]; then
        _ok_acct=$(jq -r '(.accounts // {}) | to_entries[] | select(.value == "main") | .key' "${_ok_af}" 2> /dev/null | head -1)
    fi
    if [ -n "${_ok_acct}" ]; then
        _ok_own=OSA_CORE_$(printf '%s' "${_ok_acct}" | tr -c 'A-Za-z0-9' '_' | tr 'a-z' 'A-Z')_ALPACA_PAPER_
        _ok_kv=${_ok_own}KEY_ID
        _ok_sv=${_ok_own}SECRET
        if [ -n "${!_ok_kv:-}" ] && [ -n "${!_ok_sv:-}" ]; then
            export ALPACA_PAPER_KEY_ID="${!_ok_kv}" ALPACA_PAPER_SECRET="${!_ok_sv}"
        fi
    fi
    unset _ok_kv _ok_sv _ok_acct _ok_af
    _ok_own=""
fi
for _ok_v in $(compgen -v OSA_CORE_); do
    case "${_ok_v}" in
        *_ALPACA_PAPER_KEY_ID|*_ALPACA_PAPER_SECRET)
            [ -n "${_ok_own}" ] && { [ "${_ok_v}" == "${_ok_own}KEY_ID" ] || [ "${_ok_v}" == "${_ok_own}SECRET" ]; } || \
                unset "${_ok_v}" ;;
    esac
done
unset _ok_known _ok_groups _ok_w _ok_repo _ok_drs _ok_plan _ok_live _ok_broker _ok_taken _ok_dir _ok_db _ok_gs \
      _ok_name _ok_vars _ok_v _ok_save_dir _ok_save_db _ok_core _ok_own
true

#!/bin/bash
#
# Runs the Claude_AI core's agent at one decision point (python/osa_sip/osa_sip/cores/agent_runner.py):
#
#   osa_core_agent.sh run --core claude_ai --point session_plan|pick_review|sizing|exits|nightly_tune|trade_plan [--key K]
#
# The core's own SIP manager (session_plan, pick_review, nightly_tune) and trader manager (sizing, exits) run it
# when the core's core.json has "agent": {"enabled": true}; nothing runs it otherwise, and no crontab line does.
# The backend and the model come from the core's core.json only. The decision files, the inputs and the log of every
# run are in DEV's root of the core (12/04/2026, python/osa_devdb.py dev_core_root): $OSA_DEV_DATA/cores/<name>/agent/
# <day>/ for a dev core, $OSA_DEV_DATA/agent/<day>/ for the production core; never under the main root (production's),
# which is only read. NOTICE: rules-based research, not financial advice.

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
# 12/11 D3: the agent's key (handed over by its manager) is not exported to the helpers below, only to the program
source ${OSA_PUBLIC_REPO}/automate/osa_ai_keys.sh --no-load
export OSA_DATA=${OSAdata}
# The SIP core (--core NAME / OSA_CORE): a dev core runs on its own root, $OSA_DEV_DATA/cores/<name>; none = today's paths
source ${OSA_PUBLIC_REPO}/automate/osa_core_env.sh "$@" || exit 64
# the logged-in Claude Code CLI (agent.auth cli) installs in ~/.local/bin, which cron and the managers leave off PATH
case ":${PATH}:" in *":${HOME}/.local/bin:"*) ;; *) [ -x "${HOME}/.local/bin/claude" ] && export PATH="${HOME}/.local/bin:${PATH}" ;; esac
# the judgment inputs (11/24, personal: balance what we see against what the numbers say): today's learning database
# reads (the core's similar lines), the trade driver scores, the news hot list, the forecast cone and the market
# state, copied into the day's agent folder (agent/<day>/inputs/) the agent may read. Best effort: never stops a run.
_day=$(date +%F)
_main=${OSA_CORE_MAIN_DATA:-${OSA_DATA}}
_root=${OSAdata:-${OSA_DATA}}
# DEV's root of the core (a dev core's own root is DEV's already; the production core's main root maps to $OSA_DEV_DATA):
# the inputs are written there only; no DEV root, no inputs
_dev=$(${OSA_PYTHON:-python3} -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import osa_devdb; print(osa_devdb.dev_core_root(sys.argv[2], sys.argv[3]))' \
    "${OSA_PYTHON_HOME}" "${_root}" "${_main}" 2>/dev/null)
_in=/nonexistent/no_dev_root
[ -n "${_dev}" ] && _in=${_dev}/agent/${_day}/inputs
# 11/30/2026 (osa_prod ca123f2): an AI core with etc/agent_sip_free.on learns on its own: none of the SIP's own outputs
# (the driver scores, the forecast cone, the bounce prospects), only data; its context has the raw movers pool instead
_sip_free=0
[ -f "${OSAdata:-${OSA_DATA}}/etc/agent_sip_free.on" ] && _sip_free=1
if [ -n "${_dev}" ] && mkdir -p "${_in}" 2>/dev/null; then
    if [ ${_sip_free} -eq 1 ]; then
        rm -f "${_in}/drivers_today.jsonl" "${_in}/cone.json" "${_in}/bounce_prospects.json"
    else
        grep -h "\"day\": \"${_day}\"" "${_main}/var/osa_core_scoreboard/drivers.jsonl" > "${_in}/drivers_today.jsonl" 2>/dev/null
        cp -p "${_main}/screeners/sip/reports/forecast/sip_forecast_latest.json" "${_in}/cone.json" 2>/dev/null
        cp -p "${_main}/var/osa_bounce/prospects.json" "${_in}/bounce_prospects.json" 2>/dev/null
    fi
    for _f in "${OSAdata:-${OSA_DATA}}/trading/webull/virtual/${_day}.jsonl" "${OSAdata:-${OSA_DATA}}/trading/webull/paper/${_day}.jsonl"; do
        [ -f "${_f}" ] && grep -h '"event": "similar' "${_f}" > "${_in}/similar_today.jsonl" 2>/dev/null && break
    done
    cp -p "${_main}/news/hot/hot_list.json" "${_in}/news_hot.json" 2>/dev/null
    cp -p "${_main}/var/market_regime/regime.json" "${_in}/market_regime.json" 2>/dev/null
fi
unset _in _f _sip_free
# 12/04/2026, DEV twins of osa_prod 79eef56 (today list + liquid movers) and 6c63a70 (options from OOA's shared feed with
# OOA's unusual activity), in osa_prod's order: python/osa_agents/today_list.py, python/osa_options/options_flow.py on
# the last DEV inputs' candidates (the top 10), then python/osa_agents/agent_inputs.py. Each is off unless switched on
# in DEV's root of the core ($OSA_DEV_DATA/cores/<name>: etc/today_list.json, etc/options_flow.on,
# etc/agent_inputs.on) and writes only there. No key is loaded by default: options_flow reads OOA's feed only; with
# OSA_DEV_OPTIONS_ALPACA=1 its Alpaca fallback gets DEV's own keys (osa_keys.sh news, this repo's key plan for the core)
# and with OSA_DEV_TODAY_WEBULL=1 a webull: today list source gets DEV's osa_keys.sh webull, each in a subshell.
# Best effort: never stops a run.
if [ -n "${_dev}" ]; then
    if [ -f "${_dev}/etc/today_list.json" ]; then
        ( [ "${OSA_DEV_TODAY_WEBULL}" == "1" ] && source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh webull > /dev/null 2>&1
          ${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_agents/today_list.py --root "${_root}" --main "${_main}" \
              --data "${_dev}" --repo "${OSA_PUBLIC_REPO}" ) > /dev/null 2>&1
    fi
    if [ -f "${_dev}/etc/options_flow.on" ]; then
        _cand="${_dev}/agent/${_day}/inputs/candidates.json"
        ( [ "${OSA_DEV_OPTIONS_ALPACA}" == "1" ] && source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh news > /dev/null 2>&1
          ${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_options/options_flow.py --root "${_root}" --main "${_main}" \
              --data "${_dev}" --max 10 $( [ -f "${_cand}" ] && echo --tickers-file "${_cand}" ) ) > /dev/null 2>&1
    fi
    if [ -f "${_dev}/etc/agent_inputs.on" ]; then
        ${OSA_PYTHON:-python3} -I ${OSA_PYTHON_HOME}/osa_agents/agent_inputs.py --root "${_root}" --main "${_main}" \
            --data "${_dev}" --repo "${OSA_PUBLIC_REPO}" --day "${_day}" > /dev/null 2>&1
    fi
fi
unset _day _main _root _dev _cand

osa_ai_keys_release
PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip exec ${OSA_PYTHON:-python3} -m osa_sip.cores.agent_runner "$@"

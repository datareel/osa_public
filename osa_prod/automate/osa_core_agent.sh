#!/bin/bash
#
# Runs the Claude_AI core's agent at one decision point (C++, cpp/bin/osa_core_agent, cpp/osa_trader/agent_runner.h;
# osa_public's automate/osa_core_agent.sh is the Python development version):
#
#   osa_core_agent.sh run --core claude_ai --point session_plan|pick_review|sizing|exits|nightly_tune|trade_plan [--key K]
#
# The core's own SIP manager (session_plan, pick_review, nightly_tune) and trader manager (sizing, exits) run it
# when the core's core.json has "agent": {"enabled": true}; nothing runs it otherwise, and no crontab line does.
# Only a dev core with run_mode virtual (the trader reads the decisions in virtual / dry_run mode only).
# The backend and the model come from the core's core.json only; the api backend's key from ANTHROPIC_API_KEY (the
# encrypted secrets store: automate/osa_ai_keys.sh in the managers), never from an argv or a file (a plaintext key file
# is refused: automate/osa_key_files_migrate.sh). The decision files
# and the log of every run are in cores/<name>/agent/<day>/. NOTICE: rules-based research, not financial advice.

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
if [ ! -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
# 12/11 D3: the agent's key (handed over by its manager) is not exported to the helpers below, only to the program
source ${OSA_REPO}/automate/osa_ai_keys.sh --no-load
export OSA_DATA=${OSAdata}
# the core (--core NAME / --core=NAME, else OSA_CORE): a dev core runs on its own root (cpp/bin/osa_core env)
_core=${OSA_CORE:-}
_next=0
for _a in "$@"; do
    if [ ${_next} -eq 1 ]; then
        _core=${_a}
        _next=0
    elif [ "${_a}" == "--core" ]; then
        _next=1
    elif [[ "${_a}" == --core=* ]]; then
        _core=${_a#--core=}
    fi
done
if [ ${_next} -eq 1 ]; then
    echo "ERROR - --core needs a core name"
    exit 64
fi
if [ -n "${_core}" ] && [ "${_core}" != "main" ]; then
    _env=$(${OSA_REPO}/cpp/bin/osa_core env --core "${_core}")
    if [ $? -ne 0 ]; then
        echo "ERROR - cannot select OSA SIP core ${_core}"
        exit 64
    fi
    eval "${_env}"
    unset _env
fi
unset _core _next _a
# the logged-in Claude Code CLI (agent.auth cli) installs in ~/.local/bin, which cron and the managers leave off PATH
case ":${PATH}:" in *":${HOME}/.local/bin:"*) ;; *) [ -x "${HOME}/.local/bin/claude" ] && export PATH="${HOME}/.local/bin:${PATH}" ;; esac
# the judgment inputs (11/24-25, personal: "heavily use the learning DB, news DB, and forecast cone"): the learning
# database's similar setups per candidate, the news database per ticker, the forecast cone, the market state, the
# bounce list, the trade driver scores, the core's own report card and the shared agent lessons, written into the
# day's agent folder (agent/<day>/inputs/) the agent reads (python/osa_agents/agent_inputs.py). Best effort: never
# stops a run.
_main=${OSA_CORE_MAIN_DATA:-${OSA_DATA}}
if [ -f "${OSAdata:-${OSA_DATA}}/etc/today_list.json" ]; then        # the core's own today list (today_list.py)
    ( source ${OSA_REPO}/automate/osa_keys.sh webull > /dev/null 2>&1        # the live key rule applies (osa_keys.sh)
      ${OSA_PYTHON:-python3} ${OSA_REPO}/python/osa_agents/today_list.py --root "${OSAdata:-${OSA_DATA}}" --repo "${OSA_REPO}" ) > /dev/null 2>&1
fi
# the option chains of the AI core's candidates (etc/options_flow.on, personal 11/27: "the AI cores need the full options
# read"): python/osa_options/options_flow.py on the last inputs' candidates (the top 10), the Alpaca keys in a subshell
# (12/03: it writes them to OOA's request file and reads OOA's fresh files first, with OOA's unusual options activity;
# Alpaca only for a pick OOA has no fresh every-strike file for)
_root=${OSAdata:-${OSA_DATA}}
if [ -f "${_root}/etc/options_flow.on" ]; then
    _cand="${_root}/agent/$(date +%F)/inputs/candidates.json"
    ( source ${OSA_REPO}/automate/drsecrets.sh news > /dev/null 2>&1
      ${OSA_PYTHON:-python3} ${OSA_REPO}/python/osa_options/options_flow.py --root "${_root}" --main "${OSA_CORE_MAIN_DATA:-${_root}}" \
          --max 10 $( [ -f "${_cand}" ] && echo --tickers-file "${_cand}" ) ) > /dev/null 2>&1
fi
unset _root _cand
# the Level 2 book (etc/book_depth.on, personal 11/25: "Make sure the AI cores use the level 2 data"): the live app key
# as a market-data key only (OSA_DEPTH_APP_KEY / _SECRET), for the inputs step only, in a subshell
(
  if [ -f "${OSAdata:-${OSA_DATA}}/etc/book_depth.on" ]; then
      _dk=$( source ${OSA_REPO}/automate/osa_keys.sh webull > /dev/null 2>&1; printf '%s\n%s' "${WEBULL_LIVE_APP_KEY}" "${WEBULL_LIVE_APP_SECRET}" )
      export OSA_DEPTH_APP_KEY=$(printf '%s' "${_dk}" | sed -n 1p) OSA_DEPTH_APP_SECRET=$(printf '%s' "${_dk}" | sed -n 2p)
      unset _dk
  fi
  ${OSA_PYTHON:-python3} -I ${OSA_REPO}/python/osa_agents/agent_inputs.py --root "${OSAdata:-${OSA_DATA}}" --main "${_main}" \
      --repo "${OSA_REPO}" --day "$(date +%F)" > /dev/null 2>&1
)
unset _main
BIN=${OSA_REPO}/cpp/bin/osa_core_agent
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_core_agent)"
    exit 1
fi
osa_ai_keys_release
exec "${BIN}" "$@"

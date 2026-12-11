#!/bin/bash
#
# osa_hold_trader.sh - the OSA TAM / FAM hold trader (python/osa_sip/osa_sip/broker/hold.py; osa_prod's twin is
# cpp/bin/osa_hold_trader): the model's top 10 plans traded on the core's own virtual account
# (docs/automation/osa_hold_trader.md). The hold manager runs cycle and stops when its trader_mode is set.
#
#   osa_hold_trader.sh COMMAND --model tam|fam [--core NAME] [--mode off|dry_run|virtual] [--json]
#   COMMAND: cycle | stops | status | results | kill | unkill
#            replay --from YYYY-MM-DD [--to YYYY-MM-DD] [--out DIR] [--bars-file FILE]
#
# Modes: off (the default: nothing), dry_run, virtual; paper and live are refused for holds. No broker credentials
# are loaded (every WEBULL_ / ALPACA_ / ... trading key is dropped), only the market data key for the bars. A dev core
# (osa_hold_core.sh init) trades on its own root $OSAdata/cores/hold/MODEL/CORE.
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
[ -n "${OSA_PUBLIC_REPO}" ] || export OSA_PUBLIC_REPO=${OSA_REPO}
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
# the data flags (osa_data_flags.sh): a trading pass writes trading/
source ${OSA_REPO}/automate/osa_data_flags.sh
case " $* " in *" cycle "*|*" stops "*) osa_data_gate osa_hold_trader write trading || exit 0 ;; esac
for _v in $(env | grep -oE '^(WEBULL|ALPACA|IBKR|SCHWAB|TRADIER|TRADESTATION)_[A-Z0-9_]*'); do unset ${_v}; done
unset OSA_WEBULL_LIVE _v
# 12/11 D3: an AI key is not exported to anything but the agent program (osa_hold_trader.sh agent)
source ${OSA_REPO}/automate/osa_ai_keys.sh --no-load
source ${OSA_REPO}/automate/osa_market_keys.sh      # bars (Alpaca market data), not a broker key
if [ "$1" = "agent" ]; then
    # the logged-in Claude Code CLI (agent.auth cli) installs in ~/.local/bin, which cron and the hold manager leave
    # off PATH (12/02: the TAM / FAM Claude AI trade_plan runs failed with "No such file or directory: 'claude'")
    case ":${PATH}:" in *":${HOME}/.local/bin:"*) ;; *) [ -x "${HOME}/.local/bin/claude" ] && export PATH="${HOME}/.local/bin:${PATH}" ;; esac
    osa_ai_keys_release
fi
exec ${OSA_TRADER_PYTHON:-python3} ${OSA_REPO}/python/osa_sip/osa_sip_trader.py hold "$@"

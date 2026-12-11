#!/bin/bash
#
# OSA SIP Trader Flow (Tk): what the SIP trader is doing, ticker by ticker - goal, cash, P&L and health cards, the
# kill switch and flatten state, one lane per ticker with its 04:00-20:00 timeline of refusals, orders, fills,
# cancels, replacements and stops, the event log, a time slider replay, and the trader control panel (kill, flatten,
# unkill through automate/osa_trader.sh, and the human controls). The DEV port of PROD's osa_trader_flow.
#
#   osa_trader_flow_gui.sh [--mode paper|live|dry_run|live_preview|virtual] [--day YYYY-MM-DD] [--at HH:MM]
#                          [--data DIR] [--core NAME] [--side long|short|night] [--no-control] [--dump]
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
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
exec ${OSA_TRADER_FLOW_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_trader_flow_app.py "$@"

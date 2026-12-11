#!/bin/bash
#
# OSA SIP Trader Trades (Tk): the SIP trader's positions and results, live - header cards (today's P&L, open
# positions, working orders, the week, all days), the intraday P&L curve, the net by day, and the tables of open
# positions, round trips, working orders, every trade and the days. The DEV port of PROD's cpp/osa_trades: the
# same numbers, and --dump prints the same CSV. The Trader panel runs this checkout's osa_trader.sh (kill, unkill,
# flatten) and the ticker controls after a confirmation; read only otherwise.
#
#   osa_trades_gui.sh [--mode=paper] [--day=YYYY-MM-DD] [--data=DIR] [--api=webull] [--core=NAME]
#                     [--side=long|short|night] [--dump] [--smoke] [--no-control]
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
exec ${OSA_TRADES_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_trades_app.py "$@"

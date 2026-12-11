#!/bin/bash
#
# OSA Cockpit (Tk): every account and trader of one model (core) in one window - the live / paper / night / dev core
# accounts' P&L today, this week and to date, the open positions, working orders, what each trader is doing with
# each ticker, the runners, gainers and hot news, round trips, entry types, models, missed picks, the rule
# scorecard and today's refusals. Opens by core (a picker, production preselected; --core NAME skips it). Read only.
#
#   osa_cockpit_gui.sh [--core NAME] [--day YYYY-MM-DD] [--data DIR] [--var DIR] [--tab N] [--dump]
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
exec ${OSA_COCKPIT_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_cockpit_app.py "$@"

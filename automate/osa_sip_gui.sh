#!/bin/bash
#
# OSA stocks in play (Tk): the SIP page - the pre-market, day, after-hours and overnight top 10s, Blended and the
# gainers lists, with each session's chart and the selected pick's candles - as a desktop window. Double-click a
# pick (or Buy long / Sell short) to open the manual order window (osa_manual_trade_gui.sh) filled in; nothing is
# sent from here. Read only. The DEV port of osa_prod's C++ osa_sip (same tabs, tables and --dump text).
#
#   osa_sip_gui.sh [--data=DIR] [--dump] [--dump-cone] [--smoke] [--select=N] [--chart=session|pick|cone] [--chart-only] [--version]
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
exec ${OSA_SIP_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_app.py "$@"

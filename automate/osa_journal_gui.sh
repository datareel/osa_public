#!/bin/bash
#
# OSA Journal (Tk): every trade by date and time with its plan, entry type, technicals, candle patterns, toxicity
# and news, the day and to-date results by account and entry type, the loss reviews, notes, and the Word / Claude
# exports. Opens by model like the cockpit (a picker; --core NAME skips it). Read only on trading data.
#
#   osa_journal_gui.sh [--core NAME] [--day YYYY-MM-DD] [--data-dir DIR] [--dump]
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
exec ${OSA_JOURNAL_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_journal_app.py "$@"

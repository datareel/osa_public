#!/bin/bash
#
# OSA News (Tk): the day's news, the news hot list and the weekend / holiday queue with the instant checks, and the
# news object database's Stories / World / Calendar tabs. Double-click an item (or Buy long / Sell short) to open
# the manual order window (osa_manual_trade_gui.sh) for its ticker; nothing is sent from here. Read only. The DEV
# port of osa_prod's C++ osa_news (same tabs, columns and --dump CSV).
#
#   osa_news_gui.sh [--data=DIR] [--day=YYYY-MM-DD] [--rating=R] [--source=API] [--session=NAME] [--ticker=SYM]
#                   [--hot] [--queued] [--tab=items|stories|world|calendar] [--select=N] [--dump] [--smoke] [--version]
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
exec ${OSA_NEWS_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_news_app.py "$@"

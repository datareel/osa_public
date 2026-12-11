#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

SYMBOL="${1^^}"
VERBOSE=0
DISPLAY_SOURCE=1

if [ "${SYMBOL}" == "" ]; then
    echo "ERROR - You must provide a stock symbol"
    exit 0
fi

MYPWD=$(pwd)

cd ${MYPWD}

../../python/post_analysis/quick_screen_stock.py ${SYMBOL}
../../python/post_analysis/get_stock_news_headlines.py ${SYMBOL}
../../python/post_analysis/get_macd_data.py ${SYMBOL}
../../python/post_analysis/get_sar_signals.py ${SYMBOL}
../../python/get_charts/plot_macd.py ${SYMBOL} -i
../../python/get_charts/plot_sar.py ${SYMBOL} -i

exit 0

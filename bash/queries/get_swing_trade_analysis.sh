#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

DEFAULT_DIR=${HOME}/open_stock_data/all_stocks

DATE=${1}
WATCHLIST=${2}

if [ "${WATCHLIST}" != "" ]; then
    DIR=${DEFAULT_DIR}/watchlists/${WATCHLIST}
    cd ${DIR}
else
    DIR=${DEFAULT_DIR}
fi

if [ ! -d ${DIR} ]; then
    echo "ERROR - Cannot file portfolio directory ${DIR}"
    exit 1
fi

cd ${DIR}

echo "Swing trade score CSV2 values"
echo "Score, SYMBOL, Date, Price, Trailing EPS, Forward PE, Debt To Equity, ROE, Short Interest"
echo ""

if [ "${DATE}" == "" ]; then 
    find -type f -name "*swing_trade_analysis*.txt" -print | xargs grep sts_csv2 | awk -F: '{ print $3 }' | sort -rn
else
    find -type f -name "*swing_trade_analysis*.txt" -print | xargs grep sts_csv2 | awk -F: '{ print $3 }' | grep "${DATE}" | sort -rn
fi

echo ""

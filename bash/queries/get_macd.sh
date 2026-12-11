#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

cd ${HOME}/open_stock_data/all_stocks

echo "MACD CSV1 values"
echo "SYMBOL, Date, MACD, Histogram, Signal, Volume, Open, Close, Low, High"
echo ""

DATE=${1}
if [ "${DATE}" == "" ]; then 
    find -type f -name "*stock_MACD_data_file*.txt" -print | xargs grep macd_csv1 | awk -F: '{ print $3 }' | sort -k4 -rn -t,
else
    find -type f -name "*stock_MACD_data_file*.txt" -print | xargs grep macd_csv1 | awk -F: '{ print $3 }' | grep "${DATE}" | sort -k4 -rn -t,
fi

echo ""

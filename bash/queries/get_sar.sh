#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

cd ${HOME}/open_stock_data/all_stocks

echo "SAR CSV1 values"
echo "SYMBOL, Date, last buy signal date, last buy signal days, last short signal date, last short signal days"
echo ""

DATE=${1}
if [ "${DATE}" == "" ]; then 
    find -type f -name "*stock_SAR_file*.txt" -print | xargs grep sar_csv1 | awk -F: '{ print $3 }' | sort -k4 -rn -t,
else
    find -type f -name "*stock_SAR_file*.txt" -print | xargs grep sar_csv1 | awk -F: '{ print $3 }' | grep "${DATE}" | sort -k4 -rn -t,
fi

echo ""

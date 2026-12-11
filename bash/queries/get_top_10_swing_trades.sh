#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

cd ${HOME}/open_stock_data

DATE=${1}
if [ "${DATE}" == "" ]; then 
    find -type f -name "*swing_trade_analysis*.txt" -print | xargs grep sts_csv2 | awk -F: '{ print $3 }' | sort -rn | uniq | head -n 10
else
    find -type f -name "*swing_trade_analysis*.txt" -print | xargs grep sts_csv2 | awk -F: '{ print $3 }' | grep "${DATE}" | sort -rn | uniq | head -n 10
fi

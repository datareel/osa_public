#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

cd ${HOME}/open_stock_data
find -type f -name "*swing_trade_analysis*.txt" -print | xargs grep sts_csv2 | awk -F: '{ print $3 }' | sort -k 8 -rn

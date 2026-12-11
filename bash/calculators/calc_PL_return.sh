#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

purchase_price=${1}
num_shares=${2}
sale_price=${3}

if [ "${purchase_price}" == "" ]; then
    echo "You must enter the purchase price"
    exit 1
fi

if [ "${num_shares}" == "" ]; then
    echo "You must enter the number of shares purchased"
    exit 1
fi

if [ "${sale_price}" == "" ]; then
    echo "You must enter the sale price"
    exit 1
fi

PL_per_share=$(echo "scale=2; ${sale_price} - ${purchase_price}" | bc -l)
PL_total=$(echo "scale=2; ${PL_per_share} * ${num_shares} " | bc -l)
PL_precent=$(echo "scale=2; ((${sale_price} - ${purchase_price}) / ${purchase_price}) * 100" | bc -l)

echo "Purchase price = ${purchase_price}"
echo "Number of shares = ${num_shares}"
echo "Sale price = ${sale_price}"
echo "Profit/Loss amount = ${PL_total}"
echo "Profit/Loss percent = ${PL_precent}"
echo ""

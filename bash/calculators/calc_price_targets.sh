#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

starting_price=${1}
num_shares=${2}

take_profit_percent=${3}
stop_loss_percent=${4}

if [ "${starting_price}" == "" ]; then
    echo "You must enter the starting_price"
    exit 1
fi

if [ "${num_shares}" == "" ]; then
    echo "You must enter the number of shares"
    exit 1
fi

if [ "${take_profit_percent}" == "" ]; then take_profit_percent="3 5 7 10"; fi
if [ "${stop_loss_percent}" == "" ]; then stop_loss_percent="3 5 7"; fi

cost=$(echo "scale=2; ${starting_price=} * ${num_shares}" | bc -l)

echo ""
echo "Starting price = ${starting_price=} / ${num_shares} costing ${cost}"
for tp in ${take_profit_percent}; do
    take_profit_price=$(echo "scale=2; ((${tp} / 100) * ${starting_price}) + ${starting_price}" | bc -l)
    profit=$(echo "scale=2; (${take_profit_price} - ${starting_price}) * ${num_shares}" | bc -l)
    echo "Take profit price = ${take_profit_price} / ${tp}% gain of ${profit}"
done

for sl in ${stop_loss_percent}; do
    stop_loss_price=$(echo "scale=2; ${starting_price} - ((${sl} / 100) * ${starting_price})" | bc -l)
    loss=$(echo "scale=2; (${stop_loss_price} - ${starting_price}) * ${num_shares}" | bc -l)
    echo "Stop loss price  = ${stop_loss_price} / ${sl}% loss of ${loss}"
done

echo ""

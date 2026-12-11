#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

current_price=$1
if [ "${current_price}" == "" ]; then
    echo "You must enter the current price"
    exit 1
fi

take_profit=$(echo "scale=2; ${current_price} * .1" | bc)
take_profit=$(echo "scale=2; ${current_price} + ${take_profit}" | bc)

stop_loss=$(echo "scale=2; ${current_price} * .07" | bc)
stop_loss=$(echo "scale=2; ${current_price} - ${stop_loss}" | bc)

echo "Current price = ${current_price}"
echo "Take profit price = ${take_profit}"
echo "Stop loss price = ${stop_loss}"

echo ""

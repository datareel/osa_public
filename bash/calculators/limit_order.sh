#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

buying_power=${1}
share_price=${2}
days_to_trade=5
minimum_gain=3
maximum_risk=2


if [ "${buying_power}" == "" ]; then
    echo "You must enter your buying power as the amount of settled cash in your account"
    exit 1
fi

if [ "${share_price}" == "" ]; then
    echo "You must enter the share price as the entry price you are willing to pay"
    exit 1
fi

daily_limit=$(echo "scale=2; ${buying_power} / ${days_to_trade}" | bc -l)
number_of_share_to_buy=$( echo "${daily_limit} / ${share_price}" | bc)
max_loss=$(echo "scale=2; (${maximum_risk} / 100) * ${buying_power}" | bc -l)
min_gain=$(echo "scale=2; (${minimum_gain} / 100) * ${daily_limit}" | bc -l)
stop_loss_price=$(echo "scale=4; ((${number_of_share_to_buy} * ${share_price}) - ${max_loss}) / ${number_of_share_to_buy}" | bc -l)
take_profits_price=$(echo "scale=4; ((${number_of_share_to_buy} * ${share_price}) + ${min_gain}) / ${number_of_share_to_buy}" | bc -l)

echo "Daily limit per trade = ${daily_limit}"
echo "Shares to buy = ${number_of_share_to_buy}"
echo -n 'Minimum gain = $'; echo "${min_gain}"
echo -n 'Maximum loss = $'; echo "${max_loss}"
echo -n 'Stop loss price = $'; echo "${stop_loss_price}"
echo -n 'Take profits price = $'; echo "${take_profits_price}"

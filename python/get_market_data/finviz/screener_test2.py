#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

from finviz.screener import Screener
import time

exchanges = ["exch_amex", "exch_nasd", "exch_nyse" ]

for exchange in exchanges:
    print(f" Requesting data from finviz for {exchange}" )
    filters = [f'"{exchange}"', "geo_usa", "sh_price_u10", "sh_avgvol_o2000"]
    stock_list = Screener(filters=filters, table="Performance", order="ticker")
    print(f"Found {len(stock_list)} {exchange} stocks")
    stock_list.to_csv(f"{exchange}_stocks_under_10_dollar_2M_plus_volume.csv")
    print("Sleeping 2 seconds before next download request")
    time.sleep(2)


#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

from finvizfinance.screener.overview import Overview
import time
import sys

exchanges = ["NASDAQ", "NYSE", "AMEX" ]
count = 1

# Initialize the Finviz Screener Overview module
foverview = Overview()

for exchange in exchanges:
    # filters_dict = {
    #    'Exchange': f"{exchange}",
    #    'Price': 'Under $10',
    #    'Average Volume': 'Over 2M',
    #    'Country': 'USA'
    # }

    filters_dict = {
        'Exchange': f"{exchange}",
    }

    # signal_name = 'Most Active'
    # signal_name = 'Top Losers'
    signal_name = 'Top Gainers'
    
    foverview.set_filter(signal=signal_name, filters_dict=filters_dict)    

    print(f"Requesting data from finviz for {exchange}" )
    df = foverview.screener_view(verbose=1)
    print(f"Found {len(df)} matching stocks.")
    if count == 1:
        print("Creating new CSV output file")
        df.to_csv('finvizfinance_screener_test.csv')
    else:
        print("Appending to existing CSV output file")
        df.to_csv('finvizfinance_screener_test.csv', mode="a", header=False)
    count += 1
    if count == 4: break
    print("Sleeping 2 seconds before next download request")
    time.sleep(2)

sys.exit(0) 

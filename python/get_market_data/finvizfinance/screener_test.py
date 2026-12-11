#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

from finvizfinance.screener.overview import Overview

# Initialize the Finviz Screener Overview module
foverview = Overview()

# Set the filter for the exchange (e.g., 'NASDAQ', 'NYSE', or 'AMEX')
# Define filters: Price under $10 and average volume over 2 million
filters_dict = {
    'Exchange': 'NASDAQ',
    'Price': 'Under $10',
    'Average Volume': 'Over 2M'
}

# Apply the criteria to the screener
foverview.set_filter(filters_dict=filters_dict)

# Download the results into a Pandas DataFrame
print("Requesting data from finviz for NASDAQ exchange")
df = foverview.screener_view(verbose=1)

# Display the first few rows and a list of tickers matching the criteria
print(f"Found {len(df)} matching stocks.")
print(df[['Ticker', 'Company', 'Sector', 'Price', 'Volume']].head())

# Extract a pure list of tickers if needed
ticker_list = df['Ticker'].tolist()
print("\nTicker List:")
print(ticker_list)

# Export to CSV
# df.to_csv('finviz_screener.csv', index=False)
df.to_csv('finvizfinance_screener_test.csv')

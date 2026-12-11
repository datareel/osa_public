# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Alpha Vantage (https://www.alphavantage.co) REST API: free tier (rate limited, ~25 requests/day on
the free key) and paid plans. Scaffold only - not wired into OSA yet. A future provider here would
be a good reliable source of historical OHLC price bars (where yfinance is weakest), behind the same
MarketDataProvider interface as get_market_data/yfinance/provider.py.

Set ALPHAVANTAGE_API_KEY in the environment when this is implemented.
"""

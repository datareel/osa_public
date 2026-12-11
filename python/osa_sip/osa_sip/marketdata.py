# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Market data access for OSA osa_sip.

The yfinance provider now lives in get_market_data/yfinance/provider.py (the single, shared OSA
market-data provider); this module re-exports it so existing imports keep working and the pipeline
can still be handed a different or fake provider in the tests. make_provider() is the one the runs use:
Alpaca SIP first with Yahoo as the automatic backup (get_market_data/alpaca/provider.py), or Yahoo alone
with OSA_MARKET_DATA=yahoo.
"""

from __future__ import annotations

import os
import sys

# get_market_data is a sibling package under python/; make it importable without changing the
# entry scripts or the test runners.
_PYTHON_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PYTHON_DIR not in sys.path:
    sys.path.insert(0, _PYTHON_DIR)

from get_market_data.yfinance.provider import (  # noqa: E402,F401
    DataError, MarketDataProvider, RetryingTicker, TickerData, Throttle, YahooProvider,
    clean_history, with_retries,
)
from get_market_data.alpaca.provider import AlpacaFirstProvider, make_provider, market_data_mode  # noqa: E402,F401

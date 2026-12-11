# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Yahoo Finance news - REMOVED 11/20/2026 (as in PROD e9d376a: "replace yfinance with Alpaca and Finviz"). The name stays
as a disabled framework slot (IMPLEMENTED False, off), so the registry order, settings files and the status lines
are unchanged; it never reads anything. The Alpaca stream and the other APIs cover the same stories.
The key name OSA_YAHOO_NEWS_REMOVED is never set: it only marks the slot as unusable, as in PROD.
"""

from __future__ import annotations

from .framework import Framework


class YahooNews(Framework):
    NAME = 'yahoo'
    TITLE = 'Yahoo Finance news (removed 11/20: no yfinance news)'
    KIND = 'per_symbol'
    KEYS = ('OSA_YAHOO_NEWS_REMOVED',)
    DEFAULTS = {'enabled': False, 'poll_sec': 300, 'slow_poll_sec': 3600, 'rate_per_min': 40, 'max_symbols': 150}
    DOC = "Removed 11/20/2026 (no yfinance news). A disabled slot only."


API = YahooNews

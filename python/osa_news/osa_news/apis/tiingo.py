# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Tiingo news - FRAMEWORK ONLY (IMPLEMENTED False): settings and key names are in place, fetch() is not written yet.
Endpoint: https://api.tiingo.com/tiingo/news?tickers=A,B&startDate=YYYY-MM-DD (Authorization: Token KEY). Needs TIINGO_API_KEY (news needs a paid plan).
"""

from __future__ import annotations

from .framework import Framework


class TiingoNews(Framework):
    NAME = 'tiingo'
    TITLE = 'Tiingo news'
    KIND = 'batch'
    KEYS = ('TIINGO_API_KEY',)
    DEFAULTS = {'enabled': False, 'poll_sec': 300, 'slow_poll_sec': 3600, 'rate_per_min': 30, 'batch_size': 50}
    DOC = """Endpoint: https://api.tiingo.com/tiingo/news?tickers=A,B&startDate=YYYY-MM-DD (Authorization: Token KEY). Needs TIINGO_API_KEY (news needs a paid plan)."""


API = TiingoNews

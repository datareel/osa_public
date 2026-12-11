# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Stocktwits symbol stream - FRAMEWORK ONLY (IMPLEMENTED False): settings and key names are in place, fetch() is not written yet.
Endpoint: https://api.stocktwits.com/api/2/streams/symbol/SYM.json (messages, not news: a chatter count, not headlines). No key; new API registrations are closed.
"""

from __future__ import annotations

from .framework import Framework


class StocktwitsStream(Framework):
    NAME = 'stocktwits'
    TITLE = 'Stocktwits symbol stream'
    KIND = 'per_symbol'
    KEYS = ()
    DEFAULTS = {'enabled': False, 'poll_sec': 600, 'slow_poll_sec': 3600, 'rate_per_min': 30, 'batch_size': 1}
    DOC = """Endpoint: https://api.stocktwits.com/api/2/streams/symbol/SYM.json (messages, not news: a chatter count, not headlines). No key; new API registrations are closed."""


API = StocktwitsStream

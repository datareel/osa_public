# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The OSA news API stack (the same layout as the SIP trader's broker/apis): one module per news source, each
with NAME, TITLE, IMPLEMENTED, KIND (per_symbol | batch | market_wide), KEYS, DEFAULTS and
fetch(symbols, since) -> Result (framework.py). NEWS_API_NAMES lists them in the order the manager polls them;
get(name) builds one with its settings ($OSA_DATA/news/<name>/api_settings.json) and the keys (secrets.py).

Implemented: finviz, nasdaq, sec, sec_filings, wires, nasdaq_halts, google (no key), and with keys
(skipped quietly without them) alpaca, finnhub, alphavantage, marketaux, massive, benzinga, and email (an IMAP
mailbox, off by default: email_imap.py; read only in DEV unless DEV owns the mailbox).
Frameworks only (IMPLEMENTED False, off): polygon, tiingo, webull, stocktwits, and yahoo (removed 11/20/2026 as in
PROD: no yfinance news; the name stays as a disabled slot).
"""

from __future__ import annotations

import importlib

from .framework import ApiError, NewsApi, Result  # noqa: F401

# name -> (module, class)
REGISTRY = {
    'finviz': ('finviz', 'FinvizNews'),
    'benzinga': ('benzinga', 'BenzingaNews'),
    'alpaca': ('alpaca', 'AlpacaNews'),
    'massive': ('massive', 'MassiveNews'),
    'finnhub': ('finnhub', 'FinnhubNews'),
    'marketaux': ('marketaux', 'MarketauxNews'),
    'alphavantage': ('alphavantage', 'AlphaVantageNews'),
    'yahoo': ('yahoo', 'YahooNews'),
    'nasdaq': ('nasdaq', 'NasdaqNews'),
    'sec': ('sec', 'SecCurrent'),
    'sec_filings': ('sec', 'SecFilings'),
    'wires': ('wires', 'PressWires'),
    'nasdaq_halts': ('nasdaq_halts', 'NasdaqHalts'),
    'google': ('google', 'GoogleNews'),
    'polygon': ('polygon', 'PolygonNews'),
    'tiingo': ('tiingo', 'TiingoNews'),
    'webull': ('webull', 'WebullNews'),
    'stocktwits': ('stocktwits', 'StocktwitsStream'),
    'email': ('email_imap', 'EmailNews'),       # 12/02/2026 (prod news_apis.cpp Email): off until configured
}
NEWS_API_NAMES = tuple(REGISTRY)


def api_class(name: str):
    if name not in REGISTRY:
        raise KeyError(f"unknown news API '{name}' (known: {', '.join(NEWS_API_NAMES)})")
    module, cls = REGISTRY[name]
    return getattr(importlib.import_module(f"{__name__}.{module}"), cls)


def get(name: str, **kw) -> NewsApi:
    """The API `name`, with its settings file and the keys (kw: settings, secrets, http, data, clock)."""
    return api_class(name)(**kw)


def all_apis(**kw) -> list:
    return [get(n, **kw) for n in NEWS_API_NAMES]

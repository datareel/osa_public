# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Alpha Vantage news and sentiment, per symbol: https://www.alphavantage.co/query?function=NEWS_SENTIMENT&tickers=SYM
&time_from=YYYYMMDDTHHMM&sort=LATEST&limit=50&apikey=KEY. Several tickers in one request means news about ALL of
them, so it asks one symbol at a time. The free tier allows 25 requests a day: max_requests_per_day 20 (the rest
for checks by hand), polled hourly, so the manager spends it on the most urgent symbols (tiers). Needs
ALPHAVANTAGE_API_KEY; skipped quietly without it. Times (time_published, YYYYMMDDTHHMMSS) are read as US Eastern.
"""

from __future__ import annotations

from ..items import make_item
from .framework import ApiError, NewsApi

URL = 'https://www.alphavantage.co/query'


class AlphaVantageNews(NewsApi):
    NAME = 'alphavantage'
    TITLE = 'Alpha Vantage news and sentiment'
    KIND = 'per_symbol'
    KEYS = ('ALPHAVANTAGE_API_KEY',)
    DEFAULTS = {'poll_sec': 3600, 'slow_poll_sec': 21600, 'rate_per_min': 5, 'max_symbols': 3,
                'max_requests_per_day': 20, 'lookback_hours': 72}
    DOC = 'Needs ALPHAVANTAGE_API_KEY. Free tier: 25 requests a day (max_requests_per_day 20).'

    def fetch_symbol(self, res, symbol, since):
        data = self.get_json(URL, params={'function': 'NEWS_SENTIMENT', 'tickers': symbol, 'sort': 'LATEST',
                                          'limit': 50, 'time_from': since.strftime('%Y%m%dT%H%M'),
                                          'apikey': self.secrets.get('ALPHAVANTAGE_API_KEY')})
        for item in parse(data, symbol):
            res.add(item)


def when(text: str) -> str:
    t = str(text or '')
    return f"{t[0:4]}-{t[4:6]}-{t[6:8]} {t[9:11]}:{t[11:13]}:{t[13:15] or '00'}" if len(t) >= 13 else ''


def parse(data, symbol) -> list:
    if not isinstance(data, dict):
        raise ApiError('alphavantage: unexpected answer')
    if 'feed' not in data:
        raise ApiError(f"alphavantage: {data.get('Information') or data.get('Note') or data.get('Error Message') or data}")
    out = []
    for n in data.get('feed') or []:
        related = [t.get('ticker') for t in n.get('ticker_sentiment') or [] if isinstance(t, dict)]
        if related and symbol.upper() not in [str(t).upper() for t in related]:
            continue
        out.append(make_item('alphavantage', n.get('title'), when(n.get('time_published')), [symbol],
                             url=n.get('url') or '', summary=n.get('summary') or '',
                             publisher=n.get('source') or 'Alpha Vantage'))
    return [i for i in out if i]


API = AlphaVantageNews

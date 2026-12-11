# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Marketaux news, batched: https://api.marketaux.com/v1/news/all?symbols=A,B&filter_entities=true&language=en
&published_after=YYYY-MM-DDTHH:MM&api_token=KEY (JSON: data[] with title, description, snippet, url, source,
published_at, entities[] (symbol, sentiment_score)). The free tier allows 100 requests a day and 3 articles a
request: max_requests_per_day 90, polled every 15 minutes in the fast window on the most urgent symbols. Needs
MARKETAUX_API_TOKEN; skipped quietly without it.
"""

from __future__ import annotations

from ..items import make_item
from .framework import ApiError, NewsApi

URL = 'https://api.marketaux.com/v1/news/all'


class MarketauxNews(NewsApi):
    NAME = 'marketaux'
    TITLE = 'Marketaux news'
    KIND = 'batch'
    KEYS = ('MARKETAUX_API_TOKEN',)
    DEFAULTS = {'poll_sec': 900, 'slow_poll_sec': 7200, 'rate_per_min': 10, 'batch_size': 20, 'max_symbols': 40,
                'max_requests_per_day': 90, 'lookback_hours': 48}
    DOC = 'Needs MARKETAUX_API_TOKEN. Free tier: 100 requests a day (max_requests_per_day 90), 3 articles a request.'

    def fetch_batch(self, res, symbols, since):
        data = self.get_json(URL, params={'symbols': ','.join(symbols), 'filter_entities': 'true', 'language': 'en',
                                          'published_after': since.strftime('%Y-%m-%dT%H:%M'),
                                          'api_token': self.secrets.get('MARKETAUX_API_TOKEN')})
        for item in parse(data, symbols):
            res.add(item)


def parse(data, symbols=()) -> list:
    if not isinstance(data, dict):
        raise ApiError('marketaux: unexpected answer')
    if data.get('error'):
        e = data['error']
        raise ApiError(f"marketaux: {e.get('message') if isinstance(e, dict) else e}")
    wanted = {s.upper() for s in symbols}
    out = []
    for n in data.get('data') or []:
        tickers = [e.get('symbol') for e in n.get('entities') or [] if isinstance(e, dict) and e.get('symbol')]
        tickers = [t for t in tickers if not wanted or str(t).upper() in wanted]
        out.append(make_item('marketaux', n.get('title'), n.get('published_at'), tickers, url=n.get('url') or '',
                             summary=n.get('description') or n.get('snippet') or '',
                             publisher=n.get('source') or 'Marketaux'))
    return [i for i in out if i]


API = MarketauxNews

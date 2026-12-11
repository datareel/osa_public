# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Massive (massive.com) news, per symbol, two endpoints (setting `sources`):

  news      ticker news: https://api.massive.com/v2/reference/news?ticker=SYM&published_utc.gte=ISO&order=desc
            &sort=published_utc&limit=50&apiKey=KEY (results[]: title, publisher.name, published_utc, article_url,
            tickers, description, insights[] with each ticker's sentiment)
  benzinga  Benzinga's newsfeed through Massive (a paid add-on of the Massive account; Benzinga's own news API now
            leads here): https://api.massive.com/benzinga/v2/news?tickers=SYM&published.gte=ISO&sort=published.desc
            &limit=50&apiKey=KEY (results[]: benzinga_id, title, teaser, url, published, channels, tickers). Off
            until the add-on is on the account: add "benzinga" to sources.

Needs MASSIVE_API_KEY; skipped quietly without it. Free tier: 5 requests a minute. Polygon stays its own API
(polygon.py).
"""

from __future__ import annotations

from ..items import iso, make_item
from .benzinga import kind_of
from .framework import ApiError, NewsApi

NEWS_URL = 'https://api.massive.com/v2/reference/news'
BENZINGA_URL = 'https://api.massive.com/benzinga/v2/news'


class MassiveNews(NewsApi):
    NAME = 'massive'
    TITLE = 'Massive news (ticker news; Benzinga news with the add-on)'
    KIND = 'per_symbol'
    KEYS = ('MASSIVE_API_KEY',)
    DEFAULTS = {'poll_sec': 600, 'slow_poll_sec': 3600, 'rate_per_min': 5, 'max_symbols': 25, 'lookback_hours': 72,
                'sources': ['news'], 'sip_direct': False}
    DOC = "Needs MASSIVE_API_KEY. sources: news (ticker news), benzinga (the Benzinga add-on)."

    def fetch_symbol(self, res, symbol, since):
        key = self.secrets.get('MASSIVE_API_KEY')
        sources = [s for s in self.settings.get('sources') or ['news'] if s in ('news', 'benzinga')]
        for i, source in enumerate(sources):
            if i:
                res.requests += 1
            if source == 'news':
                data = self.get_json(NEWS_URL, params={'ticker': symbol, 'published_utc.gte': iso(since),
                                                       'order': 'desc', 'sort': 'published_utc', 'limit': 50,
                                                       'apiKey': key})
                items = parse_news(data, symbol)
            else:
                data = self.get_json(BENZINGA_URL, params={'tickers': symbol, 'published.gte': iso(since),
                                                           'sort': 'published.desc', 'limit': 50, 'apiKey': key})
                items = parse_benzinga(data, symbol)
            for item in items:
                res.add(item)


def _results(data, what):
    if not isinstance(data, dict):
        raise ApiError(f"massive {what}: unexpected answer")
    if data.get('status') in ('ERROR', 'NOT_AUTHORIZED') or ('results' not in data and data.get('error')):
        raise ApiError(f"massive {what}: {data.get('error') or data.get('message') or data.get('status')}")
    return data.get('results') or []


def parse_news(data, symbol) -> list:
    out = []
    for n in _results(data, 'news'):
        pub = n.get('publisher') if isinstance(n.get('publisher'), dict) else {}
        # only the symbol asked about: the tickers list names every company an article mentions
        out.append(make_item('massive', n.get('title'), n.get('published_utc'), [symbol], url=n.get('article_url') or '',
                             summary=n.get('description') or '', publisher=pub.get('name') or 'Massive'))
    return [i for i in out if i]


def parse_benzinga(data, symbol) -> list:
    out = []
    for n in _results(data, 'benzinga'):
        out.append(make_item('massive', n.get('title'), n.get('published'), [symbol], url=n.get('url') or '',
                             summary=n.get('teaser') or '', publisher='Benzinga',
                             kind=kind_of(n.get('channels'))))
    return [i for i in out if i]


API = MassiveNews

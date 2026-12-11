# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Benzinga news API (batch): https://api.benzinga.com/api/v2/news?token=KEY&tickers=A,B&pageSize=100
&displayOutput=abstract&dateFrom=YYYY-MM-DD (JSON). Needs BENZINGA_API_KEY; skipped quietly without it. Benzinga
channels mark analyst actions and press releases.
"""

from __future__ import annotations

from ..items import make_item
from .framework import ApiError, NewsApi

URL = 'https://api.benzinga.com/api/v2/news'


class BenzingaNews(NewsApi):
    NAME = 'benzinga'
    TITLE = 'Benzinga news API'
    KIND = 'batch'
    KEYS = ('BENZINGA_API_KEY',)
    DEFAULTS = {'poll_sec': 60, 'slow_poll_sec': 900, 'rate_per_min': 30, 'batch_size': 50, 'max_symbols': 500,
                'sip_direct': True}
    DOC = 'Needs BENZINGA_API_KEY.'

    def fetch_batch(self, res, symbols, since):
        data = self.get_json(URL, params={'token': self.secrets.get('BENZINGA_API_KEY'), 'tickers': ','.join(symbols),
                                          'pageSize': 100, 'displayOutput': 'abstract',
                                          'dateFrom': since.strftime('%Y-%m-%d')})
        for item in parse(data, symbols):
            res.add(item)


def kind_of(channels) -> str:
    names = ' '.join(str(c.get('name', '') if isinstance(c, dict) else c) for c in channels or []).lower()
    if 'analyst' in names or 'price target' in names or 'upgrades' in names or 'downgrades' in names:
        return 'analyst'
    if 'press release' in names:
        return 'press_release'
    return 'news'


def parse(data, symbols=()) -> list:
    if isinstance(data, dict):
        if data.get('error') or data.get('message'):
            raise ApiError(f"benzinga: {data.get('error') or data.get('message')}")
        data = data.get('data') or data.get('news') or []
    wanted = {s.upper() for s in symbols}
    out = []
    for n in data or []:
        if not isinstance(n, dict):
            continue
        tickers = [s.get('name') if isinstance(s, dict) else s for s in n.get('stocks') or []]
        tickers = [t for t in tickers if t and (not wanted or str(t).upper() in wanted)]
        out.append(make_item('benzinga', n.get('title'), n.get('created'), tickers, url=n.get('url') or '',
                             summary=n.get('teaser') or '', publisher='Benzinga', kind=kind_of(n.get('channels'))))
    return [i for i in out if i]


API = BenzingaNews

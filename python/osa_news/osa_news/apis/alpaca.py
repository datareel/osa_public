# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Alpaca market data news API (Benzinga sourced, batch): https://data.alpaca.markets/v1beta1/news?symbols=A,B
&start=ISO&limit=50&sort=desc (JSON). Needs APCA_API_KEY_ID and APCA_API_SECRET_KEY (sent as headers, never in
the URL); skipped quietly without them.
"""

from __future__ import annotations

from ..items import iso, make_item
from .framework import ApiError, NewsApi

URL = 'https://data.alpaca.markets/v1beta1/news'


class AlpacaNews(NewsApi):
    NAME = 'alpaca'
    TITLE = 'Alpaca news API'
    KIND = 'batch'
    KEYS = ('APCA_API_KEY_ID', 'APCA_API_SECRET_KEY')
    DEFAULTS = {'poll_sec': 60, 'slow_poll_sec': 900, 'rate_per_min': 60, 'batch_size': 30, 'max_symbols': 500,
                'sip_direct': True, 'pages': 2}
    DOC = 'Needs APCA_API_KEY_ID and APCA_API_SECRET_KEY.'

    def fetch_batch(self, res, symbols, since):
        headers = {'APCA-API-KEY-ID': self.secrets.get('APCA_API_KEY_ID'),
                   'APCA-API-SECRET-KEY': self.secrets.get('APCA_API_SECRET_KEY')}
        params = {'symbols': ','.join(symbols), 'start': iso(since), 'limit': 50, 'sort': 'desc',
                  'include_content': 'false'}
        for page in range(max(1, int(self.settings.get('pages') or 1))):
            data = self.get_json(URL, headers=headers, params=params)
            items, token = parse(data, symbols)
            for item in items:
                res.add(item)
            if not token:
                break
            params = {**params, 'page_token': token}
            res.requests += 1


def parse(data, symbols=()) -> tuple:
    if not isinstance(data, dict):
        raise ApiError('alpaca: unexpected answer')
    if data.get('message') and 'news' not in data:
        raise ApiError(f"alpaca: {data['message']}")
    wanted = {s.upper() for s in symbols}
    out = []
    for n in data.get('news') or []:
        tickers = [t for t in n.get('symbols') or [] if not wanted or t.upper() in wanted]
        source = (n.get('source') or 'alpaca').strip()
        out.append(make_item('alpaca', n.get('headline'), n.get('created_at'), tickers, url=n.get('url') or '',
                             summary=n.get('summary') or '', publisher=source.title() if source.islower() else source))
    return [i for i in out if i], data.get('next_page_token')


API = AlpacaNews

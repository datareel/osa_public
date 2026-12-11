# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Nasdaq.com news by symbol (JSON): https://api.nasdaq.com/api/news/topic/articlebysymbol?q=sym|stocks&offset=0
&limit=20&fallback=true. The API answers only with a browser User-Agent. Rows carry the date and an "ago" text
("23 hours ago"); the time is taken from the "ago" text, else the date at 00:00 ET (never newer than it was).
"""

from __future__ import annotations

import datetime
import re

from ..items import make_item, parse_time
from .framework import ApiError, NewsApi

URL = 'https://api.nasdaq.com/api/news/topic/articlebysymbol'
SITE = 'https://www.nasdaq.com'


class NasdaqNews(NewsApi):
    NAME = 'nasdaq'
    TITLE = 'Nasdaq.com news'
    KIND = 'per_symbol'
    DEFAULTS = {'poll_sec': 600, 'slow_poll_sec': 3600, 'rate_per_min': 20, 'max_symbols': 100, 'limit': 20}

    def fetch_symbol(self, res, symbol, since):
        data = self.get_json(URL, headers={'Origin': SITE, 'Referer': SITE + '/'},
                             params={'q': f"{symbol.lower()}|stocks", 'offset': 0,
                                     'limit': int(self.settings.get('limit') or 20), 'fallback': 'true'})
        for item in parse(data, symbol, self.clock()):
            res.add(item)


AGO = re.compile(r'(\d+)\s+(minute|min|hour|hr|day|week)s?\s+ago', re.IGNORECASE)
UNIT = {'minute': 60, 'min': 60, 'hour': 3600, 'hr': 3600, 'day': 86400, 'week': 7 * 86400}


def when(row, now):
    m = AGO.search(row.get('ago') or '')
    if m:
        return now - datetime.timedelta(seconds=int(m.group(1)) * UNIT[m.group(2).lower()])
    return parse_time(row.get('created'))


def parse(data, symbol, now) -> list:
    if not isinstance(data, dict):
        raise ApiError('nasdaq: unexpected answer')
    status = data.get('status') or {}
    if status.get('rCode') not in (None, 200) and not data.get('data'):
        raise ApiError(f"nasdaq: {status.get('bCodeMessage') or status}")
    out = []
    for row in ((data.get('data') or {}).get('rows') or []):
        # only the symbol asked about: the related symbols are often whole sectors (checked 10/31: 26 symbols
        # asked gave 409 "related" tickers)
        symbols = [symbol]
        url = row.get('url') or ''
        if url.startswith('/'):
            url = SITE + url
        out.append(make_item('nasdaq', row.get('title'), when(row, now), symbols, url=url,
                             publisher=row.get('publisher') or 'Nasdaq'))
    return [i for i in out if i]


API = NasdaqNews

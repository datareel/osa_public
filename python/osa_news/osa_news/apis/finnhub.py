# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Finnhub company news, per symbol: https://finnhub.io/api/v1/company-news?symbol=SYM&from=YYYY-MM-DD&to=YYYY-MM-DD
&token=KEY (JSON list: headline, summary, url, source, datetime (Unix), related, category). Free tier: 60 requests a
minute. Needs FINNHUB_API_KEY; skipped quietly without it. The key goes only in the request URL and is redacted
from every error.
"""

from __future__ import annotations

import datetime

from ..items import make_item
from .framework import ApiError, NewsApi

URL = 'https://finnhub.io/api/v1/company-news'


class FinnhubNews(NewsApi):
    NAME = 'finnhub'
    TITLE = 'Finnhub company news'
    KIND = 'per_symbol'
    KEYS = ('FINNHUB_API_KEY',)
    DEFAULTS = {'poll_sec': 600, 'slow_poll_sec': 3600, 'rate_per_min': 50, 'max_symbols': 150, 'lookback_hours': 72,
                'sip_direct': True}
    DOC = 'Needs FINNHUB_API_KEY (free tier 60 requests a minute).'

    def fetch_symbol(self, res, symbol, since):
        today = self.clock().date() + datetime.timedelta(days=1)
        data = self.get_json(URL, params={'symbol': symbol, 'from': since.strftime('%Y-%m-%d'),
                                          'to': today.strftime('%Y-%m-%d'), 'token': self.secrets.get('FINNHUB_API_KEY')})
        for item in parse(data, symbol):
            res.add(item)


def parse(data, symbol) -> list:
    if isinstance(data, dict):
        raise ApiError(f"finnhub: {data.get('error') or data}")
    out = []
    for n in data or []:
        if not isinstance(n, dict):
            continue
        out.append(make_item('finnhub', n.get('headline'), n.get('datetime'), [symbol], url=n.get('url') or '',
                             summary=n.get('summary') or '', publisher=n.get('source') or 'Finnhub'))
    return [i for i in out if i]


API = FinnhubNews

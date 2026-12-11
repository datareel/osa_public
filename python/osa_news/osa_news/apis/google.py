# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Google News RSS search, per symbol, for the symbols nothing else covered: the manager only asks it about watched
symbols with no item in the store for `only_uncovered_hours` (default 72). https://news.google.com/rss/search?q=
"SYM"+stock+when:7d&hl=en-US&gl=US&ceid=US:en. Titles end in " - Publisher" (removed; the publisher is kept). A search on a short ticker (MA, RSI, BAND)
also finds stories about other things, so an item is kept only when its headline names the ticker as a word
(require_symbol, default on; checked 10/31: 964 items for 26 symbols without it).
"""

from __future__ import annotations

import re

from ..items import make_item
from .framework import NewsApi, parse_feed

URL = 'https://news.google.com/rss/search'


class GoogleNews(NewsApi):
    NAME = 'google'
    TITLE = 'Google News RSS search (symbols nothing else covered)'
    KIND = 'per_symbol'
    DEFAULTS = {'poll_sec': 1800, 'slow_poll_sec': 21600, 'rate_per_min': 10, 'max_symbols': 40,
                'only_uncovered_hours': 72, 'when_days': 7, 'require_symbol': True}

    def fetch_symbol(self, res, symbol, since):
        q = f'"{symbol}" stock when:{int(self.settings.get("when_days") or 7)}d'
        body = self.get(URL, params={'q': q, 'hl': 'en-US', 'gl': 'US', 'ceid': 'US:en'})
        for item in parse(body, symbol, bool(self.settings.get('require_symbol', True))):
            res.add(item)


def parse(body: bytes, symbol: str, require_symbol: bool = True) -> list:
    out = []
    word = re.compile(r'(?<![A-Za-z0-9])' + re.escape(symbol.upper()) + r'(?![A-Za-z0-9])')
    for e in parse_feed(body):
        title = e.get('title') or ''
        publisher = e.get('source') or ''
        if publisher and title.endswith(' - ' + publisher):
            title = title[:-len(publisher) - 3]
        if require_symbol and not word.search(title):
            continue
        out.append(make_item('google', title, e.get('time'), [symbol], url=e.get('link', ''), publisher=publisher))
    return [i for i in out if i]


API = GoogleNews

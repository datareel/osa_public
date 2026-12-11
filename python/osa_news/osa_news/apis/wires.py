# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Press release wires (market wide RSS): PR Newswire, Business Wire, GlobeNewswire, Accesswire (setting `feeds`:
{name: url}; an empty url is skipped). A release becomes an item of every ticker it names the way releases do,
"(NASDAQ: XYZ)", "NYSE: ABC", "(OTCQB: DEF)". Releases naming no listed ticker are dropped. Checked 2026-10-31:
PR Newswire and Business Wire answer; GlobeNewswire answers 403 Access Denied to programs from this network, and
Accesswire's public RSS address is unknown (left empty) - both are read when a working address is set.
"""

from __future__ import annotations

import re

from ..items import make_item
from .framework import NewsApi, parse_feed

FEEDS = {
    'PR Newswire': 'https://www.prnewswire.com/rss/news-releases-list.rss',
    'Business Wire': 'https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJeGVtRWA==',
    'GlobeNewswire': ('https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/'
                      'GlobeNewswire%20-%20News%20about%20Public%20Companies'),
    'Accesswire': '',
}
EXCHANGES = r'(?:NASDAQ(?:\s*(?:GS|GM|CM))?|NYSE(?:\s*(?:American|MKT|Arca))?|AMEX|NYSEAMERICAN|CBOE|OTC(?:QB|QX|\s*Pink)?|OTC\s*Markets)'
TICKER_RE = re.compile(r'\b' + EXCHANGES + r'\s*:\s*\$?([A-Z][A-Z0-9]{0,4}(?:\.[A-Z])?)\b', re.IGNORECASE)


def tickers_in(text: str) -> list:
    out = []
    for m in TICKER_RE.finditer(text or ''):
        t = m.group(1).upper()
        if t not in out:
            out.append(t)
    return out


class PressWires(NewsApi):
    NAME = 'wires'
    TITLE = 'Press release wires (PR Newswire, Business Wire, GlobeNewswire, Accesswire)'
    KIND = 'market_wide'
    DEFAULTS = {'poll_sec': 30, 'slow_poll_sec': 900, 'rate_per_min': 30, 'feeds': FEEDS}

    def fetch_market(self, res, since):
        feeds = [(n, u) for n, u in (self.settings.get('feeds') or {}).items() if u]
        for i, (name, url) in enumerate(feeds):
            if i:
                res.requests += 1
            try:
                body = self.get(url, headers={'Accept': 'application/rss+xml, application/xml, text/xml'})
                for item in parse(body, name):
                    res.add(item)
            except Exception as error:          # noqa: BLE001 - one wire failing leaves the others
                res.errors.append((name, self.redact(f"{type(error).__name__}: {error}")))


def parse(body: bytes, wire: str) -> list:
    out = []
    for e in parse_feed(body):
        text = f"{e.get('title', '')} {e.get('summary', '')}"
        symbols = tickers_in(text) + [t for c in e.get('categories') or [] for t in tickers_in(c)]
        if not symbols:
            continue
        out.append(make_item('wires', e.get('title'), e.get('time'), symbols, url=e.get('link', ''),
                             summary=e.get('summary', ''), publisher=wire, kind='press_release'))
    return [i for i in out if i]


API = PressWires

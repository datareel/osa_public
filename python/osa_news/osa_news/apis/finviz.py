# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Finviz Elite news export (CSV), batched: https://elite.finviz.com/news_export.ashx?v=3&t=SYM1,SYM2&auth=TOKEN

Columns Title, Source, Date (US Eastern), Url, Category, Ticker. One export holds the newest 100 headlines of
the whole batch, so batches stay small (batch_size 10) to keep every symbol's recent news in it. The token is
the Finviz Elite token the SIP screens use (FINVIZ_AUTH_TOKEN); it goes only into the request URL and is
redacted from every error.
"""

from __future__ import annotations

import csv
import io

from ..items import make_item
from .framework import ApiError, NewsApi

URL = 'https://elite.finviz.com/news_export.ashx'


class FinvizNews(NewsApi):
    NAME = 'finviz'
    TITLE = 'Finviz Elite news export'
    KIND = 'batch'
    KEYS = ('FINVIZ_AUTH_TOKEN',)
    DEFAULTS = {'poll_sec': 60, 'slow_poll_sec': 1800, 'rate_per_min': 30, 'batch_size': 10, 'max_symbols': 400,
                'timeout_sec': 30, 'sip_direct': True}
    DOC = 'Needs FINVIZ_AUTH_TOKEN (Finviz Elite).'

    def fetch_batch(self, res, symbols, since):
        body = self.get(URL, params={'v': '3', 't': ','.join(symbols), 'auth': self.secrets.get('FINVIZ_AUTH_TOKEN')})
        for item in parse(body, symbols, since):
            res.add(item)


def parse(body: bytes, symbols=(), since=None) -> list:
    text = body.decode('utf-8-sig', errors='replace')
    if text.lstrip().startswith('<'):
        raise ApiError('finviz: an HTML page instead of the CSV export (token expired or not Elite?)')
    wanted = {s.upper() for s in symbols}
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        tickers = [t.strip().upper() for t in (row.get('Ticker') or '').split(',') if t.strip()]
        if wanted:
            tickers = [t for t in tickers if t in wanted] if tickers else (sorted(wanted) if len(wanted) == 1 else [])
        item = make_item('finviz', row.get('Title'), row.get('Date'), tickers, url=row.get('Url') or '',
                         publisher=row.get('Source') or '',
                         kind='press_release' if (row.get('Category') or '').lower() == 'press release' else 'news')
        if item and (since is None or item['time'] >= since.strftime('%Y-%m-%dT%H:%M:%SZ')):
            out.append(item)
    return out


API = FinvizNews

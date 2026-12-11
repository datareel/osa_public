# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
SEC EDGAR filings, two APIs:

  sec          market wide: the "latest filings" Atom feed of each form (8-K, 6-K, S-1, S-3, 424B*, SC 13D/G),
               every poll; a filing becomes an item of the company's ticker (SEC company_tickers.json, cached
               a day in $OSA_DATA/db/news/sec/company_tickers.json, news/sec before the migration). Tickers it names join the manager's watch list.
  sec_filings  per symbol: data.sec.gov/submissions/CIK##########.json, the company's recent filings of the
               same forms (catches what came out while the manager was not running).

The SEC asks every program for a User-Agent naming the operator and a contact e-mail ("Name admin@example.com")
and at most 10 requests a second: set `user_agent` in $OSA_DATA/news/sec/api_settings.json (and sec_filings) or
OSA_SEC_USER_AGENT; without one both are skipped (the SEC answers 403).
"""

from __future__ import annotations

import datetime
import json
import os
import re
import time

from .. import paths
from ..items import make_item
from .framework import ApiError, NewsApi, parse_feed

CURRENT_URL = 'https://www.sec.gov/cgi-bin/browse-edgar'
TICKERS_URL = 'https://www.sec.gov/files/company_tickers.json'
SUBMISSIONS_URL = 'https://data.sec.gov/submissions/CIK{cik:010d}.json'
FORMS = ['8-K', '6-K', 'S-1', 'S-3', '424B', 'SC 13D', 'SC 13G']
FORM_RE = r'^(8-K|6-K|S-1|S-3|424B\d?|SC 13[DG])(/A)?$'
ITEM_TEXT = {
    '1.01': 'material agreement', '1.02': 'agreement ended', '1.03': 'bankruptcy', '2.01': 'acquisition or sale',
    '2.02': 'results of operations', '2.03': 'new debt', '2.04': 'debt acceleration', '2.05': 'restructuring costs',
    '2.06': 'impairment', '3.01': 'delisting notice', '3.02': 'unregistered share sale', '3.03': 'holder rights changed',
    '4.01': 'auditor change', '4.02': 'restatement', '5.01': 'change in control', '5.02': 'officer or director change',
    '5.03': 'charter or bylaws change', '5.07': 'shareholder vote', '7.01': 'Reg FD disclosure', '8.01': 'other events',
    '9.01': 'exhibits',
}
ITEM_TAGS = {'2.02': ['Earnings'], '1.01': ['Product'], '2.01': ['M&A'], '5.01': ['M&A'], '5.02': ['Management'],
             '3.01': ['Regulatory'], '4.02': ['Regulatory'], '1.03': ['Legal'], '2.03': ['Capital'],
             '3.02': ['Capital', 'Offering']}


def form_tags(form: str, items=()) -> list:
    form = (form or '').upper()
    tags = []
    if form.startswith(('S-1', 'S-3', '424B1', '424B3', '424B4', '424B5')):
        tags += ['Capital', 'Offering']
    elif form.startswith('424B'):       # 424B2: mostly banks' structured notes, not a stock offering
        tags.append('Capital')
    if form.startswith('SC 13'):
        tags.append('13D')
    for i in items:
        for t in ITEM_TAGS.get(i, []):
            if t not in tags:
                tags.append(t)
    return tags


class SecBase(NewsApi):
    KEYS = ()

    def user_agent(self) -> str:
        return (self.settings.get('user_agent') or self.secrets.get('OSA_SEC_USER_AGENT') or '').strip()

    def configured(self) -> str:
        ua = self.user_agent()
        if not ua or '@' not in ua:
            return "no user_agent with a contact e-mail (the SEC requires one): set it in api_settings.json"
        return ''

    def tickers_file(self) -> str:
        # db/news/sec (install 2026-11-02n), news/sec before the migration; api_settings.json stays in api_dir('sec')
        return os.path.join(paths.sec_root(self.data), 'company_tickers.json')

    def cik_map(self) -> dict:
        """{cik int: ticker} and {ticker: cik}, from company_tickers.json, downloaded again after a day."""
        path = self.tickers_file()
        data = None
        try:
            if time.time() - os.path.getmtime(path) < 86400:
                with open(path, encoding='utf-8') as handle:
                    data = json.load(handle)
        except (OSError, ValueError):
            data = None
        if data is None:
            try:
                data = json.loads(self.get(TICKERS_URL).decode('utf-8'))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path + '.tmp', 'w', encoding='utf-8') as handle:
                    json.dump(data, handle)
                os.replace(path + '.tmp', path)
            except Exception:                   # noqa: BLE001 - an old copy is better than none
                try:
                    with open(path, encoding='utf-8') as handle:
                        data = json.load(handle)
                except (OSError, ValueError):
                    raise ApiError('sec: no company_tickers.json') from None
        by_cik, by_ticker = {}, {}
        for row in (data.values() if isinstance(data, dict) else data):
            try:
                cik, ticker = int(row['cik_str']), str(row['ticker']).upper()
            except (KeyError, TypeError, ValueError):
                continue
            by_cik.setdefault(cik, ticker)      # the first listed (main) class
            by_ticker[ticker] = cik
        return {'cik': by_cik, 'ticker': by_ticker}


class SecCurrent(SecBase):
    NAME = 'sec'
    TITLE = 'SEC EDGAR latest filings (market wide)'
    KIND = 'market_wide'
    DEFAULTS = {'poll_sec': 30, 'slow_poll_sec': 900, 'rate_per_min': 120, 'timeout_sec': 30, 'user_agent': '',
                'forms': FORMS, 'count': 100}
    DOC = "user_agent: 'Name contact@example.com' (required by the SEC)."

    def fetch_market(self, res, since):
        ciks = self.cik_map()['cik']
        for form in self.settings.get('forms') or FORMS:
            body = self.get(CURRENT_URL, params={'action': 'getcurrent', 'type': form, 'company': '', 'dateb': '',
                                                 'owner': 'include', 'start': 0,
                                                 'count': int(self.settings.get('count') or 100), 'output': 'atom'})
            res.requests += 1
            for item in parse_current(body, ciks):
                res.add(item)
        res.requests -= 1


TITLE_RE = re.compile(r'^(?P<form>.+?) - (?P<name>.+?) \((?P<cik>\d{10})\) \((?P<role>[^)]+)\)')


def parse_current(body: bytes, ciks: dict) -> list:
    out = []
    for e in parse_feed(body):
        m = TITLE_RE.match(e.get('title') or '')
        if not m:
            continue
        form = m.group('form').strip()
        if not re.match(FORM_RE, form.upper()):
            continue
        ticker = ciks.get(int(m.group('cik')))
        if not ticker:
            continue
        summary = re.sub(r'<[^>]+>', ' ', e.get('summary') or '')
        items = re.findall(r'Item (\d\.\d\d)', summary)
        what = ', '.join(ITEM_TEXT.get(i, f"item {i}") for i in items if i != '9.01')
        title = f"{form} {m.group('name').title()}" + (f": {what}" if what else '')
        out.append(make_item('sec', title, e.get('time'), [ticker], url=e.get('link', ''),
                             summary=' '.join(summary.split()), publisher='SEC EDGAR', kind='filing',
                             tags=form_tags(form, items), extra={'form': form, 'role': m.group('role')}))
    return [i for i in out if i]


class SecFilings(SecBase):
    NAME = 'sec_filings'
    TITLE = 'SEC EDGAR company filings (per symbol)'
    KIND = 'per_symbol'
    DEFAULTS = {'poll_sec': 1800, 'slow_poll_sec': 21600, 'rate_per_min': 300, 'max_symbols': 300, 'timeout_sec': 30,
                'user_agent': '', 'lookback_hours': 168}
    DOC = "user_agent: 'Name contact@example.com' (required by the SEC)."

    def user_agent(self) -> str:
        if self.settings.get('user_agent'):
            return self.settings['user_agent'].strip()
        from .framework import load_settings
        return (load_settings('sec', SecCurrent.DEFAULTS, self.data).get('user_agent')
                or self.secrets.get('OSA_SEC_USER_AGENT') or '').strip()

    def fetch(self, symbols=(), since=None):
        self._ciks = self.cik_map()['ticker']
        return super().fetch(symbols, since)

    def fetch_symbol(self, res, symbol, since):
        cik = self._ciks.get(symbol.upper().replace('.', '-')) or self._ciks.get(symbol.upper())
        if not cik:
            return                                  # not an SEC registrant (a fund, a foreign listing)
        data = json.loads(self.get(SUBMISSIONS_URL.format(cik=cik)).decode('utf-8'))
        for item in parse_submissions(data, symbol, cik, since):
            res.add(item)


def parse_submissions(data, symbol, cik, since) -> list:
    recent = ((data or {}).get('filings') or {}).get('recent') or {}
    forms = recent.get('form') or []
    out = []
    for i, form in enumerate(forms):
        if not re.match(FORM_RE, str(form).upper()):
            continue
        accepted = (recent.get('acceptanceDateTime') or [''] * len(forms))[i]
        when = accepted or (recent.get('filingDate') or [''] * len(forms))[i]
        if since is not None and when and when[:10] < since.strftime('%Y-%m-%d'):
            continue
        items = [x.strip() for x in str((recent.get('items') or [''] * len(forms))[i] or '').split(',') if x.strip()]
        acc = (recent.get('accessionNumber') or [''] * len(forms))[i]
        doc = (recent.get('primaryDocument') or [''] * len(forms))[i]
        url = (f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}" if acc and doc else '')
        what = ', '.join(ITEM_TEXT.get(x, f"item {x}") for x in items if x != '9.01')
        title = f"{form} {(data.get('name') or symbol).title()}" + (f": {what}" if what else '')
        # acceptanceDateTime is UTC ('2026-10-30T16:05:12.000Z'); a bare filing date is US Eastern
        out.append(make_item('sec_filings', title, when, [symbol], url=url, publisher='SEC EDGAR', kind='filing',
                             tags=form_tags(form, items), extra={'form': form}))
    return [i for i in out if i]


API = SecCurrent
APIS = (SecCurrent, SecFilings)

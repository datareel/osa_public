# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
SIP's news, from the OSA news stack (python/osa_news) instead of yfinance Ticker.news (empty for every stock
since about 2026-10-16).

NewsStackProvider wraps the market data provider: ticker(symbol).news answers in the layout get_catalysts
reads, from
  - the news database ($OSA_DATA/news, osa_news.reader) when the news manager is running and polled the
    symbol in the last 20 minutes (no request at all), else
  - a direct fetch through the stack (only the APIs with sip_direct: Finviz, Yahoo, Benzinga / Alpaca with
    keys), whose answer is kept 15 minutes in $OSA_DATA/var/osa_sip/cache/news_stack (the SIP disk cache;
    OSA_SIP_CACHE=off turns it off; the C++ driver's <symbol>.json record of the same entry is read too, the newer
    of the two) and written to the news database for TAM, FAM and the next runs.
prefetch_news(symbols) does the direct fetch of every uncovered symbol of a run at once (batched) before the
analysis. Everything else passes through to the wrapped provider. The snapshot recorder sits on top, so
shadow runs replay the news a run read.

OSA_SIP_NEWS=off reads no news; OSA_SIP_NEWS=yahoo reads no news either (osa_prod's driver passes news_mode and its
inputs gather reads news only for 'stack': yfinance Ticker.news has been empty since about 2026-10-16; the disabled
slot, as osa_news). Any other word is 'stack'.

Subjects (11/10): the news database files an item under every symbol it names, but its 'subjects' (osa_news
subject.py) are the symbols it is ABOUT. news(symbol) marks an item whose subjects leave the symbol out with
'context': True (a mention only: another company's story naming the ticker); get_catalysts leaves those out of
the catalysts, so the counts, the tags, Latest_News and the catalyst score read only the symbol's own news, and
run_inputs counts them as news_context_count (not scored). An item with no 'subjects' (stored before subjects)
counts as before; mark() counts those (news_subjects['no_subjects'], logged once a run by log_subjects).
The C++ inputs gather applies the same rule (cpp/osa_fetch/news_db.h split_subjects).
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

log = logging.getLogger('osa_sip.news_source')

_PYTHON = Path(__file__).resolve().parents[2]
if str(_PYTHON / 'osa_news') not in sys.path:
    sys.path.insert(0, str(_PYTHON / 'osa_news'))

# the news ratings (osa_news/rating.py), kept here so SIP needs no import for them
SCORES = {'explode': 3, 'up_lot': 2, 'up_little': 1, 'down_little': -1, 'down_lot': -2, 'dumped': -3}
UP_RATINGS = ('explode', 'up_lot')          # hot picks
DOWN_RATINGS = ('down_lot', 'dumped')       # kept off the long lists

NEWS_DAYS = 7               # what a symbol's news answer holds (get_catalysts keeps news_days of it)
DIRECT_BUDGET_SEC = 30      # a run's direct fetch waits this long at most
DIRECT_PER_SYMBOL = 30      # per-symbol APIs (one request a symbol) get the run's first 30 symbols
CACHE_KIND = 'news_stack'


def mode(env=None) -> str:
    env = os.environ if env is None else env
    m = env.get('OSA_SIP_NEWS', 'stack').strip().lower()
    return m if m in ('stack', 'yahoo', 'off') else 'stack'


def as_yahoo(items) -> list:
    """News items in the flat layout get_catalysts reads (plus apis, kind and tags)."""
    from osa_news.items import parse_iso
    out = []
    for i in items:
        ts = parse_iso(i.get('time'))
        if ts is None:
            continue
        o = {'title': i.get('title', ''), 'providerPublishTime': int(ts.timestamp()),
             'publisher': i.get('publisher', ''), 'link': i.get('url', ''), 'apis': list(i.get('apis') or []),
             'kind': i.get('kind', 'news'), 'tags': list(i.get('tags') or []), 'rating': i.get('rating', '')}
        if isinstance(i.get('subjects'), list):
            o['subjects'] = list(i['subjects'])
        out.append(o)
    return out


def about(symbol: str, item) -> bool | None:
    """True: the item is about the symbol (in its subjects); False: it only mentions it; None: no subjects known
    (an item stored before subjects: counted as before)."""
    subj = item.get('subjects') if isinstance(item, dict) else None
    if not isinstance(subj, list):
        return None
    return str(symbol).upper() in {str(x).upper() for x in subj}


def mark(symbol: str, items, counts: dict | None = None) -> list:
    """The items with 'context': True on each one whose subjects leave the symbol out (get_catalysts skips them)."""
    out = []
    for i in items or []:
        if not isinstance(i, dict):
            out.append(i)
            continue
        a = about(symbol, i)
        i = dict(i)
        i.pop('context', None)
        if a is False:
            i['context'] = True
        if counts is not None:
            counts['about' if a else 'context' if a is False else 'no_subjects'] += 1
        out.append(i)
    return out


def context_count(items) -> int:
    """The mention-only items of a news answer (news_context_count: context, never scored)."""
    return sum(1 for i in items or [] if isinstance(i, dict) and i.get('context') is True)


class NewsTicker:
    def __init__(self, ticker, symbol: str, owner: 'NewsStackProvider'):
        self._ticker, self._symbol, self._owner = ticker, symbol, owner

    def __getattr__(self, name):
        if name == 'news':
            return self._owner.news(self._symbol)
        return getattr(self._ticker, name)


class NewsStackProvider:
    def __init__(self, provider, data_root, cache=None, clock=time.time, coverage=None, fetcher=None, store=None):
        self._provider = provider
        # the news database is shared market data: a dev core reads production's (OSA_CORE_MAIN_DATA)
        self.data = os.environ.get('OSA_CORE_MAIN_DATA') or str(data_root)
        self.cache = cache
        self.clock = clock
        self._coverage = coverage
        self._fetcher = fetcher
        self._store = store
        self.news_hits = {'store': 0, 'cache': 0, 'fetched': 0}
        self.news_subjects = {'about': 0, 'context': 0, 'no_subjects': 0}

    def __getattr__(self, name):
        return getattr(self._provider, name)

    def ticker(self, symbol):
        return NewsTicker(self._provider.ticker(symbol), symbol, self)

    # ---- where a symbol's news comes from ----
    def coverage(self):
        if self._coverage is None:
            from osa_news.reader import Coverage
            self._coverage = Coverage(self.data)
        return self._coverage

    def store(self):
        if self._store is None:
            from osa_news import paths
            from osa_news.store import Store
            self._store = Store(paths.news_root(self.data))
        return self._store

    def cached(self, symbol):
        if self.cache is None:
            return None
        hit = self.cache.get(CACHE_KIND, symbol)
        jhit = self.cached_json(symbol)
        if jhit is not None and (hit is None or jhit[0] > hit[0]):
            hit = jhit                  # the C++ driver's record is the newer one
        if hit and 0 <= self.clock() - hit[0] < 15 * 60:
            return hit[1]
        return None

    def cached_json(self, symbol):
        """(fetched, items) of the C++ driver's record of the same entry, <cache>/news_stack/<symbol>.json
        ({"fetched": seconds, "value": [items]}, osa_prod's osa_sip_driver), or None (missing, unreadable, not a
        record). The gather reads the newer of the two (osa_prod sip_inputs.h cached_news)."""
        root = getattr(self.cache, 'root', None)
        if root is None:
            return None
        import json
        from .datacache import _safe
        try:
            rec = json.loads((Path(root) / CACHE_KIND / f"{_safe(symbol)}.json").read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        if not isinstance(rec, dict) or not isinstance(rec.get('fetched'), (int, float)) or \
                isinstance(rec.get('fetched'), bool) or not isinstance(rec.get('value'), list):
            return None
        return float(rec['fetched']), rec['value']

    def fetch(self, symbols) -> dict:
        """Direct fetch through the stack: {symbol: [items]} (each symbol cached, even with no news)."""
        if self._fetcher is not None:
            out = self._fetcher(symbols)
        else:
            from osa_news.fetch import fetch_symbols
            try:
                store = self.store()
            except Exception:           # noqa: BLE001 - no database: fetch anyway
                store = None
            res = fetch_symbols(symbols, store=store, direct=True, budget_sec=DIRECT_BUDGET_SEC, data=self.data,
                                per_symbol_limit=DIRECT_PER_SYMBOL)
            out = {s.upper(): [] for s in symbols}
            for item in res['items']:
                for s in item.get('symbols') or []:
                    if s in out:
                        out[s].append(item)
            failed = {n: r.get('error') for n, r in res['apis'].items() if r.get('error')}
            log.info("news direct fetch: %d symbols, %d items from %s%s", len(symbols), len(res['items']),
                     ', '.join(f"{n} {r['items']}" for n, r in res['apis'].items()) or 'no API',
                     f"; failed: {failed}" if failed else '')
        for s, items in out.items():
            if self.cache is not None:
                self.cache.put(CACHE_KIND, s, items)
        return out

    def prefetch_news(self, symbols) -> int:
        """Fetches, in one go, every symbol of the run the news manager does not cover and the cache lacks."""
        if mode() != 'stack':
            return 0
        need = [s for s in dict.fromkeys(symbols) if not self.coverage().covered(s) and self.cached(s) is None]
        if need:
            self.fetch(need)
        return len(need)

    def with_stored(self, symbol, items) -> list:
        """The fetched items joined with what the database already holds for the symbol (earlier polls, the
        market-wide feeds: filings, press releases, halts), one per id."""
        try:
            from osa_news.reader import news_for
            stored = news_for(symbol, days=NEWS_DAYS, data=self.data)
        except Exception:               # noqa: BLE001 - the fetched items alone
            return list(items)
        seen = {i.get('id') for i in stored}
        return stored + [i for i in items if i.get('id') not in seen]

    def news_hot(self, max_age_min: int) -> list:
        """The news hot list's entries published in the last max_age_min (osa_news.hot)."""
        if mode() != 'stack':
            return []
        from osa_news.hot import read_hot
        return read_hot(self.data, max_age_min=max_age_min)

    def news(self, symbol):
        m = mode()
        if m in ('off', 'yahoo'):         # yahoo: no news, as PROD (sip_inputs.h reads news for 'stack' only)
            return []
        try:
            return mark(symbol, self._news(symbol), self.news_subjects)
        except Exception as error:      # noqa: BLE001 - no news is better than a failed analysis
            log.warning("%s: news stack unavailable: %s", symbol, error)
            return []

    def _news(self, symbol):
        if self.coverage().covered(symbol):
            from osa_news.reader import news_for
            self.news_hits['store'] += 1
            return as_yahoo(news_for(symbol, days=NEWS_DAYS, data=self.data))
        items = self.cached(symbol)
        if items is not None:
            self.news_hits['cache'] += 1
        else:
            items = self.fetch([symbol]).get(symbol.upper(), [])
            self.news_hits['fetched'] += 1
        return as_yahoo(self.with_stored(symbol, items))

    def log_subjects(self) -> dict:
        """One line a run: the news items about their symbol, the mention-only ones (context, not scored) and the
        ones with no subjects (stored before subjects: counted as before)."""
        c = dict(self.news_subjects)
        log.info("news subjects: %d about the symbol, %d mention only (context, not scored), %d with no subjects "
                 "(counted as before)", c['about'], c['context'], c['no_subjects'])
        return c

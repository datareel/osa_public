# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Bars for the learning job: Alpaca market data (https://data.alpaca.markets/v2/stocks/bars, feed sip, extended hours,
raw prices) cached per timeframe and ET day under <out>/cache/bars/<tf>/<day>.json.gz, each file holding the
symbols already asked for (with or without bars) so a symbol is never asked twice for a day.

Bars are raw (unadjusted) prices; '1DayAdj' are the split-adjusted daily bars, used only to find a split between two
days (split_factor). A bar is [t (epoch seconds, start), open, high, low, close, volume, trade count, vwap].
Keys: APCA_API_KEY_ID / APCA_API_SECRET_KEY from the environment or the news key file (secrets.py), sent as headers
only; error text is redacted.
"""

from __future__ import annotations

import datetime
import gzip
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from . import calendar as cal

log = logging.getLogger('osa_news.learn.bars')

URL = 'https://data.alpaca.markets/v2/stocks/bars'
CHUNK = {'1Day': 400, '1DayAdj': 400, '30Min': 150, '1Min': 40}


class BarsError(RuntimeError):
    pass


class AlpacaFetch:
    """fetch(symbols, tf, start_iso, end_iso) -> {symbol: [bar, ...]}."""

    def __init__(self, secrets=None, feed: str = 'sip', min_interval: float = 0.32, timeout: float = 60):
        from ..secrets import Secrets
        self.secrets = secrets or Secrets()
        self.feed, self.min_interval, self.timeout = feed, min_interval, timeout
        self._last = 0.0
        self.requests = 0

    def _redact(self, text: str) -> str:
        for k in ('APCA_API_KEY_ID', 'APCA_API_SECRET_KEY'):
            v = self.secrets.get(k)
            if v:
                text = text.replace(v, '[REDACTED]')
        return text

    def _get(self, params: dict) -> dict:
        url = URL + '?' + urllib.parse.urlencode(params)
        headers = {'APCA-API-KEY-ID': self.secrets.get('APCA_API_KEY_ID'),
                   'APCA-API-SECRET-KEY': self.secrets.get('APCA_API_SECRET_KEY')}
        err = ''
        for attempt in range(6):
            wait = self.min_interval - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            self.requests += 1
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=self.timeout) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                err = self._redact(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}")
                if e.code == 429 or e.code >= 500:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise BarsError(err) from None
            except Exception as e:      # noqa: BLE001 - network: retried
                err = self._redact(str(e))
                time.sleep(2 * (attempt + 1))
        raise BarsError(err or 'failed')

    def __call__(self, symbols: list, tf: str, start: str, end: str) -> dict:
        out, token = {}, None
        adjust = 'split' if tf.endswith('Adj') else 'raw'      # '1DayAdj': split-adjusted daily bars
        while True:
            p = {'symbols': ','.join(symbols), 'timeframe': tf[:-3] if tf.endswith('Adj') else tf, 'start': start,
                 'end': end, 'limit': 10000, 'feed': self.feed, 'adjustment': adjust, 'sort': 'asc'}
            if token:
                p['page_token'] = token
            try:
                doc = self._get(p)
            except BarsError as error:
                if 'invalid symbol' in str(error) and len(symbols) > 1:     # split around a bad ticker
                    half = len(symbols) // 2
                    out.update(self(symbols[:half], tf, start, end))
                    out.update(self(symbols[half:], tf, start, end))
                    return out
                if 'invalid symbol' in str(error):
                    return out
                raise
            for s, bars in (doc.get('bars') or {}).items():
                rows = out.setdefault(s, [])
                for b in bars:
                    t = int(datetime.datetime.fromisoformat(b['t'].replace('Z', '+00:00')).timestamp())
                    rows.append([t, b['o'], b['h'], b['l'], b['c'], b['v'], b.get('n', 0), b.get('vw', b['c'])])
            token = doc.get('next_page_token')
            if not token:
                return out


def day_of(t: int) -> str:
    return cal.et(datetime.datetime.fromtimestamp(t, datetime.timezone.utc)).date().isoformat()


class BarCache:
    """Bars by (timeframe, ET day) with a disk cache; fetch is AlpacaFetch or a fake for the tests."""

    def __init__(self, root: str, fetch=None, keep_days: int = 30):
        self.root, self.fetch = root, fetch
        self._mem = {}          # (tf, day) -> {'done': set, 'bars': {sym: [...]}, 'dirty': bool}
        self.keep_days = keep_days

    def _path(self, tf: str, day: str) -> str:
        return os.path.join(self.root, tf, f"{day}.json.gz")

    def _load(self, tf: str, day: str) -> dict:
        key = (tf, day)
        if key not in self._mem:
            doc = {'done': set(), 'bars': {}, 'dirty': False}
            try:
                with gzip.open(self._path(tf, day), 'rt', encoding='utf-8') as handle:
                    raw = json.load(handle)
                doc['done'], doc['bars'] = set(raw.get('done') or []), raw.get('bars') or {}
            except (OSError, ValueError):
                pass
            self._mem[key] = doc
            self._trim()
        return self._mem[key]

    def _trim(self) -> None:
        while len(self._mem) > self.keep_days * 3:
            key = next(iter(self._mem))
            self._save(*key)
            del self._mem[key]

    def _save(self, tf: str, day: str) -> None:
        doc = self._mem.get((tf, day))
        if not doc or not doc['dirty']:
            return
        path = self._path(tf, day)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with gzip.open(tmp, 'wt', encoding='utf-8') as handle:
            json.dump({'done': sorted(doc['done']), 'bars': doc['bars']}, handle, separators=(',', ':'))
        os.replace(tmp, path)
        doc['dirty'] = False

    def flush(self) -> None:
        for tf, day in list(self._mem):
            self._save(tf, day)

    def ensure(self, tf: str, symbols, days) -> None:
        """Fetches what the cache does not have: symbols grouped by their first..last missing day."""
        days = sorted(set(days))
        groups = {}
        for s in sorted(set(symbols)):
            miss = [d for d in days if s not in self._load(tf, d)['done']]
            if miss:
                groups.setdefault((miss[0], miss[-1]), []).append(s)
        if groups and self.fetch is None:
            raise BarsError('no bar source (offline) and the cache misses bars')
        for (first, last), syms in sorted(groups.items()):
            start = cal.at(first, datetime.time(0, 0)).strftime('%Y-%m-%dT%H:%M:%SZ')
            end = cal.at(last, datetime.time(23, 59)).strftime('%Y-%m-%dT%H:%M:%SZ')
            want = [d for d in days if first <= d <= last]
            n = CHUNK.get(tf, 50)
            for i in range(0, len(syms), n):
                part = syms[i:i + n]
                pre = {d: set(self._load(tf, d)['done']) for d in want}
                got = self.fetch(part, tf, start, end)
                for d in want:
                    doc = self._load(tf, d)
                    doc['done'].update(part)
                    doc['dirty'] = True
                for s, rows in got.items():
                    for b in rows:
                        d = day_of(b[0])
                        if d in pre and s not in pre[d]:
                            self._load(tf, d)['bars'].setdefault(s, []).append(b)
                for d in want:
                    for s in part:
                        rows = self._load(tf, d)['bars'].get(s)
                        if rows:
                            rows.sort(key=lambda b: b[0])
            for d in want:
                self._save(tf, d)
            log.info("bars %s %s..%s: %d symbols", tf, first, last, len(syms))

    def get(self, tf: str, symbol: str, day: str) -> list:
        return self._load(tf, day)['bars'].get(symbol) or []

    def has(self, tf: str, symbol: str, day: str) -> bool:
        return symbol in self._load(tf, day)['done']

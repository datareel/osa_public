# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Fewer, cheaper market data requests for a SIP run (the Yahoo provider spaces every request request_delay
seconds apart, so a full run spent ~6 minutes just waiting):

  Prefetched      bulk downloads: the daily bars of every symbol of the run, and the 5 minute bars with
                  extended hours of the day trade pool, through provider.history_many (chunked, one request
                  per chunk). history() then answers from those frames; a symbol the bulk download missed is
                  fetched on its own as before, up to `workers` at a time (the provider's throttle is thread
                  safe and still spaces the requests). Each frame is handed out once, exactly as history()
                  would have returned it, so a RecordingProvider on top records the same per-symbol
                  history() entries as before and --snapshot shadow runs replay unchanged.
  CachingProvider ticker info kept per symbol for the trading day, news per symbol for 15 minutes, on disk in
                  $OSA_DATA/var/osa_sip/cache (atomic writes; a broken file is a miss). OSA_SIP_CACHE=off
                  turns it off. Only real runs use it (a shadow run reads its snapshot).
"""

from __future__ import annotations

import concurrent.futures
import datetime
import logging
import os
import pickle
import re
import tempfile
import time
from pathlib import Path

log = logging.getLogger('osa_sip.datacache')

NEWS_MAX_AGE = 15 * 60


def cache_enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return env.get('OSA_SIP_CACHE', 'on').strip().lower() not in ('off', '0', 'no', 'false')


class Prefetched:
    """A provider whose history() answers from frames downloaded in bulk beforehand (prefetch)."""

    def __init__(self, provider, workers: int = 2, chunk: int = 40):
        self._provider = provider
        self.workers, self.chunk = max(1, int(workers)), max(1, int(chunk))
        self._frames: dict = {}                 # (symbol, period, interval, prepost) -> ('ok', df) | ('error', e)

    def __getattr__(self, name):                # throttle, ticker, history_day, bars, ... pass through
        return getattr(self._provider, name)

    def prefetch(self, symbols, period: str, interval: str, prepost: bool = False) -> int:
        """Download the bars of symbols ahead of their history() calls; returns how many came in bulk."""
        symbols = [s for s in dict.fromkeys(symbols) if (s, period, interval, bool(prepost)) not in self._frames]
        if not symbols:
            return 0
        many = getattr(self._provider, 'history_many', None)
        got = {}
        if many is not None and len(symbols) > 1:
            try:
                got = many(symbols, period=period, interval=interval, prepost=prepost, chunk=self.chunk) or {}
            except Exception as error:          # noqa: BLE001 - every symbol is then fetched on its own
                log.warning("bulk download of %d symbols (%s %s) failed: %s", len(symbols), period, interval, error)
        for s in symbols:
            if s in got and got[s] is not None and not getattr(got[s], 'empty', True):
                frame = single_dtypes(got[s]) if getattr(self._provider, 'bulk_float_volume', False) else got[s]
                self._frames[(s, period, interval, bool(prepost))] = ('ok', frame)
        missing = [s for s in symbols if (s, period, interval, bool(prepost)) not in self._frames]
        if missing:
            self._fetch_each(missing, period, interval, prepost)
        log.info("prefetched %s %s bars%s: %d of %d in bulk, %d on their own", period, interval,
                 ' with extended hours' if prepost else '', len(symbols) - len(missing), len(symbols), len(missing))
        return len(symbols) - len(missing)

    def _fetch_each(self, symbols, period, interval, prepost) -> None:
        def one(symbol):
            from . import cancel
            if cancel.requested():          # a worker thread never gets SIGINT: it looks at the flag
                return symbol, ('error', cancel.Cancelled('stop requested'))
            try:
                return symbol, ('ok', self._provider.history(symbol, period, interval, prepost=prepost))
            except Exception as error:          # noqa: BLE001 - kept and raised by history(), as before
                return symbol, ('error', error)
        if self.workers == 1 or len(symbols) == 1:
            results = [one(s) for s in symbols]
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
                results = list(pool.map(one, symbols))
        for symbol, answer in results:
            self._frames[(symbol, period, interval, bool(prepost))] = answer

    def history(self, symbol, period, interval, prepost=False):
        hit = self._frames.pop((symbol, period, interval, bool(prepost)), None)
        if hit is None:
            return self._provider.history(symbol, period, interval, prepost=prepost)
        kind, value = hit
        if kind == 'error':
            raise value
        return value


def single_dtypes(bars):
    """A Yahoo bulk download aligns all symbols on one index, so Volume comes back float (NaN where another
    symbol had a bar); a single download's is int64. Whole-number volumes go back to int64, so a run reads the same
    frame either way."""
    vol = bars.get('Volume') if hasattr(bars, 'get') else None
    if vol is not None and vol.dtype.kind == 'f' and vol.notna().all() and (vol % 1 == 0).all():
        bars = bars.copy()
        bars['Volume'] = vol.astype('int64')
    return bars


def prefetch(provider, symbols, period, interval, prepost=False) -> int:
    """provider.prefetch(...) when the provider (or one it wraps) can, else nothing (0)."""
    try:
        fetch = provider.prefetch
    except AttributeError:
        return 0
    try:
        return fetch(symbols, period, interval, prepost)
    except Exception as error:                  # noqa: BLE001 - the per-symbol calls still work
        log.warning("prefetch failed: %s", error)
        return 0


def _safe(symbol: str) -> str:
    return re.sub(r'[^A-Za-z0-9._^=-]', '_', symbol)


class DiskCache:
    """Pickled values under root/<kind>/<symbol>.pkl with the time they were fetched."""

    def __init__(self, root: Path, clock=time.time):
        self.root = Path(root)
        self.clock = clock

    def path(self, kind: str, symbol: str) -> Path:
        return self.root / kind / f"{_safe(symbol)}.pkl"

    def get(self, kind: str, symbol: str):
        """(fetched_at, value) or None."""
        try:
            with open(self.path(kind, symbol), 'rb') as f:
                rec = pickle.load(f)
            return rec['fetched'], rec['value']
        except Exception:                       # noqa: BLE001 - missing, torn or old: a miss
            return None

    def put(self, kind: str, symbol: str, value) -> None:
        path = self.path(kind, symbol)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '.', dir=str(path.parent))
            try:
                with os.fdopen(fd, 'wb') as f:
                    pickle.dump({'fetched': self.clock(), 'symbol': symbol, 'value': value}, f, protocol=4)
                os.replace(tmp, path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except Exception as error:              # noqa: BLE001 - a cache that can't be written is only slower
            log.debug("cache %s %s not written: %s", kind, symbol, error)


class CachingTicker:
    def __init__(self, ticker, symbol: str, cache: DiskCache, owner: 'CachingProvider'):
        self._ticker, self._symbol, self._cache, self._owner = ticker, symbol, cache, owner

    def __getattr__(self, name):
        if name not in ('info', 'news'):
            return getattr(self._ticker, name)
        hit = self._cache.get(name, self._symbol)
        if hit is not None and self._owner.fresh(name, hit[0]):
            self._owner.hits[name] = self._owner.hits.get(name, 0) + 1
            return hit[1]
        value = getattr(self._ticker, name)     # errors are never cached
        # an empty profile is a failed read (not kept); no news is an answer (kept for its 15 minutes)
        if value or (name == 'news' and isinstance(value, list)):
            self._cache.put(name, self._symbol, value)
        return value


class CachingProvider:
    """The provider with ticker info (per trading day) and news (NEWS_MAX_AGE) cached on disk."""

    def __init__(self, provider, root: Path, clock=time.time, news_max_age: float = NEWS_MAX_AGE):
        self._provider = provider
        self.cache = DiskCache(root, clock)
        self.clock = clock
        self.news_max_age = news_max_age
        self.hits: dict = {}

    def __getattr__(self, name):
        return getattr(self._provider, name)

    def fresh(self, kind: str, fetched: float) -> bool:
        now = self.clock()
        if kind == 'news':
            return 0 <= now - fetched < self.news_max_age
        # info: the same local (US Eastern) calendar day
        return datetime.date.fromtimestamp(fetched) == datetime.date.fromtimestamp(now) and fetched <= now

    def ticker(self, symbol):
        return CachingTicker(self._provider.ticker(symbol), symbol, self.cache, self)


def cache_dir(paths) -> Path:
    from osa_sip.var_paths import sip_cache          # var/osa_sip/cache (proc/osa_sip/cache before 2026-11-02n)
    return sip_cache(paths.root)

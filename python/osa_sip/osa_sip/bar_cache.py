# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The shared 1-minute bar cache (design rule 11/02: "speed up processing"): the session's 1-minute Alpaca SIP bars of the
scan's top gainers and losers and of what the traders hold or work, kept warm in one place so the traders, the
candles core and the pattern checks read them instead of each fetching their own.

    $OSA_DATA/var/osa_sip/cache/bars1m/<YYYY-MM-DD>/<SYMBOL>.json    [{t, o, h, l, c, v, vw}, ...] 04:00-20:00 ET

Writers: alpaca_gainers.scan puts the bars it already fetched for its ranked gainers and losers (no extra call;
config Settings bar_cache, on); the trader (TradeSettings bar_cache_mode not 'off') refreshes its held and working
tickers at the start of a pass, one batched request from the oldest missing minute, skipping a symbol whose last
cached bar is under FRESH_SEC old. Files are written whole (temp + rename); two writers at once can at worst drop a
merge, which the next refresh fetches again. Days older than KEEP_DAYS are pruned.

Readers: frame() gives the trader's bar shape (Open / High / Low / Close / Volume, an ET DatetimeIndex 'Datetime',
04:00-20:00, as get_market_data's to_frame), None when missing or stale; frame5() the same 1-minute bars resampled
to 5 minutes on the provider's own grid (session_resample), with the earlier cached days when there are any.
Never raises: a cache problem is logged and the caller fetches as before.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import shutil
from pathlib import Path

import sys

import pandas as pd

log = logging.getLogger('osa_sip.bar_cache')

# get_market_data (the provider's frame helpers) and osa_news (the Alpaca client) are siblings under python/
_PY = Path(__file__).resolve().parents[2]
for _p in (str(_PY), str(_PY / 'osa_news')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

ET = 'America/New_York'
KEEP_DAYS = 3
FRESH_SEC = 70          # a symbol whose last cached bar opened this recently needs no refresh
MAX_AGE_SEC = 150       # frame(): the last bar no older than this (a minute bar is stamped at its start)


def root(data_dir) -> Path:
    from osa_sip.var_paths import sip_cache          # var/osa_sip/cache (proc/osa_sip/cache before 2026-11-02n)
    return sip_cache(data_dir) / 'bars1m'


def fallback_root() -> Path | None:
    """OSA_BAR_CACHE_FALLBACK (replays and tests only, never set by the runs): a folder of the same shape
    (<YYYY-MM-DD>/<SYMBOL>.json) read for a day the cache has no folder for (the cache keeps KEEP_DAYS days; the
    replay gate fills it from the pattern database's candles). The cache stays the first source."""
    fb = os.environ.get('OSA_BAR_CACHE_FALLBACK')
    return Path(fb) if fb else None


def _path(data_dir, day, symbol: str, write: bool = False) -> Path:
    p = root(data_dir) / str(day)[:10] / f"{str(symbol).upper()}.json"
    fb = None if write else fallback_root()       # writes always go to the cache
    if fb is not None and not p.parent.is_dir():
        return fb / str(day)[:10] / f"{str(symbol).upper()}.json"
    return p


def _days(data_dir) -> list:
    """The cached day folders, plus the fallback's days the cache does not have."""
    fb = fallback_root()
    r = root(data_dir)
    days = {p.name for p in r.iterdir() if p.is_dir()} if fb is None or r.is_dir() else set()   # no cache: iterdir raises
    if fb is not None and fb.is_dir():
        days |= {p.name for p in fb.iterdir() if p.is_dir()}
    return sorted(days)


def read(data_dir, day, symbol: str, cache_only: bool = False) -> list[dict]:
    try:
        rows = json.loads(_path(data_dir, day, symbol, write=cache_only).read_text(encoding='utf-8'))
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def put(data_dir, day, symbol: str, bars: list) -> int:
    """Merges the bars (Alpaca dicts) into the day's file by their timestamp (a newer copy of a minute wins);
    returns the bar count. Best effort."""
    if not bars:
        return 0
    try:
        merged = {r['t']: r for r in read(data_dir, day, symbol, cache_only=True) if r.get('t')}
        for b in bars:
            if b.get('t'):
                merged[b['t']] = {k: b.get(k) for k in ('t', 'o', 'h', 'l', 'c', 'v', 'vw')}
        rows = [merged[t] for t in sorted(merged)]
        path = _path(data_dir, day, symbol, write=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(rows), encoding='utf-8')
        os.replace(tmp, path)
        return len(rows)
    except Exception as error:      # noqa: BLE001 - a cache write never stops a scan or a trader
        log.warning("bar cache: %s not written (%s)", symbol, error)
        return 0


def put_many(data_dir, day, bars: dict) -> int:
    """put() each symbol's bars; the number of symbols written."""
    return sum(1 for s, b in (bars or {}).items() if put(data_dir, day, s, b))


def _et(now) -> pd.Timestamp:
    t = pd.Timestamp(now)
    return t.tz_localize(ET) if t.tzinfo is None else t.tz_convert(ET)


def _last(rows: list):
    return pd.Timestamp(rows[-1]['t']).tz_convert(ET) if rows else None


def refresh(data_dir, symbols, now, fetch=None) -> dict:
    """Brings each symbol's day file up to now with one batched request from the earliest missing minute
    (04:00 for a symbol with none); a symbol whose last bar opened under FRESH_SEC ago is skipped. fetch(symbols,
    start) -> {symbol: bars} (default osa_news.bars.alpaca_bars_many, the SIP 1-minute bars). Returns
    {'asked': [...], 'written': n} (empty when nothing was due). Never raises."""
    try:
        t = _et(now)
        day = t.strftime('%Y-%m-%d')
        session_start = t.normalize() + pd.Timedelta(hours=4)
        due, starts = [], []
        for s in sorted({str(x).upper() for x in symbols or [] if x}):
            last = _last(read(data_dir, day, s))
            if last is not None and (t - last).total_seconds() < FRESH_SEC:
                continue
            due.append(s)
            starts.append(last if last is not None else session_start)
        if not due:
            return {'asked': [], 'written': 0}
        start = min(starts).to_pydatetime()
        if fetch is None:
            from osa_news import bars as B

            def fetch(syms, begin):
                return B.alpaca_bars_many(syms, begin, None, feed='sip', timeout=20)
        got = fetch(due, start) or {}
        return {'asked': due, 'written': put_many(data_dir, day, got)}
    except Exception as error:      # noqa: BLE001 - the caller fetches as before
        log.warning("bar cache: refresh failed (%s)", error)
        return {'asked': [], 'written': 0, 'error': str(error)}


def _frame(rows: list) -> pd.DataFrame:
    from get_market_data.alpaca.provider import to_frame
    return to_frame(rows, '5m', True)           # the minute bars as the provider's intraday frame (04:00-20:00)


def frame(data_dir, symbol: str, now, max_age_s: float = MAX_AGE_SEC):
    """Today's cached 1-minute bars of the symbol as a frame, or None when there are none or the last bar opened
    more than max_age_s ago."""
    try:
        t = _et(now)
        rows = read(data_dir, t.strftime('%Y-%m-%d'), symbol)
        last = _last(rows)
        if last is None or (t - last).total_seconds() > max_age_s:
            return None
        df = _frame(rows)
        return None if df.empty else df
    except Exception as error:      # noqa: BLE001
        log.warning("bar cache: %s unreadable (%s)", symbol, error)
        return None


def frame5(data_dir, symbol: str, now, max_age_s: float = MAX_AGE_SEC, min_days: int = 2):
    """The cached minute bars resampled to 5 minutes on the provider's grid (session_resample), the earlier cached
    days included; None unless today's bars are fresh and at least min_days days are cached (the plan rules read
    the previous close)."""
    try:
        if frame(data_dir, symbol, now, max_age_s) is None:
            return None
        from get_market_data.alpaca.provider import session_resample
        t = _et(now)
        days = [d for d in _days(data_dir) if d <= t.strftime('%Y-%m-%d')]
        rows = [r for d in days[-KEEP_DAYS:] for r in read(data_dir, d, symbol)]
        if len({r['t'][:10] for r in rows}) < min_days:
            return None
        df = session_resample(_frame(rows), 5)
        return None if df.empty else df
    except Exception as error:      # noqa: BLE001
        log.warning("bar cache: %s not resampled (%s)", symbol, error)
        return None


def prune(data_dir, today, keep: int = KEEP_DAYS) -> list:
    """Removes day folders beyond the newest `keep` (up to today); returns the removed day names."""
    gone = []
    try:
        days = sorted(p.name for p in root(data_dir).iterdir() if p.is_dir())
        for d in days[:-keep] if len(days) > keep else []:
            shutil.rmtree(root(data_dir) / d, ignore_errors=True)
            gone.append(d)
    except OSError:
        pass
    return gone

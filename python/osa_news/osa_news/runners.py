# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news runner detector: every minute in the fast window the news manager looks at the stocks most likely to
run right now and flags the runners for the SIP trader's runner mode (broker/runner.py reads
$OSA_DATA/news/hot/runners.json; each core's trader decides itself whether to trade them).

Candidates: the hot list's up-rated items of the last 2 hours (explode / up_lot after the check), today's
volatility halts (LULD pauses, news halts), and the session's gainers screen (sip_movers_<phase>.csv, top 25).
One batched request gets today's and yesterday's 1 minute bars with the extended hours for all of them.

Score (a runner needs a session gain of at least min_gain_pct and min_score points):
  news           explode +2, up_lot +1
  volume surge   the last 15 minutes' volume 2x the session's average 15 minutes, or the session volume already
                 over the daily average: +1
  acceleration   up more in the last 15 minutes than in the 15 before, and up: +1
  low float      under 20M shares: +1
  up-halt        halted today and trading over the previous close: +1
"""

from __future__ import annotations

import csv
import datetime
import json
import logging
import os
import threading
import time

from . import paths
from .facts import Facts
from .hot import hot_dir, read_hot
from .items import _et, iso, utc_now

log = logging.getLogger('osa_news.runners')

DEFAULTS = {'min_gain_pct': 10.0, 'min_score': 3, 'low_float': 20e6, 'max_candidates': 60, 'movers_top': 25,
            'hot_hours': 2.0}
OPEN, CLOSE = datetime.time(9, 30), datetime.time(16, 0)


def session_phase(now_et: datetime.datetime) -> str:
    t = now_et.time()
    return 'pre' if t < OPEN else 'post' if t >= CLOSE else 'regular'


def yahoo_bars(symbols: list) -> dict:
    """{symbol: DataFrame of 1 minute bars (2 days, extended hours, US Eastern)} in one request."""
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    if not symbols:
        return {}
    df = yf.download(symbols, period='2d', interval='1m', prepost=True, group_by='ticker', progress=False,
                     threads=False, auto_adjust=False)
    out = {}
    for s in symbols:
        try:
            sub = df[s] if len(symbols) > 1 else df
            sub = sub.dropna(subset=['Close'])
        except (KeyError, TypeError):
            continue
        if sub is not None and not sub.empty:
            idx = sub.index
            sub.index = idx.tz_convert('America/New_York') if idx.tz is not None else idx.tz_localize('America/New_York')
            out[s] = sub
    return out


def alpaca_frames(symbols: list, feed: str = 'sip', now=None, alpaca_many=None) -> dict:
    """{symbol: DataFrame} like yahoo_bars from Alpaca's 1 minute bars (the last 4 days from 04:00 ET, extended
    hours): the paid feeds' runner read (feed sip), or the free feeds' backup (feed iex)."""
    import pandas as pd
    from .bars import alpaca_bars_many
    if not symbols:
        return {}
    now = (now or utc_now()).astimezone(_et())
    start = (now - datetime.timedelta(days=4)).replace(hour=4, minute=0, second=0, microsecond=0)
    got = (alpaca_many or alpaca_bars_many)(symbols, start, feed=feed)
    out = {}
    for s, rows in got.items():
        if not rows:
            continue
        idx = pd.to_datetime([r['t'] for r in rows], utc=True).tz_convert('America/New_York')
        out[s] = pd.DataFrame({'Open': [float(r['o']) for r in rows], 'High': [float(r['h']) for r in rows],
                               'Low': [float(r['l']) for r in rows], 'Close': [float(r['c']) for r in rows],
                               'Volume': [float(r.get('v') or 0) for r in rows]}, index=idx)
    return out


def market_bars(symbols: list, yahoo=None, alpaca=None, feeds: str | None = None) -> dict:
    """The runner detector's bars through the paid / free switch (data_feeds.py, as PROD's market reader): paid =
    Alpaca SIP first and Yahoo for the symbols Alpaca had none of (or all of them when Alpaca fails); free = Yahoo
    first, Alpaca IEX for the rest."""
    from .data_feeds import mode
    yahoo = yahoo or yahoo_bars
    alpaca = alpaca or alpaca_frames
    if (feeds or mode()) == 'free':
        first, backup = yahoo, (lambda syms: alpaca(syms, feed='iex'))
    else:
        first, backup = (lambda syms: alpaca(syms, feed='sip')), yahoo
    try:
        out = dict(first(symbols) or {})
    except Exception as error:              # noqa: BLE001 - the backup answers
        log.warning("runner bars: first source failed (%s): the backup answers", f"{type(error).__name__}: {error}"[:160])
        out = {}
    missing = [s for s in symbols if s not in out]
    if missing:
        try:
            out.update(backup(missing) or {})
        except Exception as error:          # noqa: BLE001
            if not out:
                raise
            log.warning("runner bars: backup failed for %d symbols: %s", len(missing), type(error).__name__)
    return out


def upside(last: float, facts: dict):
    """% from the last price up to the 52 week high (the screener's 52-Week High distance), or None."""
    h = facts.get('high52_pct')
    if h is None or last <= 0 or not -1 < h <= 0:
        return None
    high_then = facts.get('price') / (1 + h) if facts.get('price') else None
    return round((high_then / last - 1) * 100, 1) if high_then else None


def score(bars, now_et: datetime.datetime, facts: dict, news: dict | None, halted: bool, settings: dict) -> dict | None:
    """The runner read of one stock from its 1 minute bars, or None without bars of today."""
    if bars is None or len(bars) == 0:
        return None
    today = bars[bars.index.date == now_et.date()]
    before = bars[bars.index.date < now_et.date()]
    if today.empty:
        return None
    t = before.index.time if not before.empty else []
    prev_regular = before[(t >= OPEN) & (t < CLOSE)] if not before.empty else before
    prev_close = float(prev_regular['Close'].iloc[-1]) if not prev_regular.empty else \
        (float(before['Close'].iloc[-1]) if not before.empty else float(today['Open'].iloc[0]))
    phase = session_phase(now_et)
    if phase == 'post':                          # after hours: from today's 16:00 close
        reg = today[(today.index.time >= OPEN) & (today.index.time < CLOSE)]
        if not reg.empty:
            prev_close = float(reg['Close'].iloc[-1])
    last = float(today['Close'].iloc[-1])
    gain = (last / prev_close - 1) * 100 if prev_close > 0 else 0.0
    vol = today['Volume'].fillna(0)
    session_volume = float(vol.sum())
    pts, why = 0, []
    rating = (news or {}).get('rating_after') or (news or {}).get('rating')
    if rating == 'explode':
        pts, why = pts + 2, why + ['explode news']
    elif rating == 'up_lot':
        pts, why = pts + 1, why + ['up_lot news']
    last15, prior15 = vol.iloc[-15:], vol.iloc[-30:-15]
    per15 = session_volume / max(1, len(vol) / 15.0)
    avg = facts.get('avg_volume')
    if (len(vol) >= 30 and last15.sum() >= 2 * per15 > 0) or (avg and session_volume >= avg):
        pts, why = pts + 1, why + ['volume surge']
    close = today['Close']
    if len(close) >= 31:
        recent = close.iloc[-1] / close.iloc[-16] - 1
        earlier = close.iloc[-16] / close.iloc[-31] - 1
        if recent > 0 and recent > earlier:
            pts, why = pts + 1, why + [f"accelerating ({recent:+.1%} in 15 min)"]
    flt = facts.get('float_shares')
    if flt and flt < settings['low_float']:
        pts, why = pts + 1, why + [f"low float {flt / 1e6:.1f}M"]
    if halted and last > prev_close:
        pts, why = pts + 1, why + ['up-halt']
    return {'Ticker': None, 'Runner_Score': pts, 'Runner_Reasons': '; '.join(why), 'Gain_Pct': round(gain, 2),
            'Last': round(last, 4), 'Prev_Close': round(prev_close, 4), 'Session_Volume': session_volume,
            'Volume': session_volume, 'Gainer_Change': round(gain / 100, 4), 'Phase': phase,
            'Upside_Pct': upside(last, facts),
            'runner': gain >= settings['min_gain_pct'] and pts >= settings['min_score']}


def movers(data: str, phase: str, top: int) -> list:
    path = os.path.join(data, 'screeners', 'sip', 'reports', f"sip_movers_{phase}.csv")
    try:
        if datetime.date.fromtimestamp(os.path.getmtime(path)) != datetime.date.today():
            return []
        with open(path, newline='', encoding='utf-8') as handle:
            return [r['Ticker'].strip().upper() for r in csv.DictReader(handle) if r.get('Ticker')][:top]
    except (OSError, KeyError, csv.Error):
        return []


# Today's halted symbols, read on from where the last pass stopped. The detector runs every minute; it used to
# build a new Store and parse the WHOLE day file (60-90 MB, 40-100k JSON lines by the afternoon) to find a few dozen
# halt items. Each pass then peaked at hundreds of MB, freed afterwards but still resident in the malloc arena of
# whichever executor thread ran it: the C++ news manager's Python hot worker reached 918 MB (11/11). Now only the
# bytes added since the last pass are read, line by line, and only the lines that name a halt are parsed.
_HALTS = {'path': None, 'ino': None, 'size': 0, 'symbols': set()}
_HALTS_LOCK = threading.Lock()


def halted_today(data: str, now_et: datetime.datetime) -> set:
    """Symbols with a halt item today (the news database's nasdaq_halts items)."""
    from .store import Store
    path = Store(paths.news_root(data)).day_file(now_et.strftime('%Y-%m-%d'))
    with _HALTS_LOCK:
        st = _HALTS
        try:
            info = os.stat(path)
        except OSError:
            return set(st['symbols']) if st['path'] == path else set()
        if st['path'] != path or st['ino'] != info.st_ino or info.st_size < st['size']:
            st.update(path=path, ino=info.st_ino, size=0, symbols=set())   # a new day, or the file was replaced
        if info.st_size > st['size']:
            try:
                with open(path, 'rb') as handle:
                    handle.seek(st['size'])
                    for line in handle:
                        if not line.endswith(b'\n'):
                            break           # a torn last line: read next pass, once it is whole
                        st['size'] += len(line)
                        if b'halt' not in line:
                            continue
                        try:
                            item = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(item, dict) and item.get('kind') == 'halt':
                            st['symbols'].update(item.get('symbols') or [])
            except OSError:
                pass
        return set(st['symbols'])


def detect(data=None, settings=None, bars_fn=None, facts=None, now=None) -> dict:
    """One detector pass: writes news/hot/runners.json and returns it."""
    data = data or paths.data_dir()
    s = {**DEFAULTS, **(settings or {})}
    now = now or utc_now()
    now_et = now.astimezone(_et())
    t0 = time.time()
    hot = {e['symbol']: e for e in reversed(read_hot(data, max_age_min=s['hot_hours'] * 60, now=now))
           if (e.get('rating_after') or e.get('rating')) in ('explode', 'up_lot')}
    halts = halted_today(data, now_et)
    cands = list(dict.fromkeys(list(hot) + sorted(halts) + movers(data, session_phase(now_et), s['movers_top'])))
    cands = cands[:s['max_candidates']]
    facts = facts or Facts(data)
    try:
        bars = (bars_fn or market_bars)(cands)
        error = ''
    except Exception as e:                  # noqa: BLE001 - no runners this pass
        bars, error = {}, f"{type(e).__name__}: {e}"[:200]
    runners, looked = [], 0
    for sym in cands:
        read = score(bars.get(sym), now_et, facts.get(sym), hot.get(sym), sym in halts, s)
        if read is None:
            continue
        looked += 1
        read['Ticker'] = sym
        e = hot.get(sym)
        if e:
            read.update({'News_Hot_Rating': e.get('rating_after') or e.get('rating'), 'News_Hot_Title': e.get('title', ''),
                         'News_Hot_Time': e.get('published', '')})
        if read.pop('runner'):
            runners.append(read)
    runners.sort(key=lambda r: (-r['Runner_Score'], -r['Gain_Pct']))
    doc = {'time': now.timestamp(), 'at': iso(now), 'phase': session_phase(now_et), 'candidates': len(cands),
           'with_bars': looked, 'runners': runners, 'seconds': round(time.time() - t0, 2), 'error': error}
    os.makedirs(hot_dir(data), exist_ok=True)
    path = os.path.join(hot_dir(data), 'runners.json')
    with open(path + '.tmp', 'w', encoding='utf-8') as handle:
        json.dump(doc, handle, indent=1, default=str)
    os.replace(path + '.tmp', path)
    for r in runners:
        log.info("RUNNER %s %+.1f%% score %d: %s", r['Ticker'], r['Gain_Pct'], r['Runner_Score'], r['Runner_Reasons'])
    return doc


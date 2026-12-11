# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
News slots (personal, 2026-11-01, PAPER only: "news plays get 2 slots of their own"): extra positions on top of
max_open_positions for a regular pick the full book would refuse ("N positions already open or working"), when
the news confirms it and the volume is building behind it - the runner study's first clue (~/osa_review/
runner_study.md: on 10/28 the trader was full while DNA, EVMN, KIDS, NUWE, PRME and REPL ran).

A pick the regular book refuses only for its positions or its exposure takes a slot when:
  news       the hot list or its news is up (News_Hot_Rating or News_Rating explode / up_lot / up_little; halt and
             resumption notices are not news), the price
             is under news_slot_max_price, and the last news_slot_window_min minutes traded at least
             news_slot_min_volume_ratio times the usual for that time of day (the same minutes of the last 20
             trading days, floored at 2,000 shares: thin pre-market baselines); twice that when the float is
             news_slot_low_float or more (low float preferred)                                 -> slot 'news'
  surge      no up news (design rule 2026-11-01: "news or big volume"), the price under news_slot_surge_max_price ($5),
             the float known and under news_slot_surge_max_float (20M), and the same volume test -> slot 'surge'
  free       fewer than news_slots slot tickers held or working
The slots have their own room (personal: "own room"): news_slots positions and news_slots x max_position_dollars of
exposure, counted over the slot tickers only; the regular book no longer counts them. Everything else stays:
settled cash, the risk per trade, the daily loss, the kill switch, the broken-setup cancel and the account-wide
max_orders_per_day. The ledger books it with a 'slot_entry' line (slot 'news' or 'surge') before the buys, and
marks the ticker's placed orders and status updates with its slot (the others 'regular'). live_settings sets
news_slots to 0.

Bars: 5 minute bars of the last ~30 days from Alpaca (feed sip), Yahoo when Alpaca fails; cached per ticker for a
cycle.
"""

from __future__ import annotations

import datetime
import logging
import sys
from pathlib import Path

log = logging.getLogger('osa_sip.news_slots')

UP = ('explode', 'up_lot', 'up_little')
FLOOR_SHARES = 2000.0
ROOM_REASONS = ('positions already open or working', 'exposure would pass')     # what a slot's own room fixes
_PY = Path(__file__).resolve().parents[3]


def news_confirmed(row: dict) -> str:
    """The up rating that confirms the pick ('' when none). A halt / resumption notice is not news (DTST 11/03):
    News_Rating already leaves them out (pipeline.news_columns), and a hot entry that is one does not count."""
    from ..catalysts import is_halt_notice
    for k in ('News_Hot_Rating', 'News_Rating'):
        if k == 'News_Hot_Rating' and is_halt_notice(row.get('News_Hot_Title')):
            continue
        r = str(row.get(k) or '').strip()
        if r in UP:
            return f"{k} {r}"
    return ''


def _et(ts: datetime.datetime) -> datetime.datetime:
    try:
        from zoneinfo import ZoneInfo
        return ts.astimezone(ZoneInfo('America/New_York'))
    except Exception:                           # noqa: BLE001
        return ts.astimezone()


LOOKUPS_PER_CYCLE = 6           # bar lookups a trader cycle may make for news slots ...
CYCLE_BUDGET_SEC = 30.0         # ... and the time they may take (a cycle has 280 s)


def _trading_day(d: datetime.date) -> bool:
    """A NYSE trading day (osa_hold.market_days: weekends and the exchange holidays)."""
    try:
        if str(_PY / 'osa_hold') not in sys.path:
            sys.path.insert(0, str(_PY / 'osa_hold'))
        from osa_hold.market_days import is_trading_day
        return bool(is_trading_day(d))
    except Exception:                           # noqa: BLE001 - without the calendar: weekdays
        return d.weekday() < 5


def _cache_dir(data_dir) -> Path:
    from ..var_paths import sip_cache          # var/osa_sip/cache (proc/osa_sip/cache before 2026-11-02n)
    return sip_cache(data_dir) / 'slot_bars'


def _fetch(ticker: str, start: datetime.datetime, end, yahoo_period: str) -> tuple:
    """([(aware time, volume)] 5 minute bars, source): Alpaca SIP unless it is paused (osa_news.bars: a refusal,
    timeout or network error pauses it 5 minutes), else Yahoo."""
    if str(_PY / 'osa_news') not in sys.path:
        sys.path.insert(0, str(_PY / 'osa_news'))
    from osa_news import bars as B
    why = B.alpaca_paused()
    if not why:
        try:
            rows = B.alpaca_bars(ticker, start, end, timeout=8, timeframe='5Min')
            out = [(datetime.datetime.fromisoformat(b['t'].replace('Z', '+00:00')), float(b.get('v') or 0)) for b in rows]
            if out:
                return out, 'alpaca_sip'
            why = 'no bars'
        except B.BarsError as error:
            B.pause_alpaca(str(error))
            why = str(error)[:60]
        except Exception as error:              # noqa: BLE001
            B.pause_alpaca(type(error).__name__)
            why = type(error).__name__
    try:
        import yfinance as yf
        df = yf.Ticker(ticker).history(period=yahoo_period, interval='5m', prepost=True, timeout=10)
        if df is not None and not df.empty:
            out = [(ts.to_pydatetime(), float(v or 0)) for ts, v in zip(df.index, df['Volume'])]
            lo = start.astimezone(datetime.timezone.utc)
            hi = end.astimezone(datetime.timezone.utc) if end else None
            out = [(t, v) for t, v in out if t >= lo and (hi is None or t < hi)]
            return out, f"yahoo (alpaca: {why})"
    except Exception as error:                  # noqa: BLE001
        why += f"; yahoo {type(error).__name__}"
    return [], f"none ({why})"


def prune_cache(data_dir, today: datetime.date, keep_days: int = 2) -> None:
    """Drops the slot bar cache's day folders older than keep_days (each day fetches its own baseline)."""
    import shutil
    root = _cache_dir(data_dir)
    oldest = (today - datetime.timedelta(days=keep_days)).isoformat()
    try:
        for d in root.iterdir():
            if d.is_dir() and len(d.name) == 10 and d.name < oldest:
                shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass


def fetch_bars(ticker: str, now: datetime.datetime, data_dir=None, days: int = 30) -> tuple:
    """([(aware time, volume)] of 5 minute bars, source): the baseline days before today from the cache when this
    day already fetched them ($OSA_DATA/var/osa_sip/cache/slot_bars/<day>/<ticker>.json: they don't change
    intraday), and only today's bars fetched each time."""
    import json
    now_et = _et(now)
    today = now_et.date()
    cached = None
    path = _cache_dir(data_dir) / today.isoformat() / f"{ticker}.json" if data_dir else None
    if path is not None:
        try:
            doc = json.loads(path.read_text())
            cached = ([(datetime.datetime.fromisoformat(t), v) for t, v in doc['bars']], doc['source'])
        except (OSError, ValueError, KeyError):
            cached = None
    day_start = now_et.replace(hour=4, minute=0, second=0, microsecond=0)
    if cached is None:
        cached = _fetch(ticker, now_et - datetime.timedelta(days=days), day_start, '1mo')
        if path is not None and cached[0]:
            prune_cache(data_dir, today)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix('.tmp')
                tmp.write_text(json.dumps({'source': cached[1], 'bars': [(t.isoformat(), v) for t, v in cached[0]]}))
                tmp.replace(path)
            except OSError:
                pass
    todays, src = _fetch(ticker, day_start, None, '1d')
    return sorted(cached[0] + todays), f"{src}; baseline {cached[1]}"


def volume_ratio(bars: list, now: datetime.datetime, window_min: int = 5, days: int = 20) -> tuple:
    """(ratio, current volume, baseline): the volume of the last window_min minutes against the same minutes of
    day of the last `days` trading days before today (missing bars count 0; floored at FLOOR_SHARES)."""
    now_et = _et(now)
    start = now_et - datetime.timedelta(minutes=window_min)
    cur = sum(v for t, v in bars if start <= _et(t) < now_et)
    t0, t1 = start.time(), now_et.time()
    per_day = {}
    for t, v in bars:
        te = _et(t)
        if te.date() >= now_et.date() or not _trading_day(te.date()):
            continue
        if t0 <= te.time() < t1 if t0 <= t1 else (te.time() >= t0 or te.time() < t1):
            per_day[te.date()] = per_day.get(te.date(), 0.0) + v
    first = min((_et(t).date() for t, _ in bars), default=now_et.date())
    trading, d = [], now_et.date() - datetime.timedelta(days=1)
    while d >= first and len(trading) < days:        # the last `days` NYSE trading days the bars cover (a day the
        if _trading_day(d):                          # stock had no bars in the window counts as 0: thin names)
            trading.append(d)
        d -= datetime.timedelta(days=1)
    base = sum(per_day.get(x, 0.0) for x in trading) / len(trading) if trading else 0.0
    return cur / max(base, FLOOR_SHARES), cur, base


def float_of(row: dict):
    for k in ('Float_Shares', 'Shares_Float', 'Float'):
        try:
            v = float(row.get(k))
            if v > 0:
                return v
        except (TypeError, ValueError):
            continue
    return None


def precheck(row: dict, price, settings) -> str:
    """Why the pick can't take a slot whatever its volume ('' when the volume decides)."""
    if price is None:
        return 'no price'
    if news_confirmed(row):
        if price >= settings.news_slot_max_price:
            return f"price {price} not under {settings.news_slot_max_price:g}"
        return ''
    flt = float_of(row)
    if price >= settings.news_slot_surge_max_price:
        return f"no up news, and price {price} not under {settings.news_slot_surge_max_price:g} for a surge"
    if flt is None or flt >= settings.news_slot_surge_max_float:
        return f"no up news, and float {flt} not under {settings.news_slot_surge_max_float:g} for a surge"
    return ''


def qualifies(row: dict, price, settings, bars: list, now: datetime.datetime, source: str = '') -> tuple:
    """(True, info) when the pick may take a slot ('news', or 'surge' without news), else (False, why not)."""
    why = precheck(row, price, settings)
    news = news_confirmed(row)
    big = float(getattr(settings, 'news_slot_large_min_dollars', 0) or 0)
    if why and not (news and big > 0 and price is not None and price >= settings.news_slot_max_price):
        return False, why
    ratio, cur, base = volume_ratio(bars, now, int(settings.news_slot_window_min))
    if why:
        # news_slot_large_min_dollars (SIP review 12/07 rank 16): a news play over the price cap takes a slot when its
        # usual dollar volume in the window is at least this much (a liquid large cap: ABT, ARGX, RBLX)
        if base * price < big:
            return False, f"{why}, and its usual window dollar volume {base * price:.0f} is under {big:.0f}"
    need = settings.news_slot_min_volume_ratio
    flt = float_of(row)
    if news and flt is not None and flt >= settings.news_slot_low_float:
        need *= 2                               # low float preferred: a big float needs twice the surge
    info = {'slot': 'news' if news else 'surge', 'news': news, 'ratio': round(ratio, 2), 'volume': cur,
            'baseline': round(base), 'need': need, 'float': flt, 'source': source}
    if ratio < need:
        return False, f"volume {ratio:.1f}x the usual, under {need:g}x ({source})"
    return True, info

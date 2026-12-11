# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
One stock's 1 minute bars for the news stack (the instant check, the volume after the news; later the volume
scanner): Alpaca market data first (feed `sip`: every US exchange, extended hours, trade counts), and when Alpaca
does not answer - no keys, the plan refuses recent SIP data (HTTP 403), an HTTP / network error, or no bars - Yahoo
(yfinance, today's bars with the extended hours) for that symbol. Each answer says which source gave it
(`source`: alpaca_sip | yahoo | none) and why Alpaca was passed over (`fallback`), so the checks record it.

Yahoo is per symbol: a market-wide scan can't fall back to it, so on a fallback the scanner works from the news,
hot list and SIP list symbols until Alpaca answers again.

Keys: APCA_API_KEY_ID / APCA_API_SECRET_KEY (secrets.py: the environment only), sent
as headers, never in a URL, an argv or a log; error texts are redacted.
"""

from __future__ import annotations

import datetime
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from .items import iso
from .secrets import Secrets

log = logging.getLogger('osa_news.bars')

BARS_URL = 'https://data.alpaca.markets/v2/stocks/bars'
SNAPSHOTS_URL = 'https://data.alpaca.markets/v2/stocks/snapshots'
ALPACA_PAUSE_SEC = 300          # after a refusal (no keys, HTTP 4xx), a timeout or a network error, Alpaca is skipped
_alpaca_paused = {'until': 0.0, 'why': ''}     # this long (Yahoo answers meanwhile): a slow pass doesn't wait twice


class BarsError(Exception):
    pass


def _redact(text: str, secrets) -> str:
    for v in secrets:
        if v:
            text = text.replace(v, '<redacted>')
    return text


def _keys(secrets) -> tuple:
    sec = secrets or Secrets()
    key, secret = sec.get('APCA_API_KEY_ID'), sec.get('APCA_API_SECRET_KEY')
    if not key or not secret:
        raise BarsError('no Alpaca keys')
    return key, secret


def _get(url: str, q: dict, keys: tuple, timeout: float, opener) -> dict:
    """One Alpaca market data GET (keys as headers, never in the URL); raises BarsError with the keys redacted."""
    req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(q)}",
                                 headers={'APCA-API-KEY-ID': keys[0], 'APCA-API-SECRET-KEY': keys[1],
                                          'Accept': 'application/json'})
    try:
        with opener(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as error:
        body = error.read()[:200].decode('utf-8', 'replace') if hasattr(error, 'read') else ''
        raise BarsError(_redact(f"HTTP {error.code}: {body}", keys)) from None
    except (OSError, ValueError) as error:
        raise BarsError(_redact(f"{type(error).__name__}: {error}", keys)) from None


def alpaca_bars_many(symbols, start: datetime.datetime, end: datetime.datetime | None = None, feed: str = 'sip',
                     timeout: float = 8, secrets: Secrets | None = None, opener=urllib.request.urlopen,
                     timeframe: str = '1Min', adjustment: str = 'raw', max_pages: int = 200) -> dict:
    """{symbol: bars} of several symbols in one request (paged: 10,000 bars a page over all of them), bars as
    dicts t (ISO), o, h, l, c, v, n, vw; a symbol without bars is left out. Raises BarsError."""
    keys = _keys(secrets)
    q = {'symbols': ','.join(symbols), 'timeframe': timeframe, 'start': iso(start), 'limit': 10000, 'feed': feed,
         'adjustment': adjustment, 'sort': 'asc'}
    if end is not None:
        q['end'] = iso(end)
    out, token = {}, None
    for _ in range(max_pages):
        doc = _get(BARS_URL, q if token is None else {**q, 'page_token': token}, keys, timeout, opener)
        for sym, rows in (doc.get('bars') or {}).items():
            out.setdefault(sym, []).extend(rows or [])
        token = doc.get('next_page_token')
        if not token:
            break
    else:
        raise BarsError(f"more than {max_pages} pages of bars")
    return out


def alpaca_bars(symbol: str, start: datetime.datetime, end: datetime.datetime | None = None, feed: str = 'sip',
                timeout: float = 8, secrets: Secrets | None = None, opener=urllib.request.urlopen,
                timeframe: str = '1Min', adjustment: str = 'raw') -> list:
    """Bars (1 minute unless timeframe says otherwise) from start (aware datetimes) as dicts t (ISO), o, h, l, c,
    v, n, vw; raises BarsError."""
    return alpaca_bars_many([symbol], start, end, feed, timeout, secrets, opener, timeframe, adjustment,
                            max_pages=20).get(symbol) or []


def alpaca_snapshots(symbols, feed: str = 'sip', timeout: float = 8, secrets: Secrets | None = None,
                     opener=urllib.request.urlopen) -> dict:
    """{symbol: snapshot} (latestTrade, latestQuote, minuteBar, dailyBar, prevDailyBar) of several symbols in one
    request; raises BarsError."""
    keys = _keys(secrets)
    doc = _get(SNAPSHOTS_URL, {'symbols': ','.join(symbols), 'feed': feed}, keys, timeout, opener)
    return {k: v for k, v in (doc or {}).items() if isinstance(v, dict)}


def yahoo_bars(symbol: str, timeout: float = 8) -> list:
    """Today's 1 minute bars with the extended hours from yfinance, in Alpaca's shape."""
    import yfinance as yf
    df = yf.Ticker(symbol).history(period='1d', interval='1m', prepost=True, timeout=timeout)
    if df is None or df.empty:
        return []
    out = []
    for ts, row in df.iterrows():
        out.append({'t': iso(ts.to_pydatetime()), 'o': float(row['Open']), 'h': float(row['High']),
                    'l': float(row['Low']), 'c': float(row['Close']), 'v': float(row['Volume'] or 0)})
    return out


def session_start(now: datetime.datetime) -> datetime.datetime:
    """Today's 4:00 US Eastern (the pre-market) for an aware now."""
    from .items import _et
    t = now.astimezone(_et())
    return t.replace(hour=4, minute=0, second=0, microsecond=0)


def alpaca_paused(clock=None) -> str:
    """Why Alpaca is paused now ('' when it isn't): a refusal, a timeout or a network error in the last
    ALPACA_PAUSE_SEC."""
    import time
    return _alpaca_paused['why'] if (clock or time.monotonic)() < _alpaca_paused['until'] else ''


def pause_alpaca(why: str, clock=None) -> None:
    import time
    _alpaca_paused.update(until=(clock or time.monotonic)() + ALPACA_PAUSE_SEC, why=str(why)[:120])


def minute_bars(symbol: str, now: datetime.datetime | None = None, timeout: float = 8, secrets=None,
                alpaca=alpaca_bars, yahoo=yahoo_bars, clock=None, feeds: str | None = None) -> dict:
    """{'bars': [...], 'source': 'alpaca_sip' | 'yahoo' | 'alpaca_iex' | 'none', 'fallback': why the first source was
    passed over}: today's bars from 4:00. Paid feeds (data_feeds.py, the default): Alpaca SIP first, Yahoo when Alpaca
    fails or has none; a refusal, a timeout or a network error pauses Alpaca for ALPACA_PAUSE_SEC (its reason is the
    fallback meanwhile). Free feeds: Yahoo first, Alpaca's free IEX feed as the backup."""
    import time
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if (feeds or _feeds_mode()) == 'free':
        why = ''
        try:
            bars = yahoo(symbol, timeout)
            if bars:
                return {'bars': bars, 'source': 'yahoo', 'fallback': ''}
            why = 'free feeds: yahoo: no bars'
        except Exception as error:              # noqa: BLE001 - the free backup answers
            why = f"free feeds: yahoo: {type(error).__name__}: {error}"[:160]
        try:
            bars = alpaca(symbol, session_start(now), feed='iex', timeout=timeout, secrets=secrets)
        except Exception as error:              # noqa: BLE001
            return {'bars': [], 'source': 'none', 'fallback': f"{why}; alpaca iex: {type(error).__name__}"[:240]}
        return {'bars': bars, 'source': 'alpaca_iex' if bars else 'none', 'fallback': why}
    t = (clock or time.monotonic)()
    why = ''
    if t < _alpaca_paused['until']:
        why = f"alpaca paused: {_alpaca_paused['why']}"[:160]
    else:
        try:
            bars = alpaca(symbol, session_start(now), timeout=timeout, secrets=secrets)
            if bars:
                return {'bars': bars, 'source': 'alpaca_sip', 'fallback': ''}
            why = 'alpaca: no bars'
        except BarsError as error:
            why = f"alpaca: {error}"[:160]
            _alpaca_paused.update(until=t + ALPACA_PAUSE_SEC, why=str(error)[:120])
        except Exception as error:              # noqa: BLE001 - any Alpaca failure falls back
            why = f"alpaca: {type(error).__name__}"[:160]
            _alpaca_paused.update(until=t + ALPACA_PAUSE_SEC, why=type(error).__name__)
    try:
        bars = yahoo(symbol, timeout)
    except Exception as error:                  # noqa: BLE001
        return {'bars': [], 'source': 'none', 'fallback': f"{why}; yahoo: {type(error).__name__}: {error}"[:240]}
    return {'bars': bars, 'source': 'yahoo' if bars else 'none', 'fallback': why}


def _feeds_mode() -> str:
    from .data_feeds import mode
    return mode()


def quote_from_bars(res: dict) -> dict:
    """The instant check's quote from minute bars: last, VWAP, volume, open, high, low, last bar time, source."""
    bars = res.get('bars') or []
    out = {'source': res.get('source', 'none')}
    if res.get('fallback'):
        out['fallback'] = res['fallback']
    if not bars:
        return out
    vol = sum(b.get('v') or 0 for b in bars)
    pv = sum(((b['h'] + b['l'] + b['c']) / 3.0) * (b.get('v') or 0) for b in bars)
    out.update({'last': float(bars[-1]['c']), 'vwap': pv / vol if vol > 0 else None, 'volume': float(vol),
                'open': float(bars[0]['o']), 'high': max(b['h'] for b in bars), 'low': min(b['l'] for b in bars),
                'time': bars[-1]['t'], 'trades': sum(b.get('n') or 0 for b in bars) or None})
    return out


def volume_after(bars: list, at: datetime.datetime, minutes=(1, 5, 15, 30), before_min: int = 30,
                 floor_shares: float = 2000) -> dict:
    """The volume in the minutes after `at` (a news item's time) against the stock's own volume per minute in the
    `before_min` minutes before it (floored at floor_shares a window: thin pre-market baselines), with the price
    move: {'5': {'volume': v, 'ratio': r, 'move': m}, ...}. Only windows the bars already cover."""
    from .items import parse_iso
    at = at.astimezone(datetime.timezone.utc)
    rows = [(parse_iso(b['t']), b) for b in bars]
    rows = [(t, b) for t, b in rows if t is not None]
    pre = [b for t, b in rows if at - datetime.timedelta(minutes=before_min) <= t < at]
    per_min = sum(b.get('v') or 0 for b in pre) / float(before_min)
    base_px = pre[-1]['c'] if pre else None
    last_t = rows[-1][0] if rows else None
    out = {}
    for m in minutes:
        if last_t is None or last_t < at + datetime.timedelta(minutes=m - 1):
            continue
        win = [b for t, b in rows if at <= t < at + datetime.timedelta(minutes=m)]
        v = sum(b.get('v') or 0 for b in win)
        out[str(m)] = {'volume': v, 'ratio': round(v / max(per_min * m, floor_shares), 2),
                       'move': round(win[-1]['c'] / base_px - 1, 4) if win and base_px else None}
    return out

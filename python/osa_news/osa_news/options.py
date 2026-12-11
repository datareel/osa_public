# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Options activity for the instant check (a note only, 0 points, until the learning job can measure it - like the
volume after the news): today's option volume of the nearest expiries, from Alpaca's OPRA snapshots first and
Yahoo's option chain when Alpaca fails (no keys, no OPRA, an HTTP error, nothing returned). The answer says which
source gave it and why Alpaca was passed over:

  call_volume, put_volume   today's volume of the contracts expiring within near_days
  call_put_ratio            call volume / put volume
  volume_oi                 all their volume / their open interest (Yahoo has the open interest; Alpaca's
                            snapshots don't carry it: None then)
  ntm_short_calls           volume of the calls expiring within short_days with a strike within ntm_pct of the price
  jump                      the change of call_volume since the item's previous check (the first check: None)

Keys: APCA_API_KEY_ID / APCA_API_SECRET_KEY (secrets.py), sent as headers only; errors redacted.
"""

from __future__ import annotations

import datetime
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from .secrets import Secrets

SNAP_URL = 'https://data.alpaca.markets/v1beta1/options/snapshots/'
OPRA_PAUSE_SEC = 300            # after a refusal or a timeout, Alpaca's options are skipped this long (Yahoo answers)
YAHOO_TIMEOUT_SEC = 10          # the most Yahoo's option chains may take (yfinance has no timeout of its own)
_opra_paused = {'until': 0.0, 'why': ''}
OCC = re.compile(r'^(?P<root>[A-Z.]{1,6})(?P<yy>\d\d)(?P<mm>\d\d)(?P<dd>\d\d)(?P<cp>[CP])(?P<strike>\d{8})$')


class OptionsError(Exception):
    pass


def parse_occ(symbol: str):
    """('C' | 'P', expiry date, strike) of an OCC option symbol, or None."""
    m = OCC.match(symbol or '')
    if not m:
        return None
    exp = datetime.date(2000 + int(m['yy']), int(m['mm']), int(m['dd']))
    return m['cp'], exp, int(m['strike']) / 1000.0


def alpaca_contracts(symbol: str, today: datetime.date, near_days: int = 30, timeout: float = 8, secrets=None,
                     opener=urllib.request.urlopen) -> list:
    """[{'type', 'expiry', 'strike', 'volume', 'oi'}] of the contracts expiring within near_days (OPRA feed)."""
    sec = secrets or Secrets()
    key, secret = sec.get('APCA_API_KEY_ID'), sec.get('APCA_API_SECRET_KEY')
    if not key or not secret:
        raise OptionsError('no Alpaca keys')
    q = {'feed': 'opra', 'limit': 1000, 'expiration_date_lte': (today + datetime.timedelta(days=near_days)).isoformat()}
    out, token = [], None
    for _ in range(10):
        qq = dict(q, page_token=token) if token else q
        req = urllib.request.Request(SNAP_URL + urllib.parse.quote(symbol) + '?' + urllib.parse.urlencode(qq),
                                     headers={'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret})
        try:
            with opener(req, timeout=timeout) as resp:
                doc = json.loads(resp.read())
        except urllib.error.HTTPError as error:
            raise OptionsError(f"HTTP {error.code}") from None
        except (OSError, ValueError) as error:
            raise OptionsError(type(error).__name__) from None
        for occ, snap in (doc.get('snapshots') or {}).items():
            p = parse_occ(occ)
            if not p:
                continue
            bar = (snap or {}).get('dailyBar') or {}
            out.append({'type': p[0], 'expiry': p[1], 'strike': p[2], 'volume': float(bar.get('v') or 0), 'oi': None})
        token = doc.get('next_page_token')
        if not token:
            break
    return out


def yahoo_contracts(symbol: str, today: datetime.date, near_days: int = 30, max_expiries: int = 3) -> list:
    """The same from Yahoo's option chain (yfinance), with the open interest."""
    import yfinance as yf
    tk = yf.Ticker(symbol)
    out = []
    for exp in (tk.options or [])[:max_expiries]:
        d = datetime.date.fromisoformat(exp)
        if (d - today).days > near_days:
            break
        ch = tk.option_chain(exp)
        for typ, df in (('C', ch.calls), ('P', ch.puts)):
            for _, r in df.iterrows():
                out.append({'type': typ, 'expiry': d, 'strike': float(r['strike']),
                            'volume': float(r.get('volume') or 0) if r.get('volume') == r.get('volume') else 0.0,
                            'oi': float(r.get('openInterest') or 0) if r.get('openInterest') == r.get('openInterest')
                            else 0.0})
    return out


def summarize(contracts: list, price, today: datetime.date, short_days: int = 14, ntm_pct: float = 0.10) -> dict:
    calls = [c for c in contracts if c['type'] == 'C']
    puts = [c for c in contracts if c['type'] == 'P']
    cv, pv = sum(c['volume'] for c in calls), sum(c['volume'] for c in puts)
    oi = [c['oi'] for c in contracts if c.get('oi') is not None]
    ntm = 0.0
    if price:
        ntm = sum(c['volume'] for c in calls if (c['expiry'] - today).days <= short_days
                  and abs(c['strike'] / price - 1) <= ntm_pct)
    return {'call_volume': cv, 'put_volume': pv, 'call_put_ratio': round(cv / pv, 2) if pv else None,
            'volume_oi': round((cv + pv) / sum(oi), 3) if oi and sum(oi) > 0 else None,
            'ntm_short_calls': ntm, 'contracts': len(contracts)}


YAHOO_PAUSE_SEC = 300           # after a Yahoo timeout, the bounded Yahoo calls are skipped this long
YAHOO_IN_FLIGHT = 2             # at most this many bounded Yahoo calls running at once (a hung one counts)
_yahoo = {'until': 0.0, 'running': 0}
_yahoo_lock = __import__('threading').Lock()


def _bounded(fn, timeout: float, clock=None):
    """fn() with a time limit (yfinance has none) on a daemon thread, so a hung call never holds up the process's
    exit (osa_news_manager.sh stop --wait): TimeoutError after timeout s, after which Yahoo is skipped for
    YAHOO_PAUSE_SEC; at most YAHOO_IN_FLIGHT calls run at once (a timed-out one keeps its place until it ends)."""
    import queue
    import threading
    import time
    now = (clock or time.monotonic)()
    with _yahoo_lock:
        if now < _yahoo['until']:
            raise TimeoutError('yahoo paused after a timeout')
        if _yahoo['running'] >= YAHOO_IN_FLIGHT:
            raise TimeoutError('yahoo busy')
        _yahoo['running'] += 1
    box = queue.Queue(maxsize=1)

    def run():
        try:
            box.put(('ok', fn()))
        except BaseException as error:          # noqa: BLE001 - handed to the caller
            box.put(('err', error))
        finally:
            with _yahoo_lock:
                _yahoo['running'] -= 1
    threading.Thread(target=run, daemon=True, name='osa-yahoo').start()
    try:
        kind, value = box.get(timeout=timeout)
    except queue.Empty:
        with _yahoo_lock:
            _yahoo['until'] = (clock or time.monotonic)() + YAHOO_PAUSE_SEC
        raise TimeoutError(f"yahoo took over {timeout:g} s") from None
    if kind == 'err':
        raise value
    return value


def activity(symbol: str, price, now: datetime.datetime | None = None, previous: dict | None = None,
             alpaca=alpaca_contracts, yahoo=yahoo_contracts, clock=None) -> dict:
    """Options activity of a stock today (summarize) with its source, the fallback reason and the jump since the
    previous check's call volume. A refusal or a timeout pauses Alpaca's options OPRA_PAUSE_SEC; Yahoo's chain
    has YAHOO_TIMEOUT_SEC."""
    import time
    from .data_feeds import mode as feeds_mode
    now = now or datetime.datetime.now(datetime.timezone.utc)
    today = now.date()
    t = (clock or time.monotonic)()
    why, source, contracts = '', 'none', []
    if feeds_mode() == 'free':                  # free feeds (data_feeds.py): no OPRA, Yahoo's chain only
        why = 'free feeds: no OPRA'
    elif t < _opra_paused['until']:
        why = f"alpaca paused: {_opra_paused['why']}"
    else:
        try:
            contracts = alpaca(symbol, today)
            if contracts:
                source = 'alpaca_opra'
            else:
                why = 'alpaca: no contracts'
        except OptionsError as error:
            why = f"alpaca: {error}"
            _opra_paused.update(until=t + OPRA_PAUSE_SEC, why=str(error)[:80])
        except Exception as error:              # noqa: BLE001
            why = f"alpaca: {type(error).__name__}"
            _opra_paused.update(until=t + OPRA_PAUSE_SEC, why=type(error).__name__)
    if not contracts:
        try:
            contracts = _bounded(lambda: yahoo(symbol, today), YAHOO_TIMEOUT_SEC)
            source = 'yahoo' if contracts else 'none'
        except Exception as error:              # noqa: BLE001 - a timeout too
            why += f"; yahoo: {type(error).__name__}"
            contracts = []
    out = summarize(contracts, price, today) if contracts else {}
    out.update(source=source, fallback=why)
    prev = (previous or {}).get('call_volume')
    out['jump'] = (out.get('call_volume', 0) - prev) if prev is not None and out.get('call_volume') is not None else None
    return out

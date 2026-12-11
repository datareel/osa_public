# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The instant check of a hot item (hot.py): does the stock's chart and its company confirm the news rating, or
should it be downgraded (or, for a short squeeze setup, upgraded)? Lookups plus at most one quote, so a
headline is rated and checked within seconds of being read.

Technical (facts.py: the screener tables' 20 / 50 / 200 day averages, RSI, ATR, 52 week high; the quote:
today's 1 minute bars with the extended hours, one request):
  trend       price over / under the 20 and 50 day averages
  RSI         over 85 on up news: already run (-1)
  VWAP        price over today's VWAP confirms up news, under it confirms down news
  gap vs ATR  today's move already over gap_atr_max (3) ATRs on up news: the move is done (-1)
  resistance  within 3% under the 52 week high on up news: a ceiling (note only)
  volume      today's volume against the average: a surge (2x+ by now) confirms the news
Fundamental (facts.py: the screener tables, the nightly facts cache, the FAM fundamentals cache):
  float         under 20M shares: moves harder (+ on explode / up_lot)
  short float   over 15% on up news: squeeze fuel (+)
  cash runway   under 6 months on up news: an offering is likely next (-1)
  offerings     an S-1 / S-3 / 424B or an offering headline in the last 90 days (the news database) on up news:
                the shelf can sell into the move (-1)
  market cap    under $50M: micro cap, the move can reverse (note)

The result goes on the hot list entry (`check`): verdict confirm / downgrade / upgrade, the rating after the
check (`rating_after`), the points and reasons, the quote and the seconds it took.

Provisional (news 24x7): without bars of the current session - the market closed (overnight, a weekend, a holiday),
or no quote at all - the quote's VWAP and volume are not the session's, so they score nothing and the check is
`provisional` (with `provisional_why`). The news manager checks provisional entries again once the session has
bars (manager.recheck_provisional), and the 4:00 queue pass checks the queued ones.
"""

from __future__ import annotations

import json
import logging
import os
import time

from . import paths
from .facts import Facts
from .items import iso, parse_iso, utc_now
from .rating import RATINGS, SCORE, UP

log = logging.getLogger('osa_news.check')

DEFAULTS = {
    'quote': True,              # ask for today's 1 minute bars (one request); False: lookups only
    'quote_timeout_sec': 8,
    'rsi_hot': 85,
    'gap_atr_max': 3.0,
    'low_float': 20e6,
    'high_short': 0.15,
    'runway_months_min': 6,
    'micro_cap': 50e6,
    'volume_surge': 2.0,
    'offering_days': 90,
    'stale_bars_min': 15,       # a quote whose last bar is older than this is not the session's: provisional
    'options': True,            # options activity (options.py: Alpaca OPRA, else Yahoo's chain): a note, 0 points
    'shadow_yahoo': True,       # the Alpaca month: Yahoo's bars too, next to Alpaca's (volume after the news, the lag)
}
STEP_DOWN = {'explode': 'up_lot', 'up_lot': 'up_little', 'up_little': 'up_little', 'down_little': 'down_little',
             'down_lot': 'down_little', 'dumped': 'down_lot'}
STEP_UP = {'up_lot': 'explode', 'up_little': 'up_lot', 'explode': 'explode', 'down_little': 'down_lot',
           'down_lot': 'dumped', 'dumped': 'dumped'}


def yahoo_quote(symbol: str, timeout: float = 8) -> dict:
    """Today's 1 minute bars with the extended hours (yfinance, one request): last, VWAP, volume, open, change."""
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    bars = yf.Ticker(symbol).history(period='1d', interval='1m', prepost=True, timeout=timeout)
    if bars is None or bars.empty:
        return {}
    typical = (bars['High'] + bars['Low'] + bars['Close']) / 3.0
    vol = bars['Volume'].fillna(0)
    vwap = float((typical * vol).sum() / vol.sum()) if vol.sum() > 0 else None
    return {'last': float(bars['Close'].iloc[-1]), 'vwap': vwap, 'volume': float(vol.sum()),
            'open': float(bars['Open'].iloc[0]), 'high': float(bars['High'].max()), 'low': float(bars['Low'].min()),
            'time': iso(bars.index[-1].to_pydatetime())}


def fam_dir(data: str) -> str:
    """The FAM fundamentals cache: var/osa_fam/fundamentals, proc/osa_fam/fundamentals until the 2026-11-02n
    migration."""
    from .datapaths import pick
    return str(pick(os.path.join(data, 'var', 'osa_fam', 'fundamentals'),
                    os.path.join(data, 'proc', 'osa_fam', 'fundamentals')))


def fam_fundamentals(data: str, symbol: str) -> dict:
    """The FAM fundamentals cache row ($OSA_DATA/var/osa_fam/fundamentals/<SYM>.json), when there is one."""
    try:
        with open(os.path.join(fam_dir(data), f"{symbol.upper()}.json"), encoding='utf-8') as handle:
            row = json.load(handle).get('row') or {}
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for src, key in (('Cash_Runway_Months', 'runway_months'), ('Total_Cash', 'total_cash'),
                     ('Operating_Cash_Flow', 'operating_cash_flow'), ('Float_Shares', 'float_shares'),
                     ('Short_Percent_Of_Float', 'short_float'), ('Market_Cap', 'market_cap'),
                     ('Employees', 'employees')):
        if row.get(src) is not None:
            out[key] = row[src]
    return out


def recent_offering(data: str, symbol: str, days: int, before=None) -> str:
    """The newest offering filing or headline of the last `days` days (the news database), or ''."""
    from .reader import news_for
    for i in news_for(symbol, days=days, data=data):
        if before and (i.get('time') or '') >= before:
            continue
        if 'Offering' in (i.get('tags') or []) or i.get('rating_rule') == 'offering':
            return f"{i.get('time', '')[:10]} {i.get('title', '')[:80]}"
    return ''


SHADOW_TIMEOUT_SEC = 3.0         # the most the Yahoo shadow may add to a check


def bars_quote(symbol: str, timeout: float = 8, shadow: bool = False) -> dict:
    """Today's 1 minute bars, Alpaca SIP first and Yahoo when Alpaca fails (bars.py), as the check's quote (with
    its source, and the bars themselves under '_bars' for the volume after the news). shadow: when Alpaca answered,
    Yahoo's bars too (under '_shadow_bars'), to compare the two over the Alpaca month."""
    from .bars import minute_bars, quote_from_bars, yahoo_bars
    res = minute_bars(symbol, timeout=timeout)
    q = quote_from_bars(res)
    q['_bars'] = res.get('bars') or []
    if shadow and res.get('source') == 'alpaca_sip':
        try:                                    # time-bounded: the shadow never slows a check much
            from .options import _bounded
            q['_shadow_bars'] = _bounded(lambda: yahoo_bars(symbol, timeout), SHADOW_TIMEOUT_SEC)
        except Exception as error:              # noqa: BLE001 - the shadow never fails a check (a timeout too)
            q['_shadow_error'] = type(error).__name__
    return q


def _lag_sec(bars: list, now) -> float | None:
    """Seconds from the last bar's start to now (how far behind a source is)."""
    t = parse_iso(bars[-1]['t']) if bars else None
    return round((now - t).total_seconds(), 1) if t is not None else None


class Checker:
    def __init__(self, data=None, settings=None, facts=None, quote=None, clock=utc_now, options=None):
        self.data = data or paths.data_dir()
        self.settings = {**DEFAULTS, **(settings or {})}
        self.facts = facts or Facts(self.data)
        self.quote = quote if quote is not None else bars_quote
        if options is None and quote is None:   # the real quotes: the real options too (a given quote: none)
            from .options import activity as options
        self.options = options
        self.clock = clock

    def check(self, entry: dict) -> dict:
        t0 = time.time()
        s = self.settings
        sym, rating = entry['symbol'], entry['rating']
        up = rating in UP
        f = {**fam_fundamentals(self.data, sym), **{k: v for k, v in self.facts.get(sym).items() if v is not None}}
        q = {}
        if s['quote']:
            try:
                try:
                    q = self.quote(sym, s['quote_timeout_sec'], shadow=s['shadow_yahoo']) or {}
                except TypeError:               # a quote function without the shadow (tests, yahoo_quote)
                    q = self.quote(sym, s['quote_timeout_sec']) or {}
            except Exception as error:      # noqa: BLE001 - checked on the lookups alone
                q = {'error': f"{type(error).__name__}: {error}"[:120]}
        points, reasons = 0, []
        last_bar = parse_iso(q.get('time')) if q.get('time') else None
        now_dt = self.clock()
        stale = last_bar is not None and (now_dt - last_bar).total_seconds() > s['stale_bars_min'] * 60
        provisional_why = ('no quote' if not q.get('last') else
                           f"no bars of this session (last bar {q.get('time')})" if stale else '')

        def note(pts, text):
            nonlocal points
            points += pts
            reasons.append(f"{'+' if pts > 0 else ''}{pts} {text}" if pts else text)

        price = q.get('last') or f.get('price')
        # technical
        sma20, sma50 = f.get('sma20_pct'), f.get('sma50_pct')
        if sma20 is not None and sma50 is not None:
            trend_up = sma20 > 0 and sma50 > 0
            trend_down = sma20 < 0 and sma50 < 0
            if up and trend_down:
                note(0, 'trend: under the 20 and 50 day averages')
            elif not up and trend_up:
                note(0, 'trend: over the 20 and 50 day averages')
            else:
                note(0, f"trend {'up' if trend_up else 'down' if trend_down else 'mixed'}")
        rsi = f.get('rsi')
        if up and rsi is not None and rsi > s['rsi_hot']:
            note(-1, f"RSI {rsi:.0f}: already run")
        if q.get('vwap') and q.get('last') and not stale:
            over = q['last'] >= q['vwap']
            if over == up:
                note(1, f"price {'over' if over else 'under'} VWAP {q['vwap']:.2f}")
            else:
                note(-1, f"price {'over' if over else 'under'} VWAP {q['vwap']:.2f} against the news")
        prev = None
        change = f.get('change')
        if price and change is not None and change > -1:
            prev = price / (1 + change)
        atr = f.get('atr')
        if up and atr and prev and price:
            moved = (price - prev) / atr
            if moved > s['gap_atr_max']:
                note(-1, f"already up {moved:.1f} ATRs today: the move may be done")
        high52 = f.get('high52_pct')
        if up and high52 is not None and -0.03 <= high52 <= 0:
            note(0, f"{-high52:.1%} under the 52 week high: resistance")
        avg = f.get('avg_volume')
        if q.get('volume') and avg and not stale:
            ratio = q['volume'] / avg
            if ratio >= s['volume_surge']:
                note(1, f"volume {ratio:.1f}x the daily average already")
        vol_after = {}
        pub = parse_iso(entry.get('published'))
        if q.get('_bars') and pub is not None and not stale:      # the first clue: volume building behind the news
            from .bars import volume_after
            vol_after = volume_after(q['_bars'], pub)
            best = max(vol_after.items(), key=lambda kv: int(kv[0])) if vol_after else None
            if best:
                note(0, f"volume after the news ({best[0]} min): {best[1]['ratio']:.1f}x its own pace before it")
        shadow = None
        if '_shadow_bars' in q or '_shadow_error' in q:     # Yahoo next to Alpaca: no score, for the learn job
            from .bars import volume_after as _va
            sb = q.get('_shadow_bars') or []
            shadow = {'source': 'yahoo', 'error': q.get('_shadow_error'), 'bars': len(sb),
                      'lag_sec': _lag_sec(sb, now_dt),
                      'volume_after': _va(sb, pub) if sb and pub is not None else {}}
        opts = None
        if s['options'] and s['quote'] and self.options is not None:     # options activity: a note only (0 points)
            try:
                opts = self.options(sym, price, now_dt, previous=(entry.get('check') or {}).get('options'))
                if opts.get('call_volume') is not None:
                    note(0, f"options ({opts['source']}): calls {opts['call_volume']:.0f} / puts "
                            f"{opts['put_volume']:.0f}, near calls {opts['ntm_short_calls']:.0f}"
                            + (f", jump {opts['jump']:+.0f}" if opts.get('jump') is not None else ''))
            except Exception as error:          # noqa: BLE001 - options never fail a check
                opts = {'source': 'none', 'fallback': f"{type(error).__name__}"}
        # fundamental
        flt = f.get('float_shares')
        if flt and flt < s['low_float'] and rating in ('explode', 'up_lot'):
            note(1, f"low float {flt / 1e6:.1f}M")
        short = f.get('short_float')
        if up and short is not None and short >= s['high_short']:
            note(1, f"short float {short:.0%}: squeeze fuel")
        runway = f.get('runway_months')
        if up and runway is not None and runway < s['runway_months_min']:
            note(-1, f"cash runway {runway:.1f} months: an offering is likely")
        if up:
            off = recent_offering(self.data, sym, s['offering_days'], before=entry.get('published'))
            if off:
                note(-1, f"recent offering / shelf: {off}")
        cap = f.get('market_cap')
        if cap and cap < s['micro_cap']:
            note(0, f"micro cap ${cap / 1e6:.0f}M: can reverse")
        # the verdict: points in the news' direction confirm or upgrade it, points against downgrade it
        after = rating
        if points <= -2 or (points == -1 and rating in ('explode', 'dumped')):
            after, verdict = STEP_DOWN[rating], 'downgrade'
        elif points >= 3 and rating in ('up_lot', 'down_lot'):
            after, verdict = STEP_UP[rating], 'upgrade'
        else:
            verdict = 'confirm'
        if not up and points <= -2:       # down news the chart ignores: still down, one step less
            after = STEP_DOWN[rating]
        if provisional_why:
            reasons.append(f"provisional: {provisional_why}; checked again when the session has bars")
        return {'verdict': verdict, 'rating_after': after, 'points': points, 'reasons': reasons,
                'provisional': bool(provisional_why), 'provisional_why': provisional_why,
                'quote': {k: v for k, v in q.items() if k in ('last', 'vwap', 'volume', 'time', 'error', 'source',
                                                              'fallback', 'trades')},
                'volume_after': vol_after,
                'lag_sec': _lag_sec(q.get('_bars') or [], now_dt),
                'shadow': shadow, 'options': opts,
                'facts': {k: f.get(k) for k in ('price', 'avg_volume', 'float_shares', 'short_float', 'market_cap',
                                                'runway_months', 'rsi', 'atr') if f.get(k) is not None},
                'checked': iso(self.clock()), 'seconds': round(time.time() - t0, 2)}


def last_real(entry: dict) -> str:
    """The rating after the entry's last real (not provisional) check, or ''."""
    prev = entry.get('check') or {}
    if prev and not prev.get('provisional'):
        return prev.get('rating_after') or ''
    return entry.get('real_rating') or ''


def kept_rating(entry: dict, result: dict) -> str:
    """The rating after a new check: a provisional check (no session bars) never makes an entry look stronger
    than its last real check did - even after other provisional checks in between (the 20:00 refresh, then the
    03:58 pass): of the two ratings the weaker one (by its size, up or down) is kept."""
    new = result['rating_after']
    real = last_real(entry)
    if result.get('provisional') and real in SCORE:
        return min(new, real, key=lambda r: abs(SCORE[r]))     # the weaker of the two
    return new


def store(entry: dict, result: dict) -> dict:
    """Puts a check on its hot list entry: the rating after it (kept_rating), and the last real check's rating
    kept as real_rating while provisional checks follow it."""
    real = last_real(entry)
    result = {**result, 'rating_after': kept_rating(entry, result)}
    if result.get('provisional'):
        if real:
            entry['real_rating'] = real
    else:
        entry.pop('real_rating', None)
    entry['check'] = result
    entry['rating_after'] = result['rating_after']
    return entry


def apply(data: str, key: str, result: dict) -> dict | None:
    """Writes a check onto its hot list entry and logs its timing (events.jsonl 'checked'). Returns the entry."""
    from .hot import _write, hot_dir
    path = os.path.join(hot_dir(data), 'hot_list.json')
    try:
        with open(path, encoding='utf-8') as handle:
            doc = json.load(handle)
    except (OSError, ValueError):
        return None
    entry = next((e for e in doc.get('items') or [] if e.get('key') == key), None)
    if entry is None:
        return None
    newer = (entry.get('check') or {}).get('checked') or ''
    if newer and result.get('checked') and newer > result['checked']:
        log.debug("%s: check from %s dropped, the entry has a newer one from %s", key, result['checked'], newer)
        return entry                        # a newer check (a queue pass) landed while this one ran: it stays
    store(entry, result)
    _write(path, doc)
    pub = parse_iso(entry.get('published'))
    checked = parse_iso(result['checked'])
    with open(os.path.join(hot_dir(data), 'events.jsonl'), 'a', encoding='utf-8') as handle:
        handle.write(json.dumps({'event': 'checked', 'key': key, 'symbol': entry['symbol'], 'rating': entry['rating'],
                                 'verdict': result['verdict'], 'rating_after': result['rating_after'],
                                 'checked': result['checked'], 'check_sec': result['seconds'],
                                 'provisional': result.get('provisional'),
                                 'source': (result.get('quote') or {}).get('source'),
                                 'lag_sec': result.get('lag_sec'), 'volume_after': result.get('volume_after'),
                                 'shadow': {k: (result.get('shadow') or {}).get(k) for k in ('lag_sec', 'volume_after')}
                                 if result.get('shadow') else None,
                                 'options': {k: (result.get('options') or {}).get(k)
                                             for k in ('source', 'call_volume', 'put_volume', 'call_put_ratio',
                                                       'volume_oi', 'ntm_short_calls', 'jump')}
                                 if result.get('options') else None,
                                 'checked_sec': round((checked - pub).total_seconds(), 1) if pub and checked else None})
                     + '\n')
    return entry


def tradeable(entry: dict) -> bool:
    """A hot entry a long news trade may act on: checked, and still explode / up_lot after the check."""
    c = entry.get('check') or {}
    return bool(c) and c.get('rating_after') in ('explode', 'up_lot')


assert set(STEP_DOWN) == set(RATINGS) == set(SCORE)

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Shadow resting orders (bot toolkit; design rule 11/05 "bot flush-buy, VWAP-sell" and "the bots that lose are getting
trapped by other bots"). SHADOW ONLY: the engine returns ledger lines, it never places, changes or cancels an order.

For every mapped level (level_map.json: pdh / pdl / pdc / pmh / pml / round / call_oi / put_oi; levels within
merge_atr5 5 minute ATRs of each other are one level, all their types kept) under the price:
  buy     level minus the typical overshoot (the level type's median sweep depth, sweeps table, in daily ATRs x the
          ticker's daily ATR; at least min_overshoot) - a resting limit at the far end of the sweep, not at the level
  stop    level minus the p75 sweep depth minus stop_buffer, moved off a round number: a stop within 5 cents of a
          whole / half dollar goes 8 cents under it (never where the hunted stops sit)
  exit    the session VWAP minus exit_vwap_cents (20: the 11/02-11/05 study, selling 20 cents before VWAP beat
          selling at VWAP), following the VWAP, never under the fill + 5 cents (losers leave by the stop or time)
A level is armed ('rest') when the price is at least min_gap_atr5 5 minute ATRs over it, the buy is within
reach_atr5 of the price, and the exit is at least min_rr times the risk over the buy, between first_rest and
last_fill; it is cancelled ('cancel') when the VWAP exit falls under that reward or at last_fill. A bar trading a
cent through the buy fills it ('fill', at the buy or the bar's open when it opened under it); one shadow position per
ticker. Then per bar (stops first, the fill bar counts only for the stop): 'exit' why 'stop' | 'vwap' | 'time'
(time_stop_min) | 'flatten'; a stopped trade whose VWAP exit is reached later the same day gets a 'trapped' line (the
learning tag for hunted levels). Sized size_usd (default $2,000) a trade.

Every line carries the event clock (live.clock), the regime tag (live.regime) and the minutes since the last group
low sync; group syncs are their own 'bot_group_sync' lines.
"""

from __future__ import annotations

import dataclasses
import datetime

from . import live
from .levels import DEFAULT_SWEEP, is_round

EVENT = 'bot_shadow'
SYNC_EVENT = 'bot_group_sync'
TYPE_ORDER = ('pdl', 'pml', 'put_oi', 'pdc', 'round', 'pdh', 'pmh', 'call_oi')


def px(x: float) -> float:
    return round(x, 4) if abs(x) < 1 else round(x, 2)


def _hhmm(s: str) -> datetime.time:
    h, m = str(s).split(':')
    return datetime.time(int(h), int(m))


@dataclasses.dataclass
class Params:
    size_usd: float = 2000.0
    exit_vwap_cents: float = 20.0
    stop_buffer: float = 0.03
    stop_mult: float = 1.0              # x the p75 sweep depth (the replay's wider-stop variants)
    min_overshoot: float = 0.02
    min_rr: float = 1.0
    reach_atr5: float = 6.0
    min_gap_atr5: float = 0.5
    merge_atr5: float = 0.1
    first_rest: str = '09:35'
    last_fill: str = '15:30'
    flatten: str = '15:55'
    time_stop_min: int = 90
    max_rests_per_level: int = 2
    max_fills_per_ticker: int = 3
    sync_min_names: int = 3
    sync_window_min: int = 3
    sync_skip_open_min: int = 5

    @classmethod
    def from_settings(cls, s) -> 'Params':
        """The trade settings' bot_* fields (bot_size_usd ...) over the defaults."""
        kw = {}
        for f in dataclasses.fields(cls):
            v = getattr(s, 'bot_' + f.name, None)
            if v is not None:
                kw[f.name] = type(f.default)(v)
        return cls(**kw)


def off_round(stop: float) -> float:
    if is_round(stop, 0.05):
        return px(round(stop * 2) / 2 - 0.08)
    return px(stop)


class Engine:
    """The shadow book of one session. feed_minute(t, rows) per closed minute (rows = {ticker: 1 minute row},
    SPY included for the regime) returns [(event, fields)]."""

    def __init__(self, level_map: dict, params: Params | None = None, spy: str = 'SPY'):
        self.map = level_map or {}
        self.p = params or Params()
        self.spy = spy
        self.tk = dict(self.map.get('tickers') or {})
        self.inverse = set(self.map.get('inverse') or [])
        self.sweeps = self.map.get('sweeps') or {}
        self.run = {t: live.Running(e.get('pdc')) for t, e in self.tk.items()}
        self.spy_run = live.Running((self.map.get('spy') or {}).get('pdc'))
        self.pm = {}                    # ticker -> [high, low] of today's pre-market
        self.levels = {}                # ticker -> [merged level dicts] (built at the first regular bar)
        self.orders = {}                # (ticker, key) -> resting order dict
        self.rests = {}                 # (ticker, key) -> rests so far
        self.done = set()               # (ticker, key) filled once: never again today
        self.pos = {}                   # ticker -> open shadow position
        self.fills = {}                 # ticker -> fills so far
        self.watch = []                 # stopped trades watched for 'trapped'
        self.reg = {'regime': 'unknown'}
        self.last_sync = {}             # side -> datetime of its last sync line
        self.trades = []                # closed trades (the replay's table)

    # ------------------------------------------------------------ levels
    def _sweep(self, typ: str, atr_d: float | None) -> tuple:
        s = self.sweeps.get(typ) or self.sweeps.get('all') or DEFAULT_SWEEP
        if atr_d and s.get('median_atr') is not None and s.get('p75_atr') is not None:
            return s['median_atr'] * atr_d, s['p75_atr'] * atr_d
        return float(s.get('median_usd') or 0.25), float(s.get('p75_usd') or 0.62)

    def _build_levels(self, t: str) -> list:
        e = self.tk[t]
        raw = [dict(x) for x in e.get('levels') or []]
        have = {x['type'] for x in raw}
        if t in self.pm:
            if 'pmh' not in have:
                raw.append({'type': 'pmh', 'price': round(self.pm[t][0], 2)})
            if 'pml' not in have:
                raw.append({'type': 'pml', 'price': round(self.pm[t][1], 2)})
        a5 = e.get('atr5') or 0.0
        raw.sort(key=lambda x: -x['price'])
        merged = []
        for x in raw:
            if merged and merged[-1]['price'] - x['price'] <= self.p.merge_atr5 * a5:
                merged[-1]['types'].append(x['type'])
                continue
            merged.append({'price': x['price'], 'types': [x['type']]})
        out = []
        for m in merged:
            types = sorted(set(m['types']), key=lambda k: TYPE_ORDER.index(k) if k in TYPE_ORDER else 99)
            sw = [self._sweep(k, e.get('atr_d')) for k in types]
            over = max(self.p.min_overshoot, max(a for a, _ in sw))
            deep = max(b for _, b in sw) * self.p.stop_mult
            L = m['price']
            buy = px(L - over)
            stop = off_round(L - max(deep, over + 0.02) - self.p.stop_buffer)
            if stop >= buy - 0.02:
                stop = off_round(buy - 0.05)
            out.append({'key': f"{types[0]}@{L:g}", 'types': types, 'level': L, 'buy': buy, 'stop': stop,
                        'overshoot': round(over, 3), 'sweep_p75': round(deep, 3)})
        return out

    # ------------------------------------------------------------ helpers
    def _ctx(self, at: datetime.datetime) -> dict:
        low = self.last_sync.get('low')
        return {'clock': live.clock(at), 'regime': dict(self.reg),
                'group_low_sync_min': round((at - low).total_seconds() / 60) if low else None}

    def _target(self, t: str, entry: float | None = None) -> float | None:
        v = self.run[t].vwap()
        if v is None:
            return None
        tg = px(v - self.p.exit_vwap_cents / 100)
        return max(tg, px(entry + 0.05)) if entry is not None else tg

    def _rr_ok(self, o: dict, target: float | None) -> bool:
        return target is not None and target - o['buy'] >= self.p.min_rr * (o['buy'] - o['stop'])

    def _shares(self, price: float) -> int:
        return int(self.p.size_usd // price) if price > 0 else 0

    def _close(self, t: str, pos: dict, at: datetime.datetime, price: float, why: str, out: list) -> None:
        price = px(price)
        pnl = round(pos['shares'] * (price - pos['fill']), 2)
        rec = {'stage': 'exit', 'ticker': t, 'key': pos['key'], 'types': pos['types'], 'level': pos['level'],
               'fill': pos['fill'], 'fill_at': pos['at'].isoformat(), 'exit': price, 'why': why,
               'at': at.isoformat(), 'shares': pos['shares'], 'pnl': pnl,
               'pct': round((price / pos['fill'] - 1) * 100, 2), 'hold_min': round((at - pos['at']).total_seconds() / 60),
               'mae': px(pos['fill'] - pos['low']), 'regime_at_fill': pos['regime'], **self._ctx(at)}
        out.append((EVENT, rec))
        self.trades.append(rec)
        del self.pos[t]
        if why == 'stop':
            self.watch.append({'ticker': t, 'rec': rec, 'target': self._target(t)})

    # ------------------------------------------------------------ the minute
    def feed_minute(self, t0: datetime.datetime, rows: dict) -> list:
        """t0 = the bar's start (naive Eastern); rows = {ticker: row} of that minute."""
        out = []
        tm = t0.time()
        if tm < live.OPEN:
            for t, r in rows.items():
                if t in self.tk:
                    h = self.pm.setdefault(t, [r['h'], r['l']])
                    h[0], h[1] = max(h[0], r['h']), min(h[1], r['l'])
            return out
        if tm >= live.CLOSE:
            return out
        end = t0 + datetime.timedelta(minutes=1)
        first_rest, last_fill, flatten = _hhmm(self.p.first_rest), _hhmm(self.p.last_fill), _hhmm(self.p.flatten)
        for t, r in rows.items():
            if t not in self.tk:
                continue
            if t not in self.levels:
                self.levels[t] = self._build_levels(t)
            # the open position (bars after the fill bar)
            pos = self.pos.get(t)
            if pos is not None:
                pos['low'] = min(pos['low'], r['l'])
                tg = self._target(t, pos['fill'])
                if r['l'] <= pos['stop']:
                    self._close(t, pos, end, min(pos['stop'], r['o']), 'stop', out)
                elif tg is not None and r['h'] >= tg:
                    self._close(t, pos, end, max(tg, r['o']), 'vwap', out)
                elif end >= pos['at'] + datetime.timedelta(minutes=self.p.time_stop_min):
                    self._close(t, pos, end, r['c'], 'time', out)
                elif end.time() >= flatten:
                    self._close(t, pos, end, r['c'], 'flatten', out)
            # the stopped trades: trapped when the VWAP exit is reached later
            for w in list(self.watch):
                if w['ticker'] == t and w['target'] is not None and r['h'] >= w['target'] and tm < flatten:
                    out.append((EVENT, {'stage': 'trapped', 'ticker': t, 'key': w['rec']['key'],
                                        'types': w['rec']['types'], 'level': w['rec']['level'],
                                        'stop_at': w['rec']['at'], 'stop_exit': w['rec']['exit'],
                                        'target': w['target'], 'at': end.isoformat(), **self._ctx(end)}))
                    self.watch.remove(w)
            # the resting orders
            for k in [k for k in self.orders if k[0] == t]:
                o = self.orders[k]
                tg = self._target(t)
                if tm >= last_fill:
                    out.append((EVENT, {'stage': 'cancel', 'ticker': t, 'key': o['key'], 'why': 'time',
                                        'at': end.isoformat()}))
                    del self.orders[k]
                elif not self._rr_ok(o, tg):
                    out.append((EVENT, {'stage': 'cancel', 'ticker': t, 'key': o['key'], 'why': 'vwap',
                                        'target': tg, 'at': end.isoformat()}))
                    del self.orders[k]
                elif t not in self.pos and r['l'] <= o['buy'] - 0.01:
                    fill = px(min(o['buy'], r['o']))
                    shares = self._shares(fill)
                    del self.orders[k]
                    self.done.add(k)
                    self.fills[t] = self.fills.get(t, 0) + 1
                    pos = {'key': o['key'], 'types': o['types'], 'level': o['level'], 'fill': fill,
                           'stop': o['stop'], 'shares': shares, 'at': t0, 'low': r['l'],
                           'regime': self.reg.get('regime')}
                    self.pos[t] = pos
                    out.append((EVENT, {'stage': 'fill', 'ticker': t, 'key': o['key'], 'types': o['types'],
                                        'level': o['level'], 'buy': o['buy'], 'fill': fill, 'stop': o['stop'],
                                        'target': self._target(t, fill), 'shares': shares, 'at': t0.isoformat(),
                                        'rest_at': o['at'], **self._ctx(end)}))
                    if r['l'] <= o['stop']:
                        self._close(t, pos, end, min(o['stop'], r['o']), 'stop', out)
            self.run[t].feed(r)
        if self.spy in rows:
            self.spy_run.feed(rows[self.spy])
        # the group: sync + regime at the bar's end
        self.reg = live.regime(self.spy_run, self.run, self.inverse)
        for s in live.group_sync(self.run, self.inverse, end, self.p.sync_min_names, self.p.sync_window_min,
                                 self.p.sync_skip_open_min):
            last = self.last_sync.get(s['side'])
            if last is None or (end - last).total_seconds() > 300:
                out.append((SYNC_EVENT, {**s, 'at': end.isoformat(), 'clock': live.clock(end),
                                         'regime': dict(self.reg)}))
            self.last_sync[s['side']] = end
        # arm new rests at the bar's close
        if first_rest <= end.time() < last_fill:
            for t, r in rows.items():
                if t not in self.tk or t in self.pos or self.fills.get(t, 0) >= self.p.max_fills_per_ticker:
                    continue
                a5 = self.tk[t].get('atr5') or 0.0
                last = self.run[t].last
                tg = self._target(t)
                for lv in self.levels.get(t, []):
                    k = (t, lv['key'])
                    if k in self.orders or k in self.done or self.rests.get(k, 0) >= self.p.max_rests_per_level:
                        continue
                    if last < lv['level'] + self.p.min_gap_atr5 * a5 or last - lv['buy'] > self.p.reach_atr5 * a5:
                        continue
                    o = dict(lv, at=end.isoformat())
                    if not self._rr_ok(o, tg):
                        continue
                    self.orders[k] = o
                    self.rests[k] = self.rests.get(k, 0) + 1
                    out.append((EVENT, {'stage': 'rest', 'ticker': t, **{x: lv[x] for x in (
                        'key', 'types', 'level', 'buy', 'stop', 'overshoot', 'sweep_p75')}, 'target': tg,
                        'last': last, 'shares': self._shares(lv['buy']), 'atr5': a5, 'at': end.isoformat(),
                        **self._ctx(end)}))
        return out


def minutes(per_ticker: dict, start: datetime.datetime | None = None, end: datetime.datetime | None = None):
    """Yields (minute start, {ticker: row}) in time order over per_ticker = {ticker: [rows]} (naive Eastern),
    start <= minute < end."""
    grid = {}
    for t, rows in per_ticker.items():
        for r in rows:
            if (start is None or r['ts'] >= start) and (end is None or r['ts'] < end):
                grid.setdefault(r['ts'], {})[t] = r
    for ts in sorted(grid):
        yield ts, grid[ts]


def summarize(trades: list) -> dict:
    """{'n', 'wins', 'win_pct', 'pnl', 'avg', 'worst', 'best'} of closed trades."""
    if not trades:
        return {'n': 0, 'wins': 0, 'win_pct': None, 'pnl': 0.0, 'avg': None, 'worst': None, 'best': None}
    p = [x['pnl'] for x in trades]
    w = sum(1 for x in p if x > 0)
    return {'n': len(p), 'wins': w, 'win_pct': round(100 * w / len(p), 1), 'pnl': round(sum(p), 2),
            'avg': round(sum(p) / len(p), 2), 'worst': round(min(p), 2), 'best': round(max(p), 2)}


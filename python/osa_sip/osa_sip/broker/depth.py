# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Webull order book (get_quotes, depth N) and tape reads, NON-DISPLAY only: Webull's Level 2 terms allow no
redistribution, display or storage of the data. Everything read from Webull (book levels, the top of book, get_tick
prints) lives in this process's memory only: no file is written, no ledger / journal / scorecard / log line carries a
price, size, level, count, spread or imbalance number from it. What leaves the process:
  - the tape shadow fields (TAPE_KEYS) on the entry line, from Alpaca SIP trades only (tape_shadow: our own data);
  - book_narrative (the TradeSettings key book_narrative, default off; narrative()): categorical buckets only, on
    the entry line and on each exit fill line. No prices, sizes, levels, per-level counts or timestamps; the bucket
    thresholds are the constants below, never in the narrative.

Depth: asks for `levels` (the Webull API setting depth_levels, default 20). Without Level 2 Webull answers HTTP 417
ILLEGAL_PARAMETER "depth not more than 1": the collector then asks for that cap and remembers it CAP_MEMORY_MIN (30)
minutes IN MEMORY (MEMORY: per process, shared by the collectors of the process, lost on a restart), then asks for
`levels` again: once the account has TotalView the deeper book appears by itself, with no code or settings change.

Rate: every read goes through WebullBroker._try_call: the endpoint's own window ('depth', 'ticks') and the account
budget above its reserve, taken only when there is room NOW (no wait, no 429 retry; skipped otherwise). Book reads
happen only with book_narrative on: at an entry decision, at an exit fill, and for held names at most once a minute
(HELD_SAMPLE_SEC, HELD_PER_PASS names a pass) to feed the in-memory wall tracker and the spread trend.

LIMITATION: we see SNAPSHOTS (at best every 1-2 s, usually 30-60 s), not every book message. A wall added and pulled
between two snapshots is never seen, a flicker faster than the snapshot rate looks like a steady wall. Every wall /
spoof bucket is an ESTIMATE from sampled snapshots.

The in-memory fields (sample(); never persisted): L1 spread_pct, spread_trend, top_of_book_imbalance and flags; tape
(TAPE_KEYS); book (BOOK_KEYS: ask wall, bid stack, liquidity under the stop); spoof (SPOOF_KEYS). The wall tracker: a
large order is a level >= WALL_MEDIAN_X x the side's MEDIAN level size within NEAR_PCT of the inside, followed
snapshot to snapshot and labelled when it goes: real (partly or fully filled by prints), spoof (gone with no prints
while the market was within APPROACH_TICKS ticks, or after walking / flickering), unknown (cancelled far away, stale).

`watch` (python3 -m osa_sip.broker.depth watch ...) polls a handful of names and prints only the narrative buckets.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import re
import statistics
import sys
import time
from pathlib import Path

log = logging.getLogger('osa_sip.broker')

CAP_MEMORY_MIN = 30             # a "depth not more than N" refusal is remembered this long
TICKS_OFF_MIN = 30              # a refused get_tick: Alpaca trades this long
HELD_SAMPLE_SEC = 60            # a held name at most once a minute
HELD_PER_PASS = 4               # held names sampled in one pass (the stalest first)
TICKS_COUNT = 200
TICKS_EVERY_SEC = 5             # watch: ticks at most this often a name
TAPE_WINDOW_SEC = 300
ODD_LOT = 100
SPREAD_N = 5
SPREAD_KEEP_SEC = 1800
SPREAD_WIDE_PCT = 1.0
TOB_HEAVY = 2.0
WALL_PCT = 0.02                 # walls / stack / stop liquidity: within 2 % of the price (of the stop)
WALL_X = 3.0                    # ask_wall: >= 3x the average level size
WALL_MEDIAN_X = 3.0             # a tracked large order: >= 3x the median level size ...
NEAR_PCT = 0.02                 # ... within 2 % of the inside
KEEP = 0.5                      # still there while >= half its last size
APPROACH_TICKS = 2              # the market within 2 ticks of a wall that then goes without prints: pulled
FLICKER_SEC = 120               # a far wall that went: back at the same price within 2 min = a flicker
STALE_SEC = 600                 # a wall not seen for 10 min (no snapshots): 'stale', not judged
RECENT_SEC = 600                # wall_absorbed / wall_pulled / pulled_walls_10m / wall_cancel_ratio window
RATIO_CAP = 99.0
# book_narrative buckets (the thresholds stay here, never in the narrative)
SPREAD_TIGHT_PCT = 0.2          # spread <= 0.2 % of the mid: tight; > SPREAD_WIDE_PCT (1 %): wide; else normal
IMBALANCE_STRONG = 2.0          # bid / ask shares near the inside >= 2: strong_bid; <= 1/2: strong_ask
DEPTH_PCT = 0.02                # depth vs our size: the opposite side's shares within 2 % of the price ...
DEPTH_DEEP_X = 5.0              # ... < our shares: thin, >= 5x: deep, else ok
LARGE_10X, LARGE_50X = 10.0, 50.0   # a large order's size vs our order: gt50x / gt10x / le10x
NEAR_1_PCT, NEAR_3_PCT = 0.01, 0.03     # a large order's distance: at_touch / within_1pct / within_3pct / beyond
SPOOF_LT, SPOOF_MID = 5.0, 30.0     # a spoof's lifetime: lt5s / 5to30s / gt30s
NARRATIVE_LIST_CAP = 5

L1_KEYS = ('spread_pct', 'spread_trend', 'top_of_book_imbalance', 'spread_wide', 'spread_widening', 'tob_ask_heavy')
TAPE_KEYS = ('tape_avg_size', 'tape_odd_lot_share', 'tape_prints_per_min', 'tape_burst', 'tape_odd_lot_heavy',
             'tape_source')
BOOK_KEYS = ('depth_levels', 'ask_wall', 'ask_wall_price', 'ask_wall_x', 'bid_stack_depth', 'depth_liquidity_shares',
             'thin_stop_liquidity', 'wall_absorbed', 'wall_pulled')
SPOOF_KEYS = ('spoof_suspect_ask', 'spoof_suspect_bid', 'pulled_walls_10m', 'wall_cancel_ratio', 'book_reliability',
              'book_unreliable')
DEPTH_KEYS = L1_KEYS + TAPE_KEYS + BOOK_KEYS + SPOOF_KEYS
# what the journal scores (True = flagged): (field, label). Only the tape fields from Alpaca SIP trades: the Webull
# book / quote derived fields are non-display (never persisted or scored)
SCORED = (('tape_burst', 'Tape burst (Alpaca SIP trades, shadow)'),
          ('tape_odd_lot_heavy', 'Odd lots >= 50 % of prints (Alpaca SIP trades, shadow)'))

_CAP_RE = re.compile(r'depth not more than (\d+)', re.I)


# ---- parsing ----

def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def parse_book(body) -> tuple[list, list]:
    """(bids high -> low, asks low -> high) as [(price, size)] from a get_quotes body (one dict, or a list / 'data')."""
    item = body
    if isinstance(item, dict) and isinstance(item.get('data'), (list, dict)):
        item = item['data']
    if isinstance(item, list):
        item = item[0] if item else {}
    if not isinstance(item, dict):
        return [], []

    def side(key):
        out = []
        for lv in item.get(key) or []:
            if isinstance(lv, dict):
                p, s = _num(lv.get('price')), _num(lv.get('size'))
                if p and p > 0 and s is not None and s >= 0:
                    out.append((p, s))
        return out
    return sorted(side('bids'), reverse=True), sorted(side('asks'))


def parse_ticks(body) -> list:
    """[(epoch s, price, size)] oldest first from a get_tick body ({'result': [{time ms, price, volume}]})."""
    rows = body.get('result') if isinstance(body, dict) else body
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        t, p, v = _num(r.get('time')), _num(r.get('price')), _num(r.get('volume'))
        if t and p and v is not None:
            out.append((t / 1000.0 if t > 1e11 else t, p, v))
    return sorted(out)


def alpaca_trades(symbol: str, start: float, end: float, timeout: float = 3.0) -> list:
    """[(epoch s, price, size)] of Alpaca SIP trades in [start, end] (one request, at most 1000; [] on any failure or
    while osa_news has Alpaca paused). The tape when Webull refuses get_tick."""
    try:
        here = Path(__file__).resolve().parents[3] / 'osa_news'
        if str(here) not in sys.path:
            sys.path.insert(0, str(here))
        from osa_news import bars
        if bars.alpaca_paused():
            return []
        iso = lambda e: datetime.datetime.fromtimestamp(e, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')  # noqa
        import urllib.request
        data = bars._get(f"https://data.alpaca.markets/v2/stocks/{symbol}/trades",
                         {'start': iso(start), 'end': iso(end), 'limit': 1000, 'feed': 'sip'},
                         bars._keys(None), timeout, urllib.request.urlopen)
        out = []
        for r in data.get('trades') or []:
            out.append((_rfc3339(r['t']), float(r['p']), float(r['s'])))
        return sorted(out)
    except Exception as error:          # noqa: BLE001 - shadow only
        log.debug("alpaca trades %s: %s", symbol, error)
        return []


def _rfc3339(text) -> float:
    """Epoch seconds of an Alpaca time ('2026-11-02T14:30:00.123456789Z': nanoseconds cut to microseconds)."""
    t = str(text).rstrip('Z')
    if '.' in t:
        head, frac = t.split('.', 1)
        t = f"{head}.{frac[:6]}"
    return datetime.datetime.fromisoformat(t).replace(tzinfo=datetime.timezone.utc).timestamp()


def tick_size(price) -> float:
    return 0.01 if (price or 0) >= 1 else 0.0001


# ---- the fields ----

def l1_fields(bids: list, asks: list, history: list) -> dict:
    """Spread, its trend vs the earlier samples ([spread_pct, ...] oldest first) and the top of book imbalance."""
    out = dict.fromkeys(L1_KEYS)
    if not bids or not asks:
        return out
    (bp, bs), (ap, as_) = bids[0], asks[0]
    mid = (bp + ap) / 2
    if mid <= 0 or ap < bp:
        return out
    sp = round(100 * (ap - bp) / mid, 4)
    out.update(spread_pct=sp, spread_wide=sp > SPREAD_WIDE_PCT)
    prev = [h for h in history[-SPREAD_N:] if h is not None]
    if len(prev) >= 2:
        base = sum(prev) / len(prev)
        trend = ('steady' if base <= 0 and sp <= 0 else 'widening' if sp > base * 1.25 + 1e-9
                 else 'narrowing' if sp < base * 0.8 - 1e-9 else 'steady')
        out.update(spread_trend=trend, spread_widening=trend == 'widening')
    if bs > 0:
        out['top_of_book_imbalance'] = round(as_ / bs, 3)
        out['tob_ask_heavy'] = as_ / bs >= TOB_HEAVY
    return out


def tape_fields(prints: list, now: float, source: str, capped: bool = False) -> dict:
    """The last TAPE_WINDOW_SEC of prints [(t, price, size)]: average size, odd-lot share, prints a minute and a burst
    flag (the last minute >= 3x the minutes before it and >= 20 prints). `capped`: the source returned its maximum,
    so the window starts at the oldest print."""
    out = dict.fromkeys(TAPE_KEYS)
    if prints is None:
        return out
    out['tape_source'] = source
    win = [p for p in prints if now - TAPE_WINDOW_SEC <= p[0] <= now + 1]
    start = now - TAPE_WINDOW_SEC
    if capped and win and win[0][0] > start:
        start = win[0][0]
    minutes = max((now - start) / 60.0, 1 / 60.0)
    out['tape_prints_per_min'] = round(len(win) / minutes, 2)
    if not win:
        out.update(tape_burst=False)
        return out
    sizes = [p[2] for p in win]
    odd = sum(1 for s in sizes if s < ODD_LOT) / len(sizes)
    out.update(tape_avg_size=round(sum(sizes) / len(sizes), 1), tape_odd_lot_share=round(odd, 3),
               tape_odd_lot_heavy=odd >= 0.5)
    last = sum(1 for p in win if p[0] > now - 60)
    before_min = (now - 60 - start) / 60.0
    base = (len(win) - last) / before_min if before_min >= 1 else None
    out['tape_burst'] = bool(base is not None and last >= 20 and last >= 3 * max(base, 1.0))
    return out


def book_fields(bids: list, asks: list, price, stop=None, shares=None) -> dict:
    """The deeper book (more than one level a side): the ask wall, the bid stack and the bids under the stop."""
    out = dict.fromkeys(BOOK_KEYS)
    n = max(len(bids), len(asks))
    out['depth_levels'] = n
    if n <= 1:
        return out
    ref = _num(price) or ((bids[0][0] + asks[0][0]) / 2 if bids and asks else None)
    if not ref:
        return out
    if asks:
        avg = sum(s for _p, s in asks) / len(asks)
        near = [(p, s) for p, s in asks if ref <= p <= ref * (1 + WALL_PCT)] or \
               [(p, s) for p, s in asks if p <= asks[0][0] * (1 + WALL_PCT)]
        if near and avg > 0:
            p, s = max(near, key=lambda x: x[1])
            x = s / avg
            out.update(ask_wall=x >= WALL_X, ask_wall_price=p, ask_wall_x=round(x, 2))
    if bids:
        out['bid_stack_depth'] = sum(s for p, s in bids if p >= ref * (1 - WALL_PCT))
    stop = _num(stop)
    if stop and bids and bids[-1][0] <= stop:           # the book reaches the stop: else unknown
        liq = sum(s for p, s in bids if stop * (1 - WALL_PCT) <= p <= stop + 1e-9)
        out['depth_liquidity_shares'] = liq
        if shares:
            out['thin_stop_liquidity'] = liq < float(shares)
    return out


# ---- the wall / spoof tracker ----

def _at(levels: list, price: float, tick: float) -> float:
    return sum(s for p, s in levels if abs(p - price) <= tick / 2)


def _traded(prints: list, side: str, price: float, tick: float) -> float:
    """Shares printed at or through the wall's price (an ask fills at or over it, a bid at or under)."""
    if side == 'ask':
        return sum(s for _t, p, s in prints if p >= price - tick / 2)
    return sum(s for _t, p, s in prints if p <= price + tick / 2)


def large_levels(levels: list, inside: float) -> list:
    """The side's large orders: >= WALL_MEDIAN_X x the median level size, within NEAR_PCT of the inside (3+ levels)."""
    if len(levels) < 3:
        return []
    med = statistics.median(s for _p, s in levels)
    if med <= 0:
        return []
    return [(p, s) for p, s in levels if s >= WALL_MEDIAN_X * med and abs(p - inside) <= inside * NEAR_PCT]


def _finish(w: dict, now: float, gone: str, label: str, ref) -> dict:
    return {'side': w['side'], 'label': label, 'gone': gone, 'price': w['price'], 'origin': w['origin'],
            'size': w['size0'], 'max': w['max'], 'filled': round(w['filled'], 1), 'partial': w['filled'] > 0,
            'lifetime_s': round(w['last'] - w['first'], 1), 'flicker': w['flicker'], 'walked': w['walked'],
            'closest_ticks': None if w['closest'] is None else round(w['closest'], 1), 'first': round(w['first'], 1),
            'end': round(now, 1), 'ref': ref}


def track_walls(sym: dict, bids: list, asks: list, prints: list | None, price, now: float) -> list:
    """Follows the large orders of one symbol from its last snapshot (sym['walls'], updated in place) to this one and
    returns the walls that went away, labelled (appended to sym['done'] too). `prints`: the tape since the last
    snapshot (None: unknown, then a gone wall is 'unknown' unless it walked). An estimate from snapshots."""
    done = []
    ref = _num(price) or ((bids[0][0] + asks[0][0]) / 2 if bids and asks else None)
    if not ref:
        return done
    tick = tick_size(ref)
    walls = sym.setdefault('walls', [])
    for w in [w for w in walls if now - w['last'] > STALE_SEC]:     # no snapshots for a while: not judged
        walls.remove(w)
        done.append(_finish(w, now, 'stale', 'unknown', ref))
    for side, levels in (('ask', asks), ('bid', bids)):
        if not levels:
            continue
        large = large_levels(levels, levels[0][0])
        used = set()
        for w in [w for w in walls if w['side'] == side]:
            since = [p for p in (prints or []) if p[0] > w['seen']]
            # how close the market came (the price now and the prints since): ticks from the wall
            reach = [ref] + [p for _t, p, _s in since]
            dist = round(((w['price'] - max(reach)) if side == 'ask' else (min(reach) - w['price'])) / tick, 3)
            w['closest'] = dist if w['closest'] is None else min(w['closest'], dist)
            traded = _traded(since, side, w['price'], tick) if prints is not None else 0.0
            w['filled'] += traded
            cur = _at(levels, w['price'], tick)
            if w.get('absent'):
                if cur >= KEEP * w['size']:                         # back at the same price: a flicker
                    w.update(absent=None, size=cur, max=max(w['max'], cur), last=now, seen=now)
                    w['flicker'] += 1
                    used.add(round(w['price'], 6))
                elif now - w['absent'] > FLICKER_SEC or traded > 0:
                    walls.remove(w)
                    label = 'real' if w['filled'] > 0 else ('spoof' if w['walked'] or w['flicker'] >= 2 else 'unknown')
                    done.append(_finish(w, now, 'filled' if traded > 0 else 'cancelled', label, ref))
                continue
            if cur >= KEEP * w['size']:                             # still there (maybe partly filled)
                w.update(size=cur, max=max(w['max'], cur), last=now, seen=now, ref=ref)
                used.add(round(w['price'], 6))
                continue
            drop = w['size'] - cur
            if prints is not None and (traded >= 0.5 * drop or w['filled'] >= 0.5 * w['max']):
                walls.remove(w)
                done.append(_finish(w, now, 'filled', 'real', ref))
                continue
            toward = (ref > w['ref']) if side == 'ask' else (ref < w['ref'])
            farther = [(p, s) for p, s in large if round(p, 6) not in used and
                       (p > w['price'] if side == 'ask' else p < w['price']) and 0.5 * w['size'] <= s <= 2 * w['size']
                       and not any(abs(o['price'] - p) <= tick / 2 for o in walls if o is not w and o['side'] == side)]
            if toward and farther:                                  # re-posted farther as the market came: walked
                p, s = min(farther, key=lambda x: abs(x[0] - w['price']))
                w.update(price=p, size=s, max=max(w['max'], s), last=now, seen=now, ref=ref, closest=None)
                w['walked'] += 1
                used.add(round(p, 6))
                continue
            if w['filled'] > 0:                                     # partly filled, then the rest went: real
                walls.remove(w)
                done.append(_finish(w, now, 'cancelled', 'real', ref))
            elif prints is not None and w['closest'] is not None and w['closest'] <= APPROACH_TICKS:
                walls.remove(w)                                     # the market came within 2 ticks, no prints
                done.append(_finish(w, now, 'cancelled', 'spoof', ref))
            elif w['walked'] or w['flicker'] >= 2:
                walls.remove(w)
                done.append(_finish(w, now, 'cancelled', 'spoof', ref))
            else:                                                   # went while the market was far: watch for a flicker
                w.update(absent=now, seen=now)
        for p, s in large:
            if round(p, 6) in used or any(w['side'] == side and abs(w['price'] - p) <= tick / 2 for w in walls):
                continue
            walls.append({'side': side, 'price': p, 'origin': p, 'size0': s, 'size': s, 'max': s, 'first': now,
                          'last': now, 'seen': now, 'ref': ref, 'filled': 0.0, 'flicker': 0, 'walked': 0,
                          'closest': None, 'absent': None})
    sym.setdefault('done', []).extend(done)
    return done


def spoof_fields(sym: dict, now: float) -> dict:
    """The tracker's summary for the symbol now (estimates from snapshots)."""
    out = dict.fromkeys(SPOOF_KEYS)
    done = [d for d in sym.get('done', []) if d['gone'] != 'stale']
    recent = [d for d in done if now - d['end'] <= RECENT_SEC]
    active = [w for w in sym.get('walls', []) if not w.get('absent')]
    for side in ('ask', 'bid'):
        out[f'spoof_suspect_{side}'] = (any(d['side'] == side and d['label'] == 'spoof' for d in recent) or
                                        any(w['side'] == side and (w['walked'] or w['flicker'] >= 2) for w in active))
    cancelled = [d for d in recent if d['gone'] == 'cancelled']
    out['pulled_walls_10m'] = len(cancelled)
    c_sh = sum(max(d['max'] - d['filled'], 0) for d in cancelled)
    f_sh = sum(d['filled'] for d in recent)
    if recent:
        out['wall_cancel_ratio'] = round(min(c_sh / f_sh, RATIO_CAP), 2) if f_sh > 0 else (RATIO_CAP if c_sh else 0.0)
    if done:
        rel = sum(1 for d in done if d['filled'] > 0) / len(done)
        out.update(book_reliability=round(rel, 3), book_unreliable=rel < 0.5)
    return out


def recent_ask_walls(sym: dict, now: float) -> tuple:
    """(wall_absorbed, wall_pulled): an ask wall seen earlier went in the last RECENT_SEC: filled vs cancelled."""
    recent = [d for d in sym.get('done', []) if d['side'] == 'ask' and d['gone'] != 'stale' and now - d['end'] <= RECENT_SEC]
    return any(d['gone'] == 'filled' or d['label'] == 'real' for d in recent), \
        any(d['gone'] == 'cancelled' and d['label'] != 'real' for d in recent)


# ---- book_narrative: categorical buckets only (no prices, sizes, levels, counts or timestamps) ----

UNKNOWN = 'unknown'
NARRATIVE_ENUMS = {
    'kind': ('entry', 'exit'),
    'book': ('level2', 'level1', 'none', 'off'),        # level1: top of book only; none: no read (skipped / refused)
    'spread': ('tight', 'normal', 'wide', UNKNOWN),
    'spread_trend': ('narrowing', 'steady', 'widening', UNKNOWN),
    'imbalance': ('strong_bid', 'balanced', 'strong_ask', UNKNOWN),
    'depth_vs_size': ('thin', 'ok', 'deep', UNKNOWN),
    'wall_above_within_pct': ('yes', 'no', UNKNOWN),
    'wall_below_within_pct': ('yes', 'no', UNKNOWN),
    'spoof_seen': ('yes', 'no', UNKNOWN),
    'spoof_count_bucket': ('0', '1', '2-3', '4+', UNKNOWN),
    'gate': ('none', 'pass', 'skip'),                   # none: no rule used the book
}
NARRATIVE_LISTS = {                                     # list key: {item key: enum}, at most NARRATIVE_LIST_CAP items
    'large_orders': {'side': ('bid', 'ask'), 'distance': ('at_touch', 'within_1pct', 'within_3pct', 'beyond'),
                     'size': ('gt50x', 'gt10x', 'le10x', UNKNOWN), 'behavior': ('held', 'added', 'pulled', 'filled')},
    'spoofs': {'side': ('bid', 'ask'), 'lifetime': ('lt5s', '5to30s', 'gt30s')},
}
NARRATIVE_REASONS = 'reasons'                           # the only free text: the reason of a rule that used the book


def unknown_narrative(kind: str = 'entry', book: str = 'none', gate: str = 'none', reasons=()) -> dict:
    """Every bucket unknown (no Level 2 read: skipped, refused, or depth_shadow off: book 'off')."""
    out = {k: UNKNOWN for k in NARRATIVE_ENUMS}
    out.update(kind=kind if kind in NARRATIVE_ENUMS['kind'] else 'entry', book=book, gate=gate)
    out.update(large_orders=[], spoofs=[], reasons=[str(r) for r in reasons][:NARRATIVE_LIST_CAP])
    return out


def _yn(v) -> str:
    return UNKNOWN if v is None else ('yes' if v else 'no')


def _side_shares(levels: list, lo: float, hi: float) -> float:
    return sum(s for p, s in levels if lo - 1e-9 <= p <= hi + 1e-9)


def _wall_near(levels: list, lo: float, hi: float):
    """True when the biggest level within [lo, hi] is >= WALL_X x the side's average level (None: no levels)."""
    if not levels:
        return None
    avg = sum(s for _p, s in levels) / len(levels)
    near = [s for p, s in levels if lo - 1e-9 <= p <= hi + 1e-9]
    return bool(near and avg > 0 and max(near) >= WALL_X * avg)


def _size_bucket(size, shares) -> str:
    sh = _num(shares)
    if not sh or sh <= 0:
        return UNKNOWN
    x = size / sh
    return 'gt50x' if x > LARGE_50X else 'gt10x' if x > LARGE_10X else 'le10x'


def _distance_bucket(price: float, ref: float, inside, tick: float) -> str:
    if inside is not None and abs(price - inside) <= tick / 2:
        return 'at_touch'
    d = abs(price - ref) / ref
    return 'within_1pct' if d <= NEAR_1_PCT else 'within_3pct' if d <= NEAR_3_PCT else 'beyond'


def _lifetime_bucket(sec) -> str:
    sec = _num(sec) or 0.0
    return 'lt5s' if sec < SPOOF_LT else '5to30s' if sec <= SPOOF_MID else 'gt30s'


def _count_bucket(n: int) -> str:
    return '0' if n <= 0 else '1' if n == 1 else '2-3' if n <= 3 else '4+'


def narrative(bids: list, asks: list, price, shares, side: str, sym: dict | None, done: list, now: float,
              kind: str = 'entry', spread_trend=None, gate: str = 'none', reasons=()) -> dict:
    """The book narrative of one decision, from the book in memory: buckets only (NARRATIVE_ENUMS / NARRATIVE_LISTS).
    side: our order's side (BUY: the asks are the depth we take, SELL: the bids). sym: the symbol's wall tracker
    after this snapshot (None: not tracked), done: the walls that went at this snapshot."""
    out = unknown_narrative(kind, 'none', gate, reasons)
    if not bids and not asks:
        return out
    deep = max(len(bids), len(asks)) > 1
    out['book'] = 'level2' if deep else 'level1'
    ref = _num(price) or ((bids[0][0] + asks[0][0]) / 2 if bids and asks else None)
    if bids and asks and asks[0][0] >= bids[0][0]:
        mid = (bids[0][0] + asks[0][0]) / 2
        sp = 100 * (asks[0][0] - bids[0][0]) / mid if mid > 0 else None
        if sp is not None:
            out['spread'] = 'tight' if sp <= SPREAD_TIGHT_PCT else 'wide' if sp > SPREAD_WIDE_PCT else 'normal'
        if spread_trend in NARRATIVE_ENUMS['spread_trend']:
            out['spread_trend'] = spread_trend
        b = _side_shares(bids, bids[0][0] * (1 - NEAR_PCT), bids[0][0])
        a = _side_shares(asks, asks[0][0], asks[0][0] * (1 + NEAR_PCT))
        if a > 0 or b > 0:
            r = b / a if a > 0 else float('inf')
            out['imbalance'] = ('strong_bid' if r >= IMBALANCE_STRONG else 'strong_ask' if r <= 1 / IMBALANCE_STRONG
                                else 'balanced')
    if not ref:
        return out
    sh = _num(shares)
    if sh and sh > 0:
        if str(side).upper() == 'SELL':
            avail = _side_shares(bids, ref * (1 - DEPTH_PCT), float('inf')) if bids else None
        else:
            avail = _side_shares(asks, 0.0, ref * (1 + DEPTH_PCT)) if asks else None
        if avail is not None:
            out['depth_vs_size'] = 'thin' if avail < sh else 'deep' if avail >= DEPTH_DEEP_X * sh else 'ok'
    if not deep:
        return out
    out['wall_above_within_pct'] = _yn(_wall_near(asks, ref, ref * (1 + WALL_PCT)))
    out['wall_below_within_pct'] = _yn(_wall_near(bids, ref * (1 - WALL_PCT), ref))
    if sym is None:
        return out
    tick = tick_size(ref)
    recent = [d for d in sym.get('done', []) if d['gone'] != 'stale' and now - d['end'] <= RECENT_SEC]
    spoofs = sorted((d for d in recent if d['label'] == 'spoof'), key=lambda d: -d['end'])
    active = [w for w in sym.get('walls', []) if not w.get('absent')]
    suspect = any(w['walked'] or w['flicker'] >= 2 for w in active)
    out['spoof_seen'] = _yn(bool(spoofs) or suspect)
    out['spoof_count_bucket'] = _count_bucket(len(spoofs))
    out['spoofs'] = [{'side': d['side'], 'lifetime': _lifetime_bucket(d['end'] - d['first'])}   # first seen .. gone
                     for d in spoofs[:NARRATIVE_LIST_CAP]]
    inside = {'bid': bids[0][0] if bids else None, 'ask': asks[0][0] if asks else None}
    items = []
    for w in active:
        items.append((abs(w['price'] - ref), {'side': w['side'],
                                               'distance': _distance_bucket(w['price'], ref, inside[w['side']], tick),
                                               'size': _size_bucket(w['size'], shares),
                                               'behavior': 'added' if w['first'] >= now else 'held'}))
    for d in done:
        if d['gone'] == 'stale':
            continue
        items.append((abs(d['price'] - ref), {'side': d['side'],
                                               'distance': _distance_bucket(d['price'], ref, inside[d['side']], tick),
                                               'size': _size_bucket(d['max'], shares),
                                               'behavior': 'filled' if d['gone'] == 'filled' else 'pulled'}))
    out['large_orders'] = [it for _d, it in sorted(items, key=lambda x: x[0])[:NARRATIVE_LIST_CAP]]
    return out


# ---- persisted shapes: what a ledger line may carry ----

PERSIST_TAPE_SOURCE = 'alpaca'          # tape fields from Alpaca SIP trades only (Webull ticks: never persisted)
NON_DISPLAY_KEYS = L1_KEYS + BOOK_KEYS + SPOOF_KEYS     # Webull book / quote derived: never persisted or shown
NON_DISPLAY_EVENTS = ('depth_sample', 'depth_wall')     # old ledger lines (before 11/04): never read or shown


def scrub_shadow(shadow):
    """A 'shadow' dict without the Webull book / quote fields, and without the tape fields unless they came from
    Alpaca SIP trades. For readers of old ledgers (11/03 lines carry them): never displays or copies them."""
    if not isinstance(shadow, dict):
        return shadow
    out = {k: v for k, v in shadow.items() if k not in NON_DISPLAY_KEYS}
    if out.get('tape_source') != PERSIST_TAPE_SOURCE:
        for k in TAPE_KEYS:
            out.pop(k, None)
    return out


def scrub_record(rec: dict):
    """A ledger record as a reader may show or copy it: None for the old depth lines, the shadow scrubbed."""
    if not isinstance(rec, dict) or rec.get('event') in NON_DISPLAY_EVENTS:
        return None
    if isinstance(rec.get('shadow'), dict):
        rec = {**rec, 'shadow': scrub_shadow(rec['shadow'])}
    return rec


# ---- the collector (memory only) ----

MEMORY: dict = {}               # per process: the cap memory, the ticks refusal, the wall tracker, the spread history


def reset_memory() -> None:
    MEMORY.clear()


def depth_dir(root) -> Path:
    """$OSA_DATA/var/osa_sip/depth: where the collector USED to write (until 11/03). Nothing is written there now;
    old files are left as they are (osa_ctl no longer reads them)."""
    return Path(root) / 'var' / 'osa_sip' / 'depth'


def et_day(epoch: float) -> str:
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.fromtimestamp(epoch, ZoneInfo('America/New_York')).date().isoformat()
    except Exception:                   # noqa: BLE001
        return datetime.date.fromtimestamp(epoch).isoformat()


_DEFAULT = object()


class DepthCollector:
    """One per trader run; its state is the process's MEMORY (or `memory`). Writes no file. sample() never raises and
    never waits: a skipped or failed read leaves fields None."""

    def __init__(self, broker, levels: int = 20, cap_min: float = CAP_MEMORY_MIN, clock=time.time,
                 trades=_DEFAULT, memory: dict | None = None):
        self.broker = broker
        self.levels = max(1, min(50, int(levels or 1)))
        self.cap_sec = cap_min * 60
        self.clock, self._trades_fn = clock, trades
        self.mem = MEMORY if memory is None else memory
        self.calls = {'depth': 0, 'ticks': 0, 'trades': 0, 'skipped': 0}

    @property
    def trades(self):
        return alpaca_trades if self._trades_fn is _DEFAULT else self._trades_fn

    def _update(self, fn):
        return fn(self.mem)

    def state(self) -> dict:
        return self.mem

    def asked_levels(self, now: float | None = None) -> int:
        now = self.clock() if now is None else now
        cap = self.mem.get('cap') or {}
        return min(self.levels, int(cap['levels'])) if cap and now < cap.get('until', 0) else self.levels

    def _book(self, symbol: str, now: float):
        """(bids, asks, asked) or None (skipped / refused). The cap: remembered on the refusal, retried once."""
        from .base import BrokerError
        asked = self.asked_levels(now)
        for _attempt in range(2):
            try:
                body = self.broker.depth_quote(symbol, asked)
            except BrokerError as error:
                m = _CAP_RE.search(str(error))
                if not m or int(m.group(1)) >= asked:
                    log.info("depth %s: refused (%s)", symbol, getattr(error, 'code', '') or 'error')
                    return None
                cap = max(1, int(m.group(1)))
                self.mem['cap'] = {'levels': cap, 'until': now + self.cap_sec}
                log.info("depth %s: the API allows %d level(s): asking %d for %d min", symbol, cap, cap,
                         self.cap_sec // 60)
                asked = cap
                continue
            self.calls['depth'] += 1
            if body is None:
                self.calls['skipped'] += 1
                return None
            bids, asks = parse_book(body)
            if max(len(bids), len(asks)) > 1:                       # Level 2 is on: forget any cap
                self.mem.pop('cap', None)
                self.mem['l2_seen'] = now
            return bids, asks, asked
        return None

    def _tape(self, symbol: str, now: float, since: float):
        """(prints, source, capped) or (None, None, False). In memory only (the wall tracker)."""
        from .base import BrokerError
        off = (self.mem.get('ticks_off') or {}).get('until', 0)
        if now >= off and hasattr(self.broker, 'ticks'):
            try:
                body = self.broker.ticks(symbol, TICKS_COUNT)
                if body is None:
                    self.calls['skipped'] += 1
                    return None, None, False
                self.calls['ticks'] += 1
                prints = parse_ticks(body)
                return prints, 'webull', len(prints) >= TICKS_COUNT
            except BrokerError as error:
                if error.rate_limited:
                    return None, None, False
                log.info("ticks %s refused (%s): Alpaca trades for %d min", symbol,
                         getattr(error, 'code', '') or 'error', TICKS_OFF_MIN)
                self.mem['ticks_off'] = {'until': now + TICKS_OFF_MIN * 60}
        if self.trades is None:
            return None, None, False
        self.calls['trades'] += 1
        prints = self.trades(symbol, min(since, now - TAPE_WINDOW_SEC), now)
        return prints, 'alpaca', len(prints) >= 1000

    def tape_shadow(self, symbol: str, now: float | None = None) -> dict:
        """The TAPE_KEYS fields from Alpaca SIP trades only (our data: these may go on the entry line); None fields
        without trades. No Webull call. Never raises."""
        now = self.clock() if now is None else now
        try:
            if self.trades is None:
                return dict.fromkeys(TAPE_KEYS)
            self.calls['trades'] += 1
            prints = self.trades(str(symbol).upper(), now - TAPE_WINDOW_SEC, now)
            return tape_fields(prints, now, PERSIST_TAPE_SOURCE, len(prints) >= 1000)
        except Exception as error:      # noqa: BLE001 - shadow only
            log.warning("%s: tape shadow failed (%s)", symbol, type(error).__name__)
            return dict.fromkeys(TAPE_KEYS)

    def due_held(self, symbols, now: float | None = None) -> list:
        """The held names due a sample (none in the last HELD_SAMPLE_SEC), stalest first, at most HELD_PER_PASS."""
        now = self.clock() if now is None else now
        syms = (self.mem.get('symbols') or {})
        last = {s: (syms.get(s) or {}).get('last_held', 0) for s in symbols}
        return sorted((s for s in symbols if now - last[s] >= HELD_SAMPLE_SEC), key=lambda s: last[s])[:HELD_PER_PASS]

    def sample(self, symbol: str, price=None, stop=None, shares=None, kind: str = 'entry',
               now: float | None = None) -> tuple[dict, list]:
        """(the DEPTH_KEYS fields, the walls labelled since the symbol's last snapshot): IN MEMORY ONLY, never to be
        written or shown. Never raises."""
        fields, done, _n = self._safe(symbol, price, stop, shares, kind, now, None)
        return fields, done

    def book_narrative(self, symbol: str, price=None, shares=None, side: str = 'BUY', kind: str = 'entry',
                       stop=None, gate: str = 'none', reasons=(), now: float | None = None) -> dict:
        """One book read and its narrative (buckets only: narrative()). Never raises: unknown buckets on any
        failure or a skipped read."""
        _f, _d, narr = self._safe(symbol, price, stop, shares, kind, now, {'side': side, 'gate': gate,
                                                                         'reasons': tuple(reasons)})
        return narr or unknown_narrative(kind, 'none', gate, reasons)

    def _safe(self, symbol, price, stop, shares, kind, now, narr):
        try:
            return self._sample(str(symbol).upper(), price, stop, shares, kind, self.clock() if now is None else now,
                                dict.fromkeys(DEPTH_KEYS), narr)
        except Exception as error:      # noqa: BLE001 - shadow only: fail open
            log.warning("%s: depth shadow failed (%s)", symbol, type(error).__name__)
            return dict.fromkeys(DEPTH_KEYS), [], None

    def _sample(self, symbol, price, stop, shares, kind, now, fields, narr):
        syms = self.mem.setdefault('symbols', {})
        day = et_day(now)
        if self.mem.get('day') != day:                      # a new day: yesterday's walls and samples go
            self.mem['day'] = day
            syms.clear()
        sym = syms.setdefault(symbol, {})
        if kind == 'held':                                  # claimed first: a slow read is never asked twice
            sym['last_held'] = now
        got = self._book(symbol, now)
        if got is None:
            return fields, [], None
        bids, asks, _asked = got
        deep = max(len(bids), len(asks)) > 1
        prints, source, capped = self._tape(symbol, now, sym.get('last_book', now - TAPE_WINDOW_SEC))
        fields.update(l1_fields(bids, asks, [h[1] for h in sym.get('spreads', [])]))
        fields.update(tape_fields(prints, now, source, capped))
        fields['depth_levels'] = max(len(bids), len(asks))
        done = []
        if fields['spread_pct'] is not None:
            sym['spreads'] = [h for h in sym.get('spreads', []) if now - h[0] <= SPREAD_KEEP_SEC][-(SPREAD_N - 1):] \
                + [[now, fields['spread_pct']]]
        if deep:
            since = [p for p in (prints or []) if p[0] > sym.get('last_book', 0)] if prints is not None else None
            done.extend(track_walls(sym, bids, asks, since, price, now))
            sym['done'] = [d for d in sym.get('done', []) if et_day(d['end']) == day][-200:]
            fields.update(book_fields(bids, asks, price, stop, shares))
            fields['wall_absorbed'], fields['wall_pulled'] = recent_ask_walls(sym, now)
            fields.update(spoof_fields(sym, now))
        sym['last_book'] = now
        out = None
        if narr is not None:
            out = narrative(bids, asks, price, shares, narr['side'], sym if deep else None, done, now,
                            'exit' if kind == 'exit' else 'entry', fields.get('spread_trend'), narr['gate'],
                            narr['reasons'])
        return fields, [{'ticker': symbol, **d} for d in done if d['gone'] != 'stale'], out


# ---- watch: poll a handful of names by hand (paper; read-only; prints buckets only) ----

def watch(collector: DepthCollector, symbols: list, minutes: float, interval: float = 1.0, sleep=time.sleep,
          out=print) -> dict:
    """Polls the names in turn for `minutes`, as fast as the depth window allows (a skipped read just waits for the
    next turn). Prints each sample's narrative buckets only (non-display: no book numbers)."""
    end = collector.clock() + minutes * 60
    n, i = 0, 0
    while collector.clock() < end:
        sym = symbols[i % len(symbols)]
        i += 1
        narr = collector.book_narrative(sym, kind='entry')
        n += 1
        out(f"{sym} " + ' '.join(f"{k}={narr[k]}" for k in NARRATIVE_ENUMS if k not in ('kind', 'gate')) +
            f" spoofs={','.join(s['side'] + ':' + s['lifetime'] for s in narr['spoofs']) or '-'}")
        sleep(interval)
    return {'samples': n}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python3 -m osa_sip.broker.depth',
                                 description='Depth watch (paper Webull key, read-only): prints the narrative buckets '
                                             'only; writes nothing')
    sub = ap.add_subparsers(dest='cmd', required=True)
    w = sub.add_parser('watch')
    w.add_argument('--symbols', required=True)
    w.add_argument('--minutes', type=float, default=10)
    w.add_argument('--interval', type=float, default=1.0)
    w.add_argument('--levels', type=int, default=20)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    from .apis import webull
    from .settings import TradePaths
    paths = TradePaths(Path(os.environ.get('OSA_DATA', Path.home() / 'osa_data')))
    broker = webull.make_broker('paper', paths, read_only=True)       # paper only: never the live key
    broker.priority = 'fast'
    col = DepthCollector(broker, a.levels)
    res = watch(col, [s.strip().upper() for s in a.symbols.split(',') if s.strip()], a.minutes, a.interval)
    print(json.dumps(res))
    return 0


if __name__ == '__main__':
    sys.exit(main())

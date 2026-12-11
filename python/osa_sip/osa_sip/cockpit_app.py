# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA Cockpit (Tk): every account and trader of one model (core) in one window - where each account stands (P&L today,
this week and to date, wins and losses, the day target, the trader's pulse), the open positions with live P&L, the
working orders, what each trader is doing with each ticker right now, and the tabs: buys & sells, gainers now, hot
news, runners, round trips, entry types, models, model days, winners & losers, missed picks, the rule scorecard,
today's refusals, the event feed and the days. Read only: it never places, cancels or changes anything.

The Python (DEV, osa_public) port of osa_prod's C++ osa_cockpit (cpp/osa_cockpit/osa_cockpit.cpp with the osamon
trader_model / journal_model): the same sections, the same numbers and the same --dump text for the same data.

  automate/osa_cockpit_gui.sh [--core NAME] [--day YYYY-MM-DD] [--data DIR] [--var DIR] [--tab N] [--dump]
  (or python/osa_sip/osa_cockpit_app.py)

Sources: the trader ledgers (trading/<api>/<mode>/<day>.jsonl, the night ledger trading/webull/paper/night/<evening>
.jsonl, each dev core's cores/<name>/trading/...), the SIP quote file (screeners/sip/quotes/<day>.csv), the realtime
object database's runner / gainers / hot list snapshots ($OSAvar/osa_monitor/realtime/<day>, a closed day from
$OSA_DATA/db/realtime; osa_ingest; read here by a small reader of events.gxd + commit.bin), else news/hot/runners.json,
and the journal scorer's files ($OSA_DATA/db/journal, else $OSAvar/osa_monitor/journal; osa_sip/journal.py).

The data layer (everything up to the Tk part at the end) has no Tk, so the tests and --dump use it alone.
"""
from __future__ import annotations

import json
import math
import mmap
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import zlib
from functools import cmp_to_key

WM_CLASS = 'osa_cockpit_tk'      # matches osa_cockpit_tk.desktop, so GNOME shows the OSA icon
TITLE = 'OSA cockpit'
VERSION = '1.00'
DESCRIPTION = 'OSA cockpit: every account and trader in real time'
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

JOURNAL_FIRST_DAY = '2026-10-26'
DAY_START = 4 * 3600
DAY_END = 20 * 3600
FEED_LIMIT = 400

# ----------------------------------------------------------- #
# Formats (C printf semantics: Python's % operator rounds like C's printf)
# ----------------------------------------------------------- #


def is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def jdump(v) -> str:
    """nlohmann's compact dump(): sorted keys, no spaces, UTF-8 kept"""
    return json.dumps(v, separators=(',', ':'), ensure_ascii=False, sort_keys=True)


def jstr(j, key: str) -> str:
    """A string field ('' when missing or null; another value as compact JSON)"""
    if not isinstance(j, dict):
        return ''
    v = j.get(key)
    if v is None:
        return ''
    return v if isinstance(v, str) else jdump(v)


def jnum(j, key: str, dflt: float = 0.0) -> float:
    if not isinstance(j, dict):
        return dflt
    v = j.get(key)
    return float(v) if is_num(v) else dflt


def jbool(j, key: str, dflt: bool) -> bool:
    """nlohmann value(key, bool)"""
    if isinstance(j, dict) and isinstance(j.get(key), bool):
        return j[key]
    return dflt


def c_round(x: float) -> float:
    """C round(): half away from zero"""
    a = abs(x)
    r = math.floor(a)
    if a - r >= 0.5:
        r += 1
    return math.copysign(r, x)


def money(v: float, sign: bool = False) -> str:
    """$1,234.56, $1.23M; + when sign"""
    a = abs(v)
    if a >= 1000000:
        return '%s$%.2fM' % ('-' if v < 0 else ('+' if sign else ''), a / 1000000)
    d = '%.2f' % a
    whole, frac = d.split('.')
    grouped = ''
    for i, ch in enumerate(whole):
        grouped += ch
        left = len(whole) - i - 1
        if left > 0 and left % 3 == 0:
            grouped += ','
    return '%s$%s.%s' % ('-' if v < 0 else ('+' if sign and v > 0 else ''), grouped, frac)


def fmt2(v: float) -> str:
    return '$%.2f' % v


def pct(v: float) -> str:
    return '%+.2f%%' % (v * 100)


def pct_points(v) -> str:
    return '%+.1f%%' % v if is_num(v) else '-'


def price(v: float) -> str:
    return ('%.4f' % v if v < 1 else '%.2f' % v) if v > 0 else '-'


def age_text(secs: int) -> str:
    if secs < 0:
        return '-'
    if secs < 120:
        return f"{secs} s"
    if secs < 7200:
        return f"{secs // 60} min"
    return f"{secs // 3600} h"


def clock_text(secs: int, with_seconds: bool = True) -> str:
    if secs < 0:
        return '--:--'
    if with_seconds:
        return '%02d:%02d:%02d' % (secs // 3600, (secs // 60) % 60, secs % 60)
    return '%02d:%02d' % (secs // 3600, (secs // 60) % 60)


def clock(secs: int) -> str:
    """A clock time; the night ledger's times after midnight (24:00 on) as the clock"""
    return '-' if secs < 0 else clock_text(secs % 86400, False)


def held_for(frm: int, to: int) -> str:
    if frm < 0 or to < frm:
        return '-'
    m = (to - frm) // 60
    return f"{m // 60}h {m % 60}m" if m >= 60 else f"{m}m"


def clock_seconds(iso: str) -> int:
    """Seconds since midnight of an ISO stamp's clock time; -1 without one"""
    if len(iso) < 19 or iso[10] not in 'T ':
        return -1
    p = iso[11:19]
    if not all('0' <= p[i] <= '9' for i in (0, 1, 3, 4, 6, 7)) or p[2] != ':' or p[5] != ':':
        return -1
    return int(p[0:2]) * 3600 + int(p[3:5]) * 60 + int(p[6:8])


def session_name(secs: int) -> str:
    if 4 * 3600 <= secs < 9 * 3600 + 1800:
        return 'Pre-market'
    if 9 * 3600 + 1800 <= secs < 16 * 3600:
        return 'Day'
    if 16 * 3600 <= secs < 20 * 3600:
        return 'After hours'
    if secs >= 20 * 3600 or 0 <= secs < 4 * 3600:
        return 'Overnight'
    return ''


def today() -> str:
    return time.strftime('%Y-%m-%d', time.localtime())


def now_seconds() -> int:
    t = time.localtime()
    return t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec


def week_start(day: str) -> str:
    """The Monday of a YYYY-MM-DD day"""
    import datetime
    try:
        d = datetime.date.fromisoformat(day)
    except ValueError:
        return day
    return (d - datetime.timedelta(days=d.weekday())).isoformat()


def bsub(s: str, start: int, n: int | None = None) -> str:
    """std::string::substr on the UTF-8 bytes"""
    b = s.encode()
    return (b[start:] if n is None else b[start:start + n]).decode('utf-8', 'replace')


def _reject_constant(c):
    raise ValueError(c)


def parse_json(text):
    """nlohmann parse: NaN / Infinity refused; None on any error"""
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except (ValueError, TypeError, RecursionError):
        return None


def read_json(path: str):
    try:
        with open(path, 'rb') as f:
            raw = f.read()
    except OSError:
        return None
    try:
        return parse_json(raw.decode('utf-8'))
    except UnicodeDecodeError:
        return None


def file_time(path: str) -> int:
    try:
        return int(os.stat(path).st_mtime)
    except OSError:
        return 0


def file_age(path: str) -> int:
    try:
        return int(time.time() - int(os.stat(path).st_mtime))
    except OSError:
        return -1


def when_ago(t: int) -> str:
    """'09:44:58 (12s ago)'; '-' for 0"""
    if t <= 0:
        return '-'
    hms = time.strftime('%H:%M:%S', time.localtime(t))
    age = int(time.time()) - t
    ago = f"{age}s" if age < 120 else f"{age // 60}m" if age < 7200 else f"{age // 3600}h"
    return hms + (f" ({ago} ago)" if age >= 0 else '')


# ----------------------------------------------------------- #
# std::sort (libstdc++ introsort), so ties land where the C++ window puts them
# ----------------------------------------------------------- #


def cxx_sort(a: list, less) -> None:
    n = len(a)
    if n < 2:
        return

    def unguarded_linear_insert(last):
        val = a[last]
        nxt = last - 1
        while less(val, a[nxt]):
            a[last] = a[nxt]
            last = nxt
            nxt -= 1
        a[last] = val

    def insertion_sort(first, last):
        if first == last:
            return
        for i in range(first + 1, last):
            if less(a[i], a[first]):
                val = a[i]
                a[first + 1:i + 1] = a[first:i]
                a[first] = val
            else:
                unguarded_linear_insert(i)

    def push_heap(first, hole, top, value):
        parent = (hole - 1) // 2
        while hole > top and less(a[first + parent], value):
            a[first + hole] = a[first + parent]
            hole = parent
            parent = (hole - 1) // 2
        a[first + hole] = value

    def adjust_heap(first, hole, length, value):
        top = hole
        second = hole
        while second < (length - 1) // 2:
            second = 2 * (second + 1)
            if less(a[first + second], a[first + second - 1]):
                second -= 1
            a[first + hole] = a[first + second]
            hole = second
        if length % 2 == 0 and second == (length - 2) // 2:
            second = 2 * (second + 1)
            a[first + hole] = a[first + second - 1]
            hole = second - 1
        push_heap(first, hole, top, value)

    def heap_sort(first, last):
        length = last - first
        if length >= 2:
            parent = (length - 2) // 2
            while True:
                adjust_heap(first, parent, length, a[first + parent])
                if parent == 0:
                    break
                parent -= 1
        while last - first > 1:
            last -= 1
            value = a[last]
            a[last] = a[first]
            adjust_heap(first, 0, last - first, value)

    def move_median_to_first(result, x, y, z):
        if less(a[x], a[y]):
            if less(a[y], a[z]):
                a[result], a[y] = a[y], a[result]
            elif less(a[x], a[z]):
                a[result], a[z] = a[z], a[result]
            else:
                a[result], a[x] = a[x], a[result]
        elif less(a[x], a[z]):
            a[result], a[x] = a[x], a[result]
        elif less(a[y], a[z]):
            a[result], a[z] = a[z], a[result]
        else:
            a[result], a[y] = a[y], a[result]

    def unguarded_partition(first, last, pivot):
        while True:
            while less(a[first], a[pivot]):
                first += 1
            last -= 1
            while less(a[pivot], a[last]):
                last -= 1
            if not first < last:
                return first
            a[first], a[last] = a[last], a[first]
            first += 1

    def introsort_loop(first, last, depth):
        while last - first > 16:
            if depth == 0:
                heap_sort(first, last)
                return
            depth -= 1
            mid = first + (last - first) // 2
            move_median_to_first(first, first + 1, mid, last - 1)
            cut = unguarded_partition(first + 1, last, first)
            introsort_loop(cut, last, depth)
            last = cut

    introsort_loop(0, n, (n.bit_length() - 1) * 2)
    if n > 16:
        insertion_sort(0, 16)
        for i in range(16, n):
            unguarded_linear_insert(i)
    else:
        insertion_sort(0, n)


def stable_sort(a: list, less) -> None:
    a.sort(key=cmp_to_key(lambda x, y: -1 if less(x, y) else (1 if less(y, x) else 0)))


# ----------------------------------------------------------- #
# The trader's day (osamon trader_model)
# ----------------------------------------------------------- #

MARK_REFUSED, MARK_CANDIDATE, MARK_BUY_PLACED, MARK_BUY_FILLED, MARK_SELL_PLACED, MARK_SELL_FILLED, MARK_CANCEL, \
    MARK_REPLACED, MARK_STOP, MARK_EXIT_MODE, MARK_HUMAN = range(11)


class TraderEvent:
    __slots__ = ('secs', 'time', 'event', 'ticker', 'data', 'line')

    def __init__(self):
        self.secs, self.time, self.event, self.ticker, self.data, self.line = -1, '', '', '', {}, 0


def parse_trader_event(line: str, line_number: int):
    if not line.strip(' \t\r\n'):
        return None
    j = parse_json(line)
    if not isinstance(j, dict):
        return None
    ev = TraderEvent()
    ev.data = j
    ev.line = line_number
    ev.time = jstr(j, 'time')
    ev.secs = clock_seconds(ev.time)
    ev.event = jstr(j, 'event')
    ev.ticker = jstr(j, 'ticker')
    if not ev.ticker and isinstance(j.get('intent'), dict):
        ev.ticker = jstr(j['intent'], 'ticker')
    return ev if ev.event else None


FINAL = ('FILLED', 'CANCELLED', 'CANCELED', 'REJECTED', 'EXPIRED', 'FAILED')


class Order:
    __slots__ = ('client_order_id', 'leg', 'side', 'order_type', 'purpose', 'session', 'quantity', 'limit_price',
                 'stop_price', 'status', 'filled_qty', 'filled_price', 'placed_secs', 'filled_secs', 'last_secs',
                 'versions', 'cancel_reason')

    def __init__(self, cid=''):
        self.client_order_id = cid
        self.leg = self.side = self.order_type = self.purpose = self.session = self.cancel_reason = ''
        self.quantity = self.limit_price = self.stop_price = self.filled_qty = self.filled_price = 0.0
        self.status = 'PLACED'
        self.placed_secs = self.filled_secs = self.last_secs = -1
        self.versions = 1

    def working(self) -> bool:
        return self.status not in FINAL


class Lane:
    def __init__(self, ticker: str, secs: int):
        self.ticker = ticker
        self.first_secs, self.last_secs = secs, -1
        self.entry_mode = self.exit_mode = self.entry_state = self.direction = ''
        self.levels: dict[str, float] = {}
        self.refusals = 0
        self.last_refusal = ''
        self.orders: list[Order] = []
        self.marks: list[tuple[int, int, str]] = []
        self.last_price = 0.0
        self.last_price_secs = -1
        self.first_fill_secs = self.closed_secs = -1
        self.broken = False
        self.slot = self.book = self.model = self.entry_type = ''
        self.type_state = self.type_news = self.type_slot = ''

    def bought(self) -> float:
        n = 0.0
        for o in self.orders:
            if o.side == 'BUY':
                n += o.filled_qty
        return n

    def sold(self) -> float:
        n = 0.0
        for o in self.orders:
            if o.side == 'SELL':
                n += o.filled_qty
        return n

    def held(self) -> float:
        return self.bought() - self.sold()

    def _avg(self, side: str) -> float:
        q = cost = 0.0
        for o in self.orders:
            if o.side == side and o.filled_qty > 0:
                q += o.filled_qty
                cost += o.filled_qty * o.filled_price
        return cost / q if q > 0 else 0.0

    def avg_buy(self) -> float:
        return self._avg('BUY')

    def avg_sell(self) -> float:
        return self._avg('SELL')

    def realized(self) -> float:
        s = self.sold()
        return s * (self.avg_sell() - self.avg_buy()) if s > 0 else 0.0

    def unrealized(self) -> float:
        h = self.held()
        if h <= 0 or self.last_price <= 0:
            return 0.0
        return h * (self.last_price - self.avg_buy())

    def working_buys(self) -> int:
        return sum(1 for o in self.orders if o.side == 'BUY' and o.working())

    def working_sells(self) -> int:
        return sum(1 for o in self.orders if o.side == 'SELL' and o.working())

    def cost(self) -> float:
        return self.bought() * self.avg_buy()

    def state(self) -> str:
        b = self.bought()
        if b > 0:
            if self.sold() >= b:
                return 'Closed'
            if self.working_sells() > 0:
                return 'Exiting'
            return 'Held'
        any_buy = any(o.side == 'BUY' for o in self.orders)
        if self.working_buys() > 0:
            return 'Working'
        if any_buy:
            return 'Cancelled'
        if self.marks and self.marks[-1][1] == MARK_REFUSED:
            return 'Refused'
        if self.entry_mode or self.levels:
            return 'Candidate'
        return 'Refused'

    def entry_session(self) -> str:
        first = -1
        for o in self.orders:
            if o.purpose != 'entry' or o.filled_qty <= 0 or o.placed_secs < 0:
                continue
            if first < 0 or o.placed_secs < first:
                first = o.placed_secs
        return '' if first < 0 else session_name(first)

    def exits(self) -> str:
        out = []
        for o in self.orders:
            if o.side != 'SELL' or o.status != 'FILLED':
                continue
            if o.purpose == 'flatten':
                out.append('flatten')
            elif o.leg.endswith('t'):
                out.append('T' + o.leg[1:-1])
            else:
                out.append('stop')
        return ', '.join(out)

    def find_order(self, cid: str):
        for o in self.orders:
            if o.client_order_id == cid:
                return o
        return None


def _leg_of(cid: str, ticker: str) -> str:
    pos = cid.find(ticker, 3)
    return '' if pos < 0 else cid[pos + len(ticker):]


def _read_levels(lane: Lane, levels) -> None:
    if not isinstance(levels, dict):
        return
    for k, v in levels.items():
        if is_num(v):
            lane.levels[k] = float(v)
        elif k == 'Direction' and isinstance(v, str):
            lane.direction = v
        elif k == 'Model' and isinstance(v, str):
            lane.model = v


class TraderDay:
    def __init__(self):
        self.lanes: list[Lane] = []
        self._by_ticker: dict[str, Lane] = {}
        self.goal = self.cash = self.corrections = None
        self.cycles, self.last_cycle_secs = 0, -1
        self.kill_secs, self.kill_reason = -1, ''
        self.flatten_secs, self.flatten_reason = -1, ''
        self.errors = self.counted_errors = 0
        self.last_error = ''
        self.start_settled = 0.0

    def lane_for(self, ticker: str, secs: int) -> Lane:
        lane = self._by_ticker.get(ticker)
        if lane is None:
            lane = Lane(ticker, secs)
            self.lanes.append(lane)
            self._by_ticker[ticker] = lane
        return lane

    def apply(self, ev: TraderEvent) -> None:
        d, e = ev.data, ev.event
        if e == 'cycle_ok':
            self.cycles += 1
            self.last_cycle_secs = ev.secs
            return
        if e == 'start_of_day':
            self.start_settled = jnum(d, 'settled_cash')
            return
        if e == 'goal':
            self.goal = d
            return
        if e == 'cash':
            self.cash = d
            return
        if e == 'corrections':
            self.corrections = d
            return
        if e == 'error':
            self.errors += 1
            c = d.get('counts')
            if not isinstance(c, bool) or c:
                self.counted_errors += 1
            self.last_error = jstr(d, 'message')
            return
        if e == 'kill':
            self.kill_secs, self.kill_reason = ev.secs, jstr(d, 'reason')
            return
        if e == 'flattened':
            self.flatten_secs, self.flatten_reason = ev.secs, jstr(d, 'reason')
            return
        if e == 'human_controls':
            return
        if not ev.ticker:
            return
        lane = self.lane_for(ev.ticker, ev.secs)
        lane.last_secs = ev.secs
        m = d.get('model')
        if isinstance(m, str) and m:
            lane.model = m
        marks = lane.marks
        if e == 'refused':
            lane.refusals += 1
            reason = jstr(d, 'reason')
            if reason != lane.last_refusal or not marks or marks[-1][1] != MARK_REFUSED:
                marks.append((ev.secs, MARK_REFUSED, 'refused: ' + reason))
            lane.last_refusal = reason
        elif e == 'reject':
            what = 'broker rejected the ' + jstr(d, 'side').lower() + ': ' + jstr(d, 'code')
            marks.append((ev.secs, MARK_REFUSED, what))
            lane.last_refusal = what
        elif e in ('entry_mode', 'exit_mode'):
            mode = jstr(d, 'mode')
            if e == 'entry_mode':
                if mode != lane.entry_mode:
                    marks.append((ev.secs, MARK_CANDIDATE, 'entry mode ' + mode))
                lane.entry_mode = mode
            else:
                if mode != lane.exit_mode:
                    marks.append((ev.secs, MARK_EXIT_MODE, 'exit mode ' + mode))
                lane.exit_mode = mode
            reads = d.get('reads')
            if isinstance(reads, dict):
                lane.entry_state = jstr(reads, 'Entry_State')
                if e == 'entry_mode':
                    lane.type_state = lane.entry_state
                last = jnum(reads, 'Intraday_Last')
                if last > 0 and lane.last_price_secs < 0:
                    lane.last_price = last
            if 'levels' in d:
                _read_levels(lane, d['levels'])
        elif e == 'slot_entry':
            lane.slot = jstr(d, 'slot') or 'news'
            lane.type_slot = 'surge_slot' if jstr(d, 'slot') == 'surge' else 'news_slot'
            marks.append((ev.secs, MARK_CANDIDATE, 'slot %s: volume %.1fx the usual (%s)'
                          % (lane.slot, jnum(d, 'ratio'), jstr(d, 'source'))))
        elif e == 'news_entry':
            if jstr(d, 'book') == 'news':
                lane.book = 'news'
            if jbool(d, 'night', False) or jstr(d, 'entry_type') == 'night_news':
                lane.entry_type = 'night_news'
            else:
                lane.type_news = 'news_play' if jstr(d, 'book') == 'news' else 'news_pick'
        elif e == 'entry_levels':
            levels = d.get('levels') if 'levels' in d else None
            if 'levels' in d:
                _read_levels(lane, levels)
            if jstr(d, 'entry_type'):
                lane.entry_type = jstr(d, 'entry_type')
            else:
                st = lane.type_state
                hod = jstr(d, 'model') == 'runner_hod' or (isinstance(levels, dict) and jstr(levels, 'Model') == 'runner_hod')
                if hod:
                    lane.entry_type = 'list_runner_hod' if st.startswith('List runner') else 'runner_hod'
                elif st.startswith('Runner pullback'):
                    lane.entry_type = 'runner_pullback'
                elif lane.type_slot:
                    lane.entry_type = lane.type_slot
                elif lane.type_news:
                    lane.entry_type = lane.type_news
                elif '(list runner:' in st:
                    lane.entry_type = 'list_runner_wide'
                else:
                    lane.entry_type = 'plan_limit'
        elif e == 'placed':
            it = d.get('intent')
            if not isinstance(it, dict):
                return
            cid = jstr(it, 'client_order_id')
            o = lane.find_order(cid)
            if o is None:
                o = Order(cid)
                o.placed_secs = ev.secs
                lane.orders.append(o)
            else:
                o.versions += 1
            o.leg, o.side, o.order_type = jstr(it, 'leg'), jstr(it, 'side'), jstr(it, 'order_type')
            o.purpose, o.session = jstr(it, 'purpose'), jstr(it, 'session')
            o.quantity, o.limit_price, o.stop_price = jnum(it, 'quantity'), jnum(it, 'limit_price'), jnum(it, 'stop_price')
            o.status = 'PLACED'
            o.last_secs = ev.secs
            px = o.limit_price if o.limit_price > 0 else o.stop_price
            marks.append((ev.secs, MARK_BUY_PLACED if o.side == 'BUY' else MARK_SELL_PLACED,
                          '%s %s %s %.0f @ %.2f' % (o.leg, o.side, o.order_type, o.quantity, px)))
        elif e == 'status':
            cid = jstr(d, 'client_order_id')
            o = lane.find_order(cid)
            if o is None:
                o = Order(cid)
                o.placed_secs = ev.secs
                o.leg = _leg_of(cid, lane.ticker)
                o.side = 'BUY' if o.leg.startswith('b') else 'SELL'
                lane.orders.append(o)
            status = jstr(d, 'status')
            filled, px = jnum(d, 'filled_qty'), jnum(d, 'filled_price')
            newly = filled > o.filled_qty
            o.status = status
            if filled > 0:
                o.filled_qty = filled
            if px > 0:
                o.filled_price = px
            o.last_secs = ev.secs
            if newly:
                o.filled_secs = ev.secs
                marks.append((ev.secs, MARK_BUY_FILLED if o.side == 'BUY' else MARK_SELL_FILLED,
                              '%s filled %.0f @ %.2f' % (o.leg or cid, o.filled_qty, o.filled_price)))
                if o.side == 'BUY' and lane.first_fill_secs < 0:
                    lane.first_fill_secs = ev.secs
                b = lane.bought()
                if b > 0 and lane.sold() >= b:
                    lane.closed_secs = ev.secs
            elif status in ('CANCELLED', 'CANCELED', 'REJECTED'):
                marks.append((ev.secs, MARK_CANCEL, (o.leg or cid) + ' ' + status.lower()))
        elif e == 'cancel_requested':
            o = lane.find_order(jstr(d, 'client_order_id'))
            if o is not None:
                o.cancel_reason = jstr(d, 'reason')
                o.last_secs = ev.secs
        elif e == 'replaced':
            o = lane.find_order(jstr(d, 'client_order_id'))
            px = jnum(d, 'limit_price')
            if o is not None:
                o.versions += 1
                if px > 0:
                    o.limit_price = px
                o.last_secs = ev.secs
            marks.append((ev.secs, MARK_REPLACED, 'replaced @ %.2f' % px))
        elif e == 'human':
            text = 'human ' + jstr(d, 'action') + ' ' + jstr(d, 'status')
            if jstr(d, 'result'):
                text += ': ' + jstr(d, 'result')
            elif jstr(d, 'reason'):
                text += ' (' + jstr(d, 'reason') + ')'
            marks.append((ev.secs, MARK_HUMAN, text))
        elif e == 'night_quote':
            px = jnum(d, 'price')
            if px > 0 and ev.secs >= lane.last_price_secs:
                lane.last_price, lane.last_price_secs = px, ev.secs
        elif e in ('ext_stop', 'entry_broken'):
            last = jnum(d, 'last')
            if last > 0:
                lane.last_price = last
            lane.broken = True
            marks.append((ev.secs, MARK_STOP, '%s: last %.2f, stop %.2f' % (e, last, jnum(d, 'stop'))))

    def build(self, events, quotes=None) -> None:
        for ev in events:
            self.apply(ev)
        if not quotes:
            return
        for lane in self.lanes:
            series = quotes.get(lane.ticker)
            if series:
                lane.last_price_secs, lane.last_price = series[-1]

    def realized(self) -> float:
        n = 0.0
        for lane in self.lanes:
            n += lane.realized()
        return n

    def unrealized(self) -> float:
        n = 0.0
        for lane in self.lanes:
            n += lane.unrealized()
        return n

    def held(self) -> int:
        return sum(1 for lane in self.lanes if lane.held() > 0)

    def working(self) -> int:
        return sum(lane.working_buys() + lane.working_sells() for lane in self.lanes)


class FileTail:
    """Whole new lines of a growing file (a partial last line waits for the next read)"""

    def __init__(self, path: str = ''):
        self.reset(path)

    def reset(self, path: str) -> None:
        self.path, self.offset, self.partial, self.lines = path, 0, b'', 0

    def read(self) -> tuple[list[bytes], bool]:
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return [], False
        restarted = False
        if size < self.offset:
            self.offset, self.partial, self.lines = 0, b'', 0
            restarted = True
        if size == self.offset:
            return [], restarted
        try:
            with open(self.path, 'rb') as f:
                f.seek(self.offset)
                chunk = f.read(size - self.offset)
        except OSError:
            return [], restarted
        self.offset += len(chunk)
        buf = self.partial + chunk
        parts = buf.split(b'\n')
        self.partial = parts.pop()
        self.lines += len(parts)
        return parts, restarted


_ATOF = re.compile(rb'\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)')


def _atof(b: bytes) -> float:
    m = _ATOF.match(b)
    return float(m.group(1)) if m else 0.0


class QuoteSeries:
    """The SIP quote poller's file (Time,Ticker,Price,Volume): a price series per ticker"""

    def __init__(self, path: str = ''):
        self.reset(path)

    def reset(self, path: str) -> None:
        self.tail = FileTail(path)
        self.series: dict[str, list[tuple[int, float]]] = {}
        self.header = False

    def update(self) -> bool:
        lines, restarted = self.tail.read()
        if restarted:
            self.series.clear()
            self.header = False
        if not lines:
            return restarted
        for line in lines:
            if not self.header:
                self.header = True
                if line.startswith(b'Time,'):
                    continue
            a = line.find(b',')
            b = line.find(b',', a + 1) if a >= 0 else -1
            if b < 0:
                continue
            c = line.find(b',', b + 1)
            secs = clock_seconds(line[:a].decode('latin-1'))
            ticker = line[a + 1:b].decode('utf-8', 'replace')
            px = _atof(line[b + 1:] if c < 0 else line[b + 1:c])
            if secs < 0 or not ticker or px <= 0:
                continue
            self.series.setdefault(ticker, []).append((secs, px))
        return True


def trader_event_file(root: str, api: str, mode: str, day: str, side: str = 'long') -> str:
    if side == 'night':
        return f"{root}/trading/{api}/{mode}/night/{day}.jsonl"
    return f"{root}/trading/{api}/{mode}/{day}{'_short' if side == 'short' else ''}.jsonl"


def quote_file(root: str, day: str) -> str:
    return f"{root}/screeners/sip/quotes/{day}.csv"


def trader_days(root: str, api: str, mode: str, side: str = 'long') -> list[str]:
    """Newest first"""
    ext = '_short.jsonl' if side == 'short' else '.jsonl'
    d = f"{root}/trading/{api}/{mode}" + ('/night' if side == 'night' else '')
    try:
        names = os.listdir(d)
    except OSError:
        return []
    days = [n[:10] for n in names
            if len(n) == 10 + len(ext) and n[10:] == ext and n[4] == '-' and n[7] == '-']
    return sorted(days, reverse=True)


def broker_own_dir(root: str, api: str) -> str:
    return root + '/trading' + ('' if api == 'webull' else '/' + api)


class TraderSource:
    """One day's ledger, read as it grows (night: times after midnight run on from 24:00)"""

    def __init__(self):
        self.root = self.api = self.mode = self.day = ''
        self.side = 'long'
        self.events: list[TraderEvent] = []
        self.tail = FileTail()
        self.quotes = QuoteSeries()

    def open(self, root, api, mode, day, side='long', quote_root='') -> None:
        self.root, self.api, self.mode, self.day, self.side = root, api, mode, day, side
        self.events = []
        self.tail.reset(trader_event_file(root, api, mode, day, side))
        self.quotes.reset(quote_file(quote_root or root, day))
        self.poll()

    def poll(self) -> bool:
        first = self.tail.lines + 1
        lines, restarted = self.tail.read()
        if restarted:
            self.events = []
            first = 1
        for i, raw in enumerate(lines):
            try:
                text = raw.decode('utf-8')
            except UnicodeDecodeError:
                continue
            ev = parse_trader_event(text, first + i)
            if ev is None:
                continue
            if self.side == 'night' and 0 <= ev.secs < 12 * 3600:
                ev.secs += 24 * 3600
            self.events.append(ev)
        q = self.quotes.update()
        return bool(lines) or restarted or q

    def file_exists(self) -> bool:
        return os.path.exists(self.tail.path)


def load_trader_day(root, api, mode, day, side='long'):
    src = TraderSource()
    src.open(root, api, mode, day, side)
    if not src.file_exists():
        return None
    d = TraderDay()
    d.build(src.events, src.quotes.series)
    return d


# ----------------------------------------------------------- #
# Cores and accounts
# ----------------------------------------------------------- #


class CoreInfo:
    def __init__(self, name='', production=False, root=''):
        self.name, self.production, self.root = name, production, root
        self.role = 'production' if production else 'dev'
        self.run_mode = self.data_mode = self.owner = ''

    def label(self) -> str:
        return f"{self.name} ({self.role}, {self.run_mode})"


def load_cores(main_root: str) -> list[CoreInfo]:
    """Production first, then the dev cores by name. DEV's registry and cores ($OSA_DEV_DATA/cores,
    cores/registry.py cores_dir, 12/04/2026), never production's <main>/cores; production's root is the main root."""
    from .cores import registry
    cores_dir = registry.cores_dir(main_root)
    reg = read_json(registry.registry_path(main_root))
    prod = reg['production'] if isinstance(reg, dict) and isinstance(reg.get('production'), str) else 'public'
    names = [prod]
    if isinstance(reg, dict) and isinstance(reg.get('cores'), dict):
        names += sorted(k for k in reg['cores'] if k != prod)
    out = []
    for n in names:
        c = CoreInfo(n, n == prod, main_root if n == prod else f"{cores_dir}/{n}")
        m = read_json(f"{cores_dir}/{n}/core.json")

        def s(k, dflt):
            return m[k] if isinstance(m, dict) and isinstance(m.get(k), str) else dflt
        c.run_mode = s('run_mode', 'paper' if c.production else 'virtual')
        c.data_mode = s('data_mode', 'independent' if c.production else 'shadow')
        c.owner = s('owner', '')
        if c.production and c.run_mode == 'virtual':
            c.run_mode = 'paper'
        out.append(c)
    return out


def find_core(main_root: str, name: str) -> CoreInfo:
    cores = load_cores(main_root)
    for c in cores:
        if c.name == name:
            return c
    return cores[0]


class Account:
    def __init__(self, name='', label='', root='', mode='', side='long', core='', live=False, api='webull'):
        self.name, self.label, self.root, self.mode, self.side = name, label, root, mode, side
        self.core, self.live, self.api = core, live, api
        self.main = ''          # a dev core's main root (production's market data: the quotes), '' = from root


def find_accounts(main_root: str) -> list[Account]:
    def has(a):
        return bool(trader_days(a.root, a.api, a.mode, a.side))
    out = [Account('live', 'LIVE (public) - REAL MONEY', main_root, 'live', live=True)]
    rest = []
    a = Account('paper', 'Paper (public)', main_root, 'paper')
    if has(a):
        rest.append(a)
    a = Account('paper-night', 'Night (paper)', main_root, 'paper', 'night')
    if has(a):
        rest.append(a)
    for c in load_cores(main_root):
        if c.production:
            continue
        live = c.run_mode == 'live'
        a = Account('core:' + c.name + ('' if c.run_mode == 'virtual' else ':' + c.run_mode),
                    f"Core {c.name} ({c.run_mode})" + (' - REAL MONEY' if live else ''), c.root, c.run_mode,
                    core=c.name, live=live)
        a.main = main_root      # a dev core's root is DEV's ($OSA_DEV_DATA/cores/<name>): the quotes stay main's
        (out if live else rest).append(a)
    return out + rest


def default_var_root(main_root: str) -> str:
    return os.environ.get('OSAvar') or main_root + '/var'


def default_db_root(main_root: str) -> str:
    return os.environ.get('OSAdb') or main_root + '/db'


def scorer_dir(var_root: str, db_root: str = '') -> str:
    db = db_root or os.environ.get('OSAdb') or os.path.dirname(var_root) + '/db'
    if os.path.exists(db + '/journal'):
        return db + '/journal'
    return var_root + '/osa_monitor/journal'


# ----------------------------------------------------------- #
# The journal (osamon journal_model)
# ----------------------------------------------------------- #


class JournalTrade:
    def __init__(self):
        self.account = self.day = self.ticker = self.session = self.book = self.model = ''
        self.entry_mode = self.entry_state = self.exit_mode = self.exits = self.result = self.cause = ''
        self.entry_type = ''
        self.net = self.net_pct = self.shares = self.held = self.cost = 0.0
        self.avg_buy = self.avg_sell = self.last = self.open_pnl = 0.0
        self.opened = self.closed = -1
        self.has_pct = self.broken = False


def model_name(account: str, book: str, session: str) -> str:
    return f"{account} · {book}" + (f" · {session}" if session else '')


def _cause(lane: Lane, t: JournalTrade) -> str:
    exits = t.exits
    target, stop, flat = 'T' in exits, 'stop' in exits, 'flatten' in exits
    if t.result == 'Open':
        how = 'open'
        if t.open_pnl != 0:
            how += (', up ' if t.open_pnl > 0 else ', down ') + fmt2(abs(t.open_pnl))
    elif t.result == 'Win':
        how = (f"target hit ({exits})" if target else 'sold up at the flatten' if flat
               else 'stop sold above the cost (raised stop)' if stop else f"sold up ({exits})")
    else:
        how = ('entry broke its stop' if lane.broken else 'stopped out' if stop else 'flattened under the cost' if flat
               else f"targets hit but the rest lost more ({exits})" if target else f"sold down ({exits})")
        if lane.broken and exits and exits != 'stop':
            how += f" ({exits})"
    entry = ''
    if t.entry_mode:
        entry = t.entry_mode + ' entry'
    if t.entry_state:
        entry += (' while ' if entry else '') + t.entry_state
    if lane.slot:
        entry += (', ' if entry else '') + 'news slot ' + lane.slot
    return how + '; ' + entry if entry else how


def journal_trades(a: Account, day: str, d: TraderDay) -> list[JournalTrade]:
    out = []
    for lane in d.lanes:
        if lane.bought() <= 0:
            continue
        t = JournalTrade()
        t.account, t.day, t.ticker, t.session = a.name, day, lane.ticker, lane.entry_session()
        t.book = ('Runner HOD' if lane.model == 'runner_hod' else lane.model if lane.model
                  else ('Surge slot' if lane.slot == 'surge' else 'News slot') if lane.slot
                  else 'News book' if lane.book == 'news' else 'Night list' if a.side == 'night' else 'SIP list')
        t.model = model_name(a.name, t.book, t.session)
        t.entry_type = lane.entry_type or 'plan_limit'
        t.entry_mode, t.entry_state, t.exit_mode, t.exits = lane.entry_mode, lane.entry_state, lane.exit_mode, lane.exits()
        t.net = c_round(lane.realized() * 100) / 100
        t.shares, t.held, t.cost = lane.bought(), lane.held(), lane.cost()
        t.avg_buy, t.avg_sell, t.last = lane.avg_buy(), lane.avg_sell(), lane.last_price
        t.open_pnl = lane.unrealized() if t.held > 0 and lane.last_price > 0 else 0.0
        t.result = 'Open' if t.held > 0 else ('Win' if t.net > 0 else 'Loss')
        if t.cost > 0:
            t.net_pct, t.has_pct = t.net / t.cost, True
        t.opened, t.closed, t.broken = lane.first_fill_secs, lane.closed_secs, lane.broken
        t.cause = _cause(lane, t)
        out.append(t)
    out.sort(key=lambda t: t.opened)
    return out


class Stats:
    def __init__(self):
        self.trades = self.closed = self.wins = self.losses = self.open = 0
        self.net = self.today = self.best = self.worst = self.sum_win = self.sum_loss = self.open_pnl = 0.0
        self.best_ticker = self.worst_ticker = self.first_day = self.last_day = ''

    def add(self, t: JournalTrade, today_day: str) -> None:
        self.trades += 1
        if not self.first_day or t.day < self.first_day:
            self.first_day = t.day
        if t.day > self.last_day:
            self.last_day = t.day
        self.net += t.net
        if t.day == today_day:
            self.today += t.net + t.open_pnl
        if t.result == 'Open':
            self.open += 1
            self.open_pnl += t.open_pnl
            return
        self.closed += 1
        if t.result == 'Win':
            self.wins += 1
            self.sum_win += t.net
        else:
            self.losses += 1
            self.sum_loss += t.net
        if not self.best_ticker or t.net > self.best:
            self.best, self.best_ticker = t.net, t.ticker + ' ' + t.day[5:]
        if not self.worst_ticker or t.net < self.worst:
            self.worst, self.worst_ticker = t.net, t.ticker + ' ' + t.day[5:]

    def win_rate(self) -> float:
        return self.wins / self.closed if self.closed else 0.0

    def avg_win(self) -> float:
        return self.sum_win / self.wins if self.wins else 0.0

    def avg_loss(self) -> float:
        return self.sum_loss / self.losses if self.losses else 0.0


class AccountJournal:
    def __init__(self, account: Account):
        self.account = account
        self.src = TraderSource()
        self.day = TraderDay()
        self.today: list[JournalTrade] = []
        self.history: dict[str, list[JournalTrade]] = {}
        self.past: dict[str, TraderDay] = {}

    def open(self, d: str) -> None:
        a = self.account
        qroot = ''
        if a.core:
            i = a.root.find('/cores/')
            qroot = a.main or (a.root if i < 0 else a.root[:i])
        self.src.open(a.root, a.api, a.mode, d, a.side, qroot)
        self.history, self.past = {}, {}
        for h in sorted(trader_days(a.root, a.api, a.mode, a.side)):
            if h >= d or h < JOURNAL_FIRST_DAY:
                continue
            td = load_trader_day(a.root, a.api, a.mode, h, a.side)
            if td is not None:
                self.history[h] = journal_trades(a, h, td)
                self.past[h] = td
        self.rebuild()

    def poll(self) -> bool:
        if not self.src.poll():
            return False
        self.rebuild()
        return True

    def rebuild(self) -> None:
        self.day = TraderDay()
        self.day.build(self.src.events, self.src.quotes.series)
        self.today = journal_trades(self.account, self.src.day, self.day)

    def all(self) -> list[JournalTrade]:
        out = []
        for h in sorted(self.history):
            out += self.history[h]
        return out + self.today

    def last_cycle_age(self) -> int:
        if self.day.last_cycle_secs < 0:
            return -1
        now = now_seconds()
        if self.src.day != today():
            if self.account.side != 'night':
                return -1
            now += 86400
        return now - self.day.last_cycle_secs


class ScorerFiles:
    """The journal scorer's files: the rule scorecard, the day's refusals and every day's missed picks"""

    def __init__(self):
        self.dir = self.day = ''
        self.scorecard = self.refusals_today = self.missed_today = None
        self.missed_all: list = []
        self.mtimes: dict[str, int] = {}

    def load(self, var_root: str, d: str, db_root: str = '') -> bool:
        was = self.dir
        self.dir = scorer_dir(var_root, db_root)
        changed = d != self.day or self.dir != was
        self.day = d

        def mtime(p):
            try:
                return os.stat(p).st_mtime_ns
            except OSError:
                return -1

        def load(path, attr):
            nonlocal changed
            m = mtime(path)
            if not changed and self.mtimes.get(path) == m:
                return
            self.mtimes[path] = m
            setattr(self, attr, None if m < 0 else read_json(path))
            changed = True
        load(self.dir + '/scorecard.json', 'scorecard')
        load(f"{self.dir}/refusals/{d}.json", 'refusals_today')
        load(f"{self.dir}/missed/{d}.json", 'missed_today')
        if changed:
            self.missed_all = []
            try:
                files = sorted((os.path.join(self.dir + '/missed', n) for n in os.listdir(self.dir + '/missed')),
                               reverse=True)
            except OSError:
                files = []
            for f in files:
                j = read_json(f)
                if isinstance(j, dict) and isinstance(j.get('picks'), list):
                    self.missed_all += j['picks']
        return changed


class Runner:
    def __init__(self, ticker=''):
        self.ticker = ticker
        self.reasons = self.news_title = self.news_rating = self.phase = self.first_seen = self.last_seen = ''
        self.gain_pct = self.last = self.upside_pct = 0.0
        self.score = 0
        self.current = False


def merge_runners(snap, runners: dict, latest: bool) -> None:
    if not isinstance(snap, dict) or not isinstance(snap.get('runners'), list):
        return
    at = jstr(snap, 'at')
    if latest:
        for r in runners.values():
            r.current = False
    for j in snap['runners']:
        if not isinstance(j, dict):
            continue
        t = jstr(j, 'Ticker')
        if not t:
            continue
        r = runners.get(t)
        if r is None:
            r = runners[t] = Runner()
        if not r.ticker:
            r.ticker, r.first_seen = t, at
        r.last_seen = at
        r.reasons, r.news_title = jstr(j, 'Runner_Reasons'), jstr(j, 'News_Hot_Title')
        r.news_rating, r.phase = jstr(j, 'News_Hot_Rating'), jstr(j, 'Phase')
        r.gain_pct, r.last, r.upside_pct = jnum(j, 'Gain_Pct'), jnum(j, 'Last'), jnum(j, 'Upside_Pct')
        r.score = int(jnum(j, 'Runner_Score'))
        if latest:
            r.current = True


# ----------------------------------------------------------- #
# The realtime object database (osa_ingest: events.gxd + commit.bin), read only
# ----------------------------------------------------------- #

RECORD_MAGIC = 0x5241534F       # 'OSAR'
COMMIT_MAGIC = 0x4D43534F       # 'OSCM'
KIND_HOT_STATE, KIND_RUNNERS, KIND_SCAN_GAINERS = 4, 6, 12
from .hot_delta import KIND_HOT_DELTA, hot_apply  # noqa: E402  (12/09: the hot list's changes-only records)
_HEAD = struct.Struct('<IHHqqQQHbBBBHQII')    # RecordHeader, 64 bytes
_COMMIT = struct.Struct('<IIQQQqqi')


def realtime_day_dir(realtime_root: str, day: str, db_realtime: str = '') -> str:
    def has_day(d):
        return any(os.path.exists(d + '/' + f) for f in ('commit.bin', 'events.sqlite', 'events.gxd'))
    live = realtime_root + '/' + day
    if has_day(live):
        return live
    if len(day) != 10:
        return ''
    if not db_realtime:
        db_realtime = os.environ.get('OSAdb', '') and os.environ['OSAdb'] + '/realtime'
        if not db_realtime:
            db_realtime = os.path.dirname(os.path.dirname(os.path.dirname(realtime_root))) + '/db/realtime'
    pub = db_realtime + '/' + day
    if has_day(pub):
        return pub
    arc = os.path.join(os.path.dirname(realtime_root), 'archive', day[:4], day[5:7], day[8:10])
    return arc if has_day(arc) else ''


class DayReader:
    """A realtime day's records in order (osa_db_reader.h DayReader, the datareel backend); the SQLite backend is
    not built in the C++ reader either, so a day kept in events.sqlite does not open"""

    def __init__(self):
        self.dir = ''
        self.last_seq = 0
        self.last_off = 0
        self.ident = None
        self.seen: set = set()

    def open(self, root: str, day: str, db_realtime: str = '') -> bool:
        self.close()
        d = realtime_day_dir(root, day, db_realtime) or root + '/' + day
        if os.path.exists(d + '/events.sqlite'):
            return False
        c = self._commit(d)
        if c is None or c[0] != COMMIT_MAGIC or not os.path.isfile(d + '/events.gxd'):
            return False
        self.dir = d
        self.ident = self._ids()
        for _ in range(1000):          # wait (2 s) while the writer is inside a batch
            c = self._commit(d)
            if c is None or not c[2] & 1:
                break
            time.sleep(0.002)
        return True

    def close(self) -> None:
        self.dir, self.last_seq, self.last_off, self.ident = '', 0, 0, None
        self.seen = set()

    def is_open(self) -> bool:
        return bool(self.dir)

    @staticmethod
    def _commit(d: str):
        try:
            with open(d + '/commit.bin', 'rb') as f:
                raw = f.read(_COMMIT.size)
            return _COMMIT.unpack(raw) if len(raw) == _COMMIT.size else None
        except OSError:
            return None

    def _ids(self):
        out = []
        for f in ('commit.bin', 'events.gxd'):
            try:
                st = os.stat(self.dir + '/' + f)
                out.append((st.st_dev, st.st_ino))
            except OSError:
                out.append(None)
        return tuple(out)

    def heartbeat(self) -> int:
        c = self._commit(self.dir) if self.dir else None
        return c[6] if c else 0

    def poll(self, fn) -> int:
        """fn(kind, payload bytes) for each record committed since the last poll; the count"""
        if not self.dir:
            return 0
        resync = False
        ids = self._ids()
        if ids != self.ident:          # a gxrepl swap replaced the day: read again, each record given once
            self.ident, self.last_off, resync = ids, 0, True
        c = self._commit(self.dir)
        if c is None or c[2] & 1:
            return 0
        upto, eof = c[4], c[5]
        if not resync and upto <= self.last_seq:
            return 0
        n = 0
        try:
            with open(self.dir + '/events.gxd', 'rb') as f:
                size = os.fstat(f.fileno()).st_size
                if size == 0:
                    return 0
                with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                    end = min(eof, size)
                    pos = self.last_off
                    magic = struct.pack('<I', RECORD_MAGIC)
                    while True:
                        a = m.find(magic, pos, end)
                        if a < 0 or a + 64 > end:
                            break
                        h = _HEAD.unpack_from(m, a)
                        seq, crc, plen = h[5], h[14], h[15]
                        if seq > upto:
                            break
                        if a + 64 + plen > end:
                            break
                        payload = m[a + 64:a + 64 + plen]
                        if zlib.crc32(payload) != crc:
                            pos = a + 1        # not a record head (a stray match): look further
                            continue
                        key = (crc, h[13], h[3], h[4])
                        pos = a + 64 + plen
                        self.last_off = pos
                        self.last_seq = seq
                        if resync and key in self.seen:
                            continue
                        self.seen.add(key)
                        fn(h[2], payload)
                        n += 1
        except (OSError, ValueError):
            return n
        return n


# ----------------------------------------------------------- #
# The cockpit's data
# ----------------------------------------------------------- #


def runner_time_stop_min(a: Account) -> float:
    d = broker_own_dir(a.root, a.api)
    for f in (f"{d}/trade_settings_{a.mode}.json", f"{d}/trade_settings.json"):
        if not os.path.exists(f):
            continue
        j = read_json(f)
        if isinstance(j, dict) and is_num(j.get('runner_time_stop_min')):
            return float(j['runner_time_stop_min'])
    return 60.0


class Cockpit:
    def __init__(self, main_root: str, var_root: str = '', core: str = ''):
        self.main_root = main_root
        self.var_root = var_root
        self.core_name = core
        self.day = ''
        self.accounts: list[AccountJournal] = []
        self.scorer = ScorerFiles()
        self.runners: dict[str, Runner] = {}
        self.runner_db = DayReader()
        self.runner_day = ''
        self.runner_source = 'none'
        self.gainers = self.hot = None
        self.gainers_db = self.hot_db = False
        self.snap_mtimes: dict[str, int] = {}
        self.runners_file_mtime = -1
        self.core: CoreInfo | None = None
        self.only = ''
        self.quote_cache: dict[str, QuoteSeries] = {}

    def mine(self, account: str) -> bool:
        if self.only:
            return account == self.only
        return any(a.account.name == account for a in self.accounts)

    def shown(self) -> list[AccountJournal]:
        return [a for a in self.accounts if not self.only or a.account.name == self.only]

    def var(self) -> str:
        return self.var_root or default_var_root(self.main_root)

    def day_for(self, a: Account) -> str:
        if a.side != 'night':
            return self.day
        for d in trader_days(a.root, a.api, a.mode, a.side):
            if d <= self.day:
                return d
        return self.day

    def set_core(self, name: str) -> None:
        self.core_name = name
        self.core = find_core(self.main_root, name)
        self.accounts = [AccountJournal(a) for a in find_accounts(self.main_root)
                         if (not a.core if self.core.production else a.core == self.core.name)]

    def open(self, d: str) -> None:
        if self.core is None:
            self.set_core(self.core_name)
        self.day = d
        for a in self.accounts:
            a.open(self.day_for(a.account))
        self.runners = {}
        self.gainers = self.hot = None
        self.gainers_db = self.hot_db = False
        self.snap_mtimes = {}
        self.runner_db.close()
        self.runner_day = ''
        self.runners_file_mtime = -1
        self.poll_runners()
        self.scorer.load(self.var(), self.day, default_db_root(self.main_root))

    def poll(self) -> bool:
        changed = False
        for a in self.accounts:
            want = self.day_for(a.account)
            if want != a.src.day:
                a.open(want)
                changed = True
            elif a.poll():
                changed = True
        if self.poll_runners():
            changed = True
        if self.scorer.load(self.var(), self.day, default_db_root(self.main_root)):
            changed = True
        return changed

    def poll_runners(self) -> bool:
        changed = False
        is_today = self.day == today()
        if self.runner_day != self.day:
            self.runner_day = self.day
            if self.runner_db.open(self.var() + '/osa_monitor/realtime', self.day,
                                   default_db_root(self.main_root) + '/realtime'):
                self.runner_source = 'object database'
        if self.runner_db.is_open():
            def on(kind, payload):
                nonlocal changed
                if kind not in (KIND_RUNNERS, KIND_SCAN_GAINERS, KIND_HOT_STATE, KIND_HOT_DELTA):
                    return
                try:
                    j = parse_json(payload.decode('utf-8'))
                except UnicodeDecodeError:
                    return
                if j is None:
                    return
                if kind == KIND_RUNNERS:
                    merge_runners(j, self.runners, True)
                    changed = True
                elif kind == KIND_SCAN_GAINERS:
                    self.gainers, self.gainers_db, changed = j, True, True
                elif kind == KIND_HOT_DELTA:            # 12/09: only what changed, on the last whole copy
                    nxt = hot_apply(self.hot, j) if self.hot_db else None
                    if nxt is not None:
                        self.hot, changed = nxt, True
                else:
                    self.hot, self.hot_db, changed = j, True, True
            self.runner_db.poll(on)
            if is_today:
                if not self.gainers_db and self._read_snap(self.main_root + '/screeners/sip/gainers/alpaca_gainers.json', 'gainers'):
                    changed = True
                if not self.hot_db and self._read_snap(self.main_root + '/news/hot/hot_list.json', 'hot'):
                    changed = True
            return changed
        if is_today:
            if self._read_snap(self.main_root + '/screeners/sip/gainers/alpaca_gainers.json', 'gainers'):
                changed = True
            if self._read_snap(self.main_root + '/news/hot/hot_list.json', 'hot'):
                changed = True
        if not is_today:
            return False
        path = self.main_root + '/news/hot/runners.json'
        try:
            m = int(os.stat(path).st_mtime)
        except OSError:
            m = -1
        if m == self.runners_file_mtime:
            return changed
        self.runners_file_mtime = m
        j = read_json(path)
        if j is not None:
            merge_runners(j, self.runners, True)
            self.runner_source = 'runners.json'
            return True
        return changed

    def _read_snap(self, path: str, attr: str) -> bool:
        try:
            m = int(os.stat(path).st_mtime)
        except OSError:
            m = -1
        if path in self.snap_mtimes and self.snap_mtimes[path] == m:
            return False
        self.snap_mtimes[path] = m
        setattr(self, attr, read_json(path))
        return True

    def all_trades(self) -> list[JournalTrade]:
        """Newest first"""
        out = []
        for a in self.shown():
            out += a.all()
        stable_sort(out, lambda x, y: x.day > y.day if x.day != y.day else x.opened > y.opened)
        return out

    def now(self) -> int:
        return now_seconds() if self.day == today() else DAY_END


# ----------------------------------------------------------- #
# Rows (shared by the window and --dump): [(cells, colour)]; colour is a palette name
# ----------------------------------------------------------- #


def _level(lane: Lane, k: str) -> float:
    return lane.levels.get(k, 0.0)


def _model_of(t: JournalTrade) -> str:
    return t.book + (' · ' + t.session if t.session else '')


def position_rows(c: Cockpit) -> list:
    r = []
    for a in c.shown():
        now = now_seconds() + 86400 if a.account.side == 'night' and a.src.day != today() else c.now()
        for t in a.today:
            if t.held <= 0:
                continue
            lane = None
            for ln in a.day.lanes:
                if ln.ticker == t.ticker:
                    lane = ln
            cost = t.held * t.avg_buy
            exits = ''
            if lane:
                for o in lane.orders:
                    if o.side != 'SELL' or not o.working():
                        continue
                    exits += (', ' if exits else '') + o.leg + ' ' + '%.0f' % o.quantity + ' @ ' + \
                        price(o.limit_price if o.limit_price > 0 else o.stop_price)
            if lane and lane.model == 'runner_hod' and t.opened >= 0:
                limit = runner_time_stop_min(a.account)
                if limit > 0:
                    left = t.opened + int(limit * 60) - now
                    exits = (f"time stop in {int(left / 60)}m" if left > 0 else 'time stop due') + \
                        ('; ' + exits if exits else '')
            r.append(([a.account.name, t.ticker, _model_of(t), '%.0f' % t.held, price(t.avg_buy), price(t.last),
                       money(t.open_pnl, True) if t.last > 0 else '-',
                       pct(t.open_pnl / cost) if t.last > 0 and cost > 0 else '-',
                       price(_level(lane, 'Stop_Exit')) if lane else '-',
                       price(_level(lane, 'Sell_Target_1')) if lane else '-',
                       exits or 'none working', held_for(t.opened, now)], 'up' if t.open_pnl >= 0 else 'down'))
    return r


def doing(lane: Lane) -> tuple[str, str]:
    """(state, what the trader is doing with the ticker right now)"""
    state = lane.state()
    if state == 'Working':
        for o in lane.orders:
            if o.side == 'BUY' and o.working():
                s = 'buy working: %s %.0f @ %s' % (o.leg, o.quantity, price(o.limit_price))
                if _level(lane, 'Stop_Exit') > 0:
                    s += ', stop ' + price(_level(lane, 'Stop_Exit'))
                if _level(lane, 'Sell_Target_1') > 0:
                    s += ', T1 ' + price(_level(lane, 'Sell_Target_1'))
                return state, s
    if state in ('Held', 'Exiting'):
        s = 'holding %.0f @ %s' % (lane.held(), price(lane.avg_buy()))
        if lane.last_price > 0:
            s += ', last ' + price(lane.last_price) + ' (' + money(lane.unrealized(), True) + ')'
        s += ', exits working' if state == 'Exiting' else ', no exit working'
        return state, s
    if state == 'Candidate':
        s = 'watching'
        if _level(lane, 'Buy_Start') > 0:
            s += ': buy at ' + price(_level(lane, 'Buy_Start'))
        if _level(lane, 'Stop_Exit') > 0:
            s += ', stop ' + price(_level(lane, 'Stop_Exit'))
        if _level(lane, 'Sell_Target_1') > 0:
            s += ', T1 ' + price(_level(lane, 'Sell_Target_1'))
        if lane.entry_state:
            s += ' (' + lane.entry_state + ')'
        return state, s
    if state == 'Refused' and not lane.last_refusal and lane.marks:
        return state, lane.marks[-1][2]
    if state == 'Refused':
        return state, 'refused: ' + lane.last_refusal + (f" ({lane.refusals}x)" if lane.refusals > 1 else '')
    if state == 'Cancelled':
        for o in reversed(lane.orders):
            if o.side == 'BUY':
                return state, 'buy ' + o.status + (': ' + o.cancel_reason if o.cancel_reason else '')
    if state == 'Closed':
        return state, 'closed: ' + money(lane.realized(), True) + ' (' + lane.exits() + ')'
    return state, state


STATE_COLOURS = {'Held': 'up', 'Exiting': 'sell', 'Working': 'accent', 'Closed': 'text2', 'Candidate': 'warn'}


def doing_rows(c: Cockpit) -> list:
    items = []
    for a in c.shown():
        for lane in a.day.lanes:
            state, what = doing(lane)
            when = lane.last_secs - 86400 if a.src.day < c.day else lane.last_secs
            items.append((when, [a.account.name, lane.ticker, state, clock(lane.last_secs), what],
                          STATE_COLOURS.get(state, 'muted')))

    def rank(s):
        return 0 if s in ('Held', 'Exiting') else 1 if s == 'Working' else 2 if s == 'Candidate' else 3 if s == 'Refused' else 4
    stable_sort(items, lambda x, y: rank(x[1][2]) < rank(y[1][2]) if rank(x[1][2]) != rank(y[1][2]) else x[0] > y[0])
    return [(i[1], i[2]) for i in items]


def runner_rows(c: Cockpit) -> list:
    lst = [c.runners[k] for k in sorted(c.runners)]
    cxx_sort(lst, lambda x, y: x.current if x.current != y.current else x.gain_pct > y.gain_pct)
    r = []
    for x in lst:
        inn = why_not = ''
        for a in c.shown():
            for lane in a.day.lanes:
                if lane.ticker != x.ticker:
                    continue
                _, what = doing(lane)
                if lane.bought() > 0:
                    inn += (', ' if inn else '') + a.account.name + (' (holding)' if lane.held() > 0 else ' (closed)')
                else:
                    why_not += ('; ' if why_not else '') + a.account.name + ': ' + what
        r.append(([x.ticker, 'listed now' if x.current else 'earlier', str(x.score), '%+.1f%%' % x.gain_pct,
                   price(x.last), '%.1f%%' % x.upside_pct, 'yes: ' + inn if inn else 'NO',
                   '' if inn else (why_not or 'no trader looked at it'), x.reasons,
                   x.news_rating + (': ' + x.news_title if x.news_title else ''),
                   bsub(x.first_seen, 11, 5) + 'Z' if len(x.first_seen.encode()) > 16 else x.first_seen],
                  'down' if not inn else 'up'))
    return r


def trader_saw(c: Cockpit, ticker: str) -> str:
    out = ''
    for a in c.shown():
        for lane in a.day.lanes:
            if lane.ticker != ticker:
                continue
            _, what = doing(lane)
            out += ('; ' if out else '') + a.account.name + ': ' + what
    return out


def gainer_rows(c: Cockpit) -> list:
    g = c.gainers
    if not isinstance(g, dict) or not isinstance(g.get('rows'), list):
        return []
    rows = list(g['rows'])
    stable_sort(rows, lambda x, y: jbool(x, 'Passed', False) and not jbool(y, 'Passed', False))
    r = []
    for x in rows:
        t = jstr(x, 'Ticker')
        saw = trader_saw(c, t)
        passed = jbool(x, 'Passed', False)
        sp = x.get('Spread_Pct') if isinstance(x, dict) else None
        r.append(([t, '%+.1f%%' % (jnum(x, 'Change') * 100), price(jnum(x, 'Price')), money(jnum(x, 'Dollar_Volume')),
                   '%.2f%%' % sp if is_num(sp) else '-', jstr(x, 'Exchange'), 'yes' if passed else 'under $ volume',
                   saw or 'not on our list', jstr(x, 'Company')],
                  'muted' if not passed else 'warn' if not saw else 'up' if 'holding' in saw else 'text'))
    return r


def hot_rows(c: Cockpit) -> list:
    h = c.hot
    if not isinstance(h, dict) or not isinstance(h.get('items'), list):
        return []
    items = list(h['items'])
    stable_sort(items, lambda x, y: jstr(x, 'published') > jstr(y, 'published'))
    r = []
    for x in items:
        t = jstr(x, 'symbol')
        saw = trader_saw(c, t)
        verdict = ''
        if isinstance(x, dict) and isinstance(x.get('check'), dict):
            verdict = jstr(x['check'], 'verdict') + ' ' + jstr(x['check'], 'rating_after')
        pub = jstr(x, 'published')
        rating = jstr(x, 'rating')
        r.append(([bsub(pub, 11, 5) + 'Z' if len(pub.encode()) >= 16 else pub, t, rating, jstr(x, 'score'),
                   jstr(x, 'rule'), verdict, price(jnum(x, 'price')), saw or '-', jstr(x, 'title')],
                  'up' if rating in ('explode', 'up_lot') else 'down' if rating in ('dumped', 'down_lot') else 'text2'))
    return r


def type_of(t: JournalTrade) -> str:
    return t.entry_type or 'unknown'


def trade_colour(t: JournalTrade) -> str:
    if t.result == 'Open':
        return 'accent'
    return 'up' if t.net >= 0 else 'down'


def trade_rows(trades: list) -> list:
    return [([t.day, t.account, t.ticker, type_of(t), _model_of(t), t.result, money(t.net + t.open_pnl, True),
              pct((t.net + t.open_pnl) / t.cost) if t.has_pct else '-', '%.0f' % t.shares, price(t.avg_buy),
              price(t.avg_sell), t.exits, t.cause, clock(t.opened), clock(t.closed)], trade_colour(t)) for t in trades]


def _last_days(days: dict) -> str:
    last = ''
    for d in sorted(days, reverse=True)[:6]:
        last = d[5:] + ' ' + money(days[d], True) + (',  ' + last if last else '')
    return last


def model_rows(c: Cockpit, trades: list) -> list:
    models: dict[str, Stats] = {}
    accounts: dict[str, Stats] = {}
    model_account: dict[str, str] = {}
    for t in trades:
        models.setdefault(t.model, Stats()).add(t, c.day)
        model_account[t.model] = t.account
        accounts.setdefault(t.account, Stats()).add(t, c.day)
    r = []

    def add(name, acct, s: Stats, total):
        r.append(([name, acct, str(s.trades), str(s.wins), str(s.losses), str(s.open),
                   '%.0f%%' % (100 * s.win_rate()) if s.closed else '-', money(s.net, True), money(s.today, True),
                   money(s.avg_win(), True) if s.wins else '-', money(s.avg_loss(), True) if s.losses else '-',
                   s.best_ticker + ' ' + money(s.best, True) if s.best_ticker else '-',
                   s.worst_ticker + ' ' + money(s.worst, True) if s.worst_ticker else '-',
                   s.first_day[5:] + ' .. ' + s.last_day[5:] if s.first_day else '-'],
                  'text' if total else 'up' if s.net >= 0 else 'down'))
    for acct in sorted(accounts):
        add(acct + ' · ALL', acct, accounts[acct], True)
        for m in sorted(models):
            if model_account[m] == acct:
                add('    ' + bsub(m, len(acct.encode()) + 3), acct, models[m], False)
    return r


def model_day_rows(c: Cockpit, trades: list) -> list:
    by: dict[str, dict[str, float]] = {}
    for t in trades:
        days = by.setdefault(t.model, {})
        days[t.day] = days.get(t.day, 0.0) + t.net + (t.open_pnl if t.day == c.day else 0)
    items = []
    for m in sorted(by):
        days = by[m]
        green = red = 0
        net = 0.0
        for d in sorted(days):
            net += days[d]
            if days[d] > 0:
                green += 1
            elif days[d] < 0:
                red += 1
        items.append((net, [m, str(len(days)), str(green), str(red), money(net, True),
                            money(days[c.day], True) if c.day in days else '-',
                            'net positive' if net > 0 else 'net negative', _last_days(days)]))
    stable_sort(items, lambda x, y: x[0] > y[0])
    return [(i[1], 'up' if i[0] > 0 else 'down') for i in items]


def entry_type_rows(c: Cockpit, trades: list) -> list:
    by: dict[str, dict[str, list]] = {}
    for t in trades:
        g = by.setdefault(t.account, {}).setdefault(type_of(t), [Stats(), {}])
        g[0].add(t, c.day)
        g[1][t.day] = g[1].get(t.day, 0.0) + t.net + (t.open_pnl if t.day == c.day else 0)
    r = []
    for acct in sorted(by):
        lst = [(k, by[acct][k]) for k in sorted(by[acct])]
        stable_sort(lst, lambda x, y: x[1][0].net > y[1][0].net)
        for name, (s, days) in lst:
            green = sum(1 for v in days.values() if v > 0)
            r.append(([acct, name, str(s.trades), str(s.wins), str(s.losses), str(s.open),
                       '%.0f%%' % (100 * s.win_rate()) if s.closed else '-', money(s.today, True), money(s.net, True),
                       money(s.net / s.closed, True) if s.closed else '-', f"{green} of {len(days)}", _last_days(days)],
                      'up' if s.net > 0 else 'down' if s.net < 0 else 'text2'))
    return r


def winner_loser_rows(trades: list) -> list:
    closed = [t for t in trades if t.result != 'Open']
    cxx_sort(closed, lambda x, y: x.net > y.net)
    r = []

    def add(t):
        r.append((['WINNER' if t.result == 'Win' else 'LOSER', t.day, t.account, t.ticker, _model_of(t),
                   money(t.net, True), pct(t.net_pct) if t.has_pct else '-', t.cause], trade_colour(t)))
    for t in closed[:25]:
        if t.net <= 0:
            break
        add(t)
    i = len(closed)
    while i > 0 and len(closed) - i < 25:
        if closed[i - 1].net <= 0:
            add(closed[i - 1])
        i -= 1
    return r


def missed_rows(c: Cockpit) -> list:
    r = []
    if not isinstance(c.scorer.missed_all, list):
        return r
    for p in c.scorer.missed_all:
        why = ''
        reasons = p.get('reasons') if isinstance(p, dict) else None
        if isinstance(reasons, list):
            for x in reasons:
                if not c.mine(jstr(x, 'account')):
                    continue
                why += ('; ' if why else '') + jstr(x, 'account') + ': ' + jstr(x, 'reason')
        if not why:
            why = 'this core did not refuse it: ' + jstr(p, 'list_why')
        outcome = jstr(p, 'list_outcome')
        dollars = jnum(p, 'list_net_dollars')
        np_ = p.get('list_net_pct') if isinstance(p, dict) else None
        r.append(([jstr(p, 'day'), jstr(p, 'session'), jstr(p, 'rank'), jstr(p, 'ticker'), outcome,
                   pct(np_) if is_num(np_) else '-', money(dollars, True) if dollars != 0 else '-', why],
                  'down' if outcome.startswith('Win') else 'up' if outcome.startswith('Loss') else 'text2'))
    return r


def scorecard_rows(c: Cockpit) -> list:
    whole = c.scorer.scorecard
    if not isinstance(whole, dict):
        return []
    group = 'production' if c.core.production else c.core.name
    groups = whole.get('groups')
    card = groups[group] if isinstance(groups, dict) and group in groups else None
    if not isinstance(card, dict) or 'rules' not in card:
        return []
    today_rules = {}
    days = card.get('days')
    if isinstance(days, dict) and c.day in days and isinstance(days[c.day], list):
        for x in days[c.day]:
            today_rules[jstr(x, 'rule')] = x
    r = []
    for x in card['rules'] if isinstance(card['rules'], list) else []:
        misses = ''
        for m in x.get('biggest_misses') or []:
            if len(misses.encode()) > 120:
                break
            misses += (', ' if misses else '') + jstr(m, 'ticker') + ' ' + jstr(m, 'day')[5:] + ' ' + \
                pct_points(m.get('max_up_pct') if isinstance(m, dict) else None)
        t = today_rules.get(jstr(x, 'rule'))
        cost, saved = int(jnum(x, 'cost')), int(jnum(x, 'saved'))
        rp = x.get('right_pct')
        r.append(([jstr(x, 'label'), 'capacity' if jbool(x, 'capacity', False) else 'quality',
                   '%.0f' % jnum(x, 'refusals'), '%.0f' % saved, '%.0f' % cost, '%.0f' % jnum(x, 'flat'),
                   '%.0f%%' % rp if is_num(rp) else '-', pct_points(x.get('avg_max_up_pct')),
                   pct_points(x.get('avg_last_pct')),
                   ('%.0f / %.0f / %.0f' % (jnum(t, 'refusals'), jnum(t, 'saved'), jnum(t, 'cost')))
                   if isinstance(t, dict) else '-', misses],
                  'down' if cost > saved else 'up' if saved > cost else 'text2'))
    return r


def refusal_rows(c: Cockpit) -> list:
    d = c.scorer.refusals_today
    if not isinstance(d, dict) or not isinstance(d.get('refusals'), list):
        return []
    lst = list(d['refusals'])
    cxx_sort(lst, lambda x, y: jstr(x, 'time') > jstr(y, 'time'))
    r = []
    for x in lst:
        if not c.mine(jstr(x, 'account')):
            continue
        f = x.get('follow') if isinstance(x, dict) else None
        scored = isinstance(f, dict) and jbool(f, 'scored', False)
        verdict = jstr(f, 'verdict') if scored else jstr(f, 'why')
        tm = jstr(x, 'time')
        r.append(([bsub(tm, 11, 5) if len(tm.encode()) > 16 else tm, jstr(x, 'account'), jstr(x, 'ticker'),
                   jstr(x, 'rule_label'), str(int(jnum(x, 'times'))),
                   price(jnum(f, 'ref_price')) if scored else '-',
                   pct_points(f.get('max_up_pct')) if scored else '-',
                   pct_points(f.get('max_down_pct')) if scored else '-',
                   pct_points(f.get('last_pct')) if scored else '-', jstr(f, 'result') if scored else '-',
                   'COST (blocked a winner)' if verdict == 'cost' else 'saved' if verdict == 'saved' else verdict,
                   jstr(x, 'reason')],
                  'down' if verdict == 'cost' else 'up' if verdict == 'saved' else 'text2'))
    return r


def working_rows(c: Cockpit) -> list:
    r = []
    now = c.now()
    for a in c.shown():
        for lane in a.day.lanes:
            for o in lane.orders:
                if not o.working():
                    continue
                r.append(([a.account.name, lane.ticker, o.leg, o.side, o.order_type, '%.0f' % o.quantity,
                           price(o.limit_price if o.limit_price > 0 else o.stop_price), o.purpose, o.status,
                           clock(o.placed_secs), held_for(o.placed_secs, now),
                           'cancel requested: ' + o.cancel_reason if o.cancel_reason else ''],
                          'accent' if o.side == 'BUY' else 'sell'))
    return r


def fill_rows(c: Cockpit) -> list:
    items = []
    for a in c.shown():
        def add_day(day, d: TraderDay, trades):
            for lane in d.lanes:
                model, typ = '', lane.entry_type or 'unknown'
                for t in trades:
                    if t.ticker == lane.ticker:
                        model = _model_of(t)
                for o in lane.orders:
                    if o.filled_qty <= 0:
                        continue
                    what = ('entry ' + o.leg if o.side == 'BUY' else 'flatten' if o.purpose == 'flatten'
                            else 'target T' + o.leg[1:-1] if o.leg.endswith('t') else 'stop / exit ' + o.leg)
                    value = o.filled_qty * o.filled_price
                    at = o.filled_secs if o.filled_secs >= 0 else o.last_secs
                    pnl = ''
                    if o.side == 'SELL' and lane.avg_buy() > 0:
                        pnl = money(o.filled_qty * (o.filled_price - lane.avg_buy()), True)
                    items.append((day, at, [day, clock(at), a.account.name, lane.ticker, o.side, '%.0f' % o.filled_qty,
                                            price(o.filled_price), money(value), what, pnl, typ, model,
                                            o.order_type + ('' if o.status == 'FILLED' else f" ({o.status})")],
                                  'accent' if o.side == 'BUY' else 'up' if not pnl or pnl[0] == '+' else 'down'))
        for day in sorted(a.past):
            add_day(day, a.past[day], a.history.get(day, []))
        add_day(a.src.day, a.day, a.today)
    stable_sort(items, lambda x, y: x[0] > y[0] if x[0] != y[0] else x[1] > y[1])
    return [(i[2], i[3]) for i in items]


FEED_SKIP = ('cycle_ok', 'cash', 'goal', 'night_quote', 'depth_sample', 'depth_wall')


def feed_rows(c: Cockpit, limit: int = FEED_LIMIT) -> list:
    items = []
    for a in c.shown():
        for e in a.src.events:
            ev, d = e.event, e.data
            if ev in FEED_SKIP:
                continue
            if ev == 'status' and jstr(d, 'status') not in ('FILLED', 'CANCELLED', 'REJECTED'):
                continue
            detail, ticker = '', e.ticker
            if ev == 'placed' and 'intent' in d:
                it = d['intent']
                ticker = jstr(it, 'ticker')
                detail = (jstr(it, 'side') + ' ' + jstr(it, 'quantity') + ' ' + jstr(it, 'order_type') + ' @ ' +
                          price(jnum(it, 'limit_price') if jnum(it, 'limit_price') > 0 else jnum(it, 'stop_price')) +
                          ' (' + jstr(it, 'purpose') + ' ' + jstr(it, 'leg') + ')')
            elif ev == 'status':
                detail = jstr(d, 'status') + ' ' + jstr(d, 'filled_qty') + ' @ ' + price(jnum(d, 'filled_price'))
            elif jstr(d, 'reason'):
                detail = jstr(d, 'reason')
            elif ev == 'reject':
                detail = jstr(d, 'code')
            elif ev == 'flattened' and 'sold' in d:
                detail = jdump(d['sold'])
            elif jstr(d, 'mode'):
                detail = jstr(d, 'mode') + (' (' + jstr(d, 'model') + ')' if jstr(d, 'model') else '')
            elif jstr(d, 'title'):
                detail = jstr(d, 'rating') + ': ' + jstr(d, 'title')
            col = ('muted' if ev in ('refused', 'reject') else 'accent' if ev == 'placed'
                   else ('up' if jstr(d, 'status') == 'FILLED' else 'muted') if ev == 'status' else 'text2')
            when = e.secs - 86400 if a.src.day < c.day else e.secs
            items.append((when, [clock(e.secs), a.account.name, ev, ticker, detail], col))
    stable_sort(items, lambda x, y: x[0] > y[0])
    return [(i[1], i[2]) for i in items[:limit]]


def day_rows(trades: list) -> list:
    by: dict[tuple, Stats] = {}
    for t in trades:
        by.setdefault((t.day, t.account), Stats()).add(t, '')
    cumulative: dict[str, float] = {}
    rows = []
    for key in sorted(by):
        s = by[key]
        cumulative[key[1]] = cumulative.get(key[1], 0.0) + s.net
        rows.append(([key[0], key[1], str(s.trades), str(s.wins), str(s.losses),
                      '%.0f%%' % (100 * s.win_rate()) if s.closed else '-', money(s.net, True),
                      money(cumulative[key[1]], True)], 'up' if s.net >= 0 else 'down'))
    return rows[::-1]


# (title, dump headings, window columns [(heading, width; < 0 = right aligned)], rows(c, trades))
PAGES = [
    ('Buys & sells', ['Day', 'Time', 'Account', 'Ticker', 'Side', 'Shares', 'Price', 'Value', 'What', 'P&L',
                      'Entry type', 'Model', 'Order'],
     [('Day', 86), ('Time', 52), ('Account', 110), ('Ticker', 64), ('Side', 50), ('Shares', -64), ('Price', -70),
      ('Value', -90), ('What', 110), ('P&L', -86), ('Entry type', 110), ('Model', 170), ('Order', 130)],
     lambda c, all_: fill_rows(c)),
    ('Gainers now', ['Ticker', 'Change', 'Price', '$ volume', 'Spread', 'Exch', 'Passed', 'Our trader', 'Company'],
     [('Ticker', 64), ('Change', -70), ('Price', -70), ('$ volume', -100), ('Spread', -60), ('Exch', 64),
      ('Passed', 110), ('Our trader', 520), ('Company', 300)], lambda c, all_: gainer_rows(c)),
    ('Hot news', ['News', 'Ticker', 'Rating', 'Score', 'Rule', 'Check', 'Price', 'Our trader', 'Title'],
     [('News', 56), ('Ticker', 64), ('Rating', 80), ('Score', -50), ('Rule', 90), ('Check', 150), ('Price', -64),
      ('Our trader', 420), ('Title', 600)], lambda c, all_: hot_rows(c)),
    ('Runners', ['Ticker', 'Listed', 'Score', 'Gain', 'Last', 'Upside', 'In it?', 'Why not', 'Reasons', 'News',
                 'First'],
     [('Ticker', 64), ('Listed', 80), ('Score', -50), ('Gain', -70), ('Last', -64), ('Upside', -64), ('In it?', 180),
      ('Why not', 320), ('Runner reasons', 260), ('News', 400), ('First', 56)], lambda c, all_: runner_rows(c)),
    ('Round trips', ['Day', 'Account', 'Ticker', 'Entry type', 'Model', 'Result', 'Net', 'Net %', 'Shares', 'Avg buy',
                     'Avg sell', 'Exits', 'Cause', 'Opened', 'Closed'],
     [('Day', 86), ('Account', 110), ('Ticker', 64), ('Entry type', 110), ('Model', 150), ('Result', 56),
      ('Net', -86), ('Net %', -66), ('Shares', -60), ('Avg buy', -70), ('Avg sell', -70), ('Exits', 110),
      ('Cause', 420), ('Opened', 56), ('Closed', 56)], lambda c, all_: trade_rows(all_)),
    ('Entry types', ['Account', 'Entry type', 'Trades', 'Wins', 'Losses', 'Open', 'Win rate', 'Today', 'Net',
                     'Per trade', 'Green days', 'Last days'],
     [('Account', 110), ('Entry type', 130), ('Trades', -56), ('Wins', -50), ('Losses', -56), ('Open', -46),
      ('Win rate', -66), ('Today', -90), ('Net to date', -100), ('Per trade', -86), ('Green days', 90),
      ('Last days (oldest first)', 600)], lambda c, all_: entry_type_rows(c, all_)),
    ('Models', ['Model', 'Account', 'Trades', 'Wins', 'Losses', 'Open', 'Win rate', 'Net', 'Today', 'Avg win',
                'Avg loss', 'Best', 'Worst', 'Days'],
     [('Model', 270), ('Account', 110), ('Trades', -56), ('Wins', -50), ('Losses', -56), ('Open', -46),
      ('Win rate', -66), ('Net to date', -100), ('Today', -90), ('Avg win', -80), ('Avg loss', -80), ('Best', 150),
      ('Worst', 150), ('Days', 110)], lambda c, all_: model_rows(c, all_)),
    ('Model days', ['Model', 'Days', 'Green', 'Red', 'Net', 'Today', 'To date', 'Last days'],
     [('Model', 300), ('Days', -46), ('Green', -50), ('Red', -44), ('Net to date', -100), ('Today', -90),
      ('To date', 100), ('Last days (oldest first)', 700)], lambda c, all_: model_day_rows(c, all_)),
    ('Winners & losers', ['', 'Day', 'Account', 'Ticker', 'Model', 'Net', 'Net %', 'Cause'],
     [('', 76), ('Day', 86), ('Account', 110), ('Ticker', 64), ('Model', 150), ('Net', -86), ('Net %', -66),
      ('Cause', 600)], lambda c, all_: winner_loser_rows(all_)),
    ('Missed picks', ['Day', 'Session', 'Rank', 'Ticker', 'Outcome', '%', '$', 'Why'],
     [('Day', 86), ('Session', 90), ('Rank', -44), ('Ticker', 64), ('List outcome', 110), ('List %', -66),
      ('List $', -80), ('Why we missed it', 900)], lambda c, all_: missed_rows(c)),
    ('Rule scorecard', ['Rule', 'Kind', 'Refused', 'Saved', 'Cost', 'Flat', 'Right', 'Avg best', 'Avg last',
                        'Today r/s/c', 'Misses'],
     [('Rule', 250), ('Kind', 70), ('Refused', -60), ('Saved', -56), ('Cost', -50), ('Flat', -46), ('Right', -56),
      ('Avg best after', -100), ('Avg last', -76), ('Today r/s/c', 96), ('Biggest misses (best move after)', 500)],
     lambda c, all_: scorecard_rows(c)),
    ('Refusals today', ['Time', 'Account', 'Ticker', 'Rule', 'x', 'Price', 'Best', 'Worst', 'Last', 'Trade',
                        'Verdict', 'Reason'],
     [('Time', 52), ('Account', 110), ('Ticker', 64), ('Rule', 220), ('x', -34), ('Price', -64), ('Best after', -76),
      ('Worst after', -80), ('Last', -64), ('Trade', 56), ('Verdict', 160), ('Reason', 500)],
     lambda c, all_: refusal_rows(c)),
    ('Event feed', ['Time', 'Account', 'Event', 'Ticker', 'Detail'],
     [('Time', 56), ('Account', 110), ('Event', 110), ('Ticker', 64), ('Detail', 900)], lambda c, all_: feed_rows(c)),
    ('Days', ['Day', 'Account', 'Trades', 'Wins', 'Losses', 'Win rate', 'Net', 'Cumulative'],
     [('Day', 86), ('Account', 120), ('Trades', -56), ('Wins', -50), ('Losses', -56), ('Win rate', -66),
      ('Net', -100), ('Cumulative', -100)], lambda c, all_: day_rows(all_)),
]

POSITION_COLUMNS = [('Account', 110), ('Ticker', 64), ('Model', 150), ('Shares', -60), ('Avg buy', -70),
                    ('Last', -70), ('Open P&L', -90), ('Open %', -70), ('Stop', -60), ('T1', -60),
                    ('Exit orders', 200), ('Held', -60)]
DOING_COLUMNS = [('Account', 110), ('Ticker', 64), ('State', 76), ('At', 52), ('What', 600)]
WORKING_COLUMNS = [('Account', 110), ('Ticker', 64), ('Leg', 44), ('Side', 46), ('Type', 84), ('Qty', -56),
                   ('Price', -66), ('Purpose', 64), ('Status', 84), ('Placed', 56), ('Age', -56), ('Note', 260)]


# ----------------------------------------------------------- #
# The header: are we making money, the cards, the clock line, the stale-list alarm
# ----------------------------------------------------------- #


def refresh_line(c: Cockpit, drawn: int) -> str:
    out = 'Ledgers:  '
    for a in c.accounts:
        t = file_time(a.src.tail.path)
        if t:
            out += a.account.name + ' ' + when_ago(t) + '   '
    out += '\nSIP quotes ' + when_ago(file_time(quote_file(c.main_root, today()))) + '   '
    out += 'runners ' + when_ago(file_time(c.main_root + '/news/hot/runners.json')) + '   '
    beat = c.runner_db.heartbeat() if c.runner_db.is_open() else 0
    out += 'news DB ' + when_ago(int(beat / 1000000)) + '   '
    out += 'scorer ' + when_ago(file_time(scorer_dir(c.var(), default_db_root(c.main_root)) + '/scorecard.json')) + '   '
    out += 'window ' + when_ago(drawn)
    return out


def list_alarm(c: Cockpit) -> str:
    path = c.var() + '/osa_monitor/list_alarm.json'
    t = file_time(path)
    if not t or time.time() - t > 15 * 60:
        return ''
    j = read_json(path)
    if not isinstance(j, dict) or jbool(j, 'ok', True) or not isinstance(j.get('warnings'), list):
        return ''
    out = '  ⚠ LISTS STALE: '
    for i, w in enumerate(j['warnings']):
        if isinstance(w, str):
            out += ('; ' if i else '') + w
    return out + '  (' + bsub(jstr(j, 'time'), 11, 5) + ')'


def money_panel(c: Cockpit) -> dict:
    """The question the cockpit answers first: are we making money with real money (a dev core: its own account)?"""
    monday = week_start(c.day)
    prod = c.core.production
    tday = week = to_date = 0.0
    wins = losses = held = 0
    any_live = False
    for a in c.accounts:
        if prod and not a.account.live:
            continue
        if a.src.file_exists() or a.history:
            any_live = True
        for t in a.all():
            to_date += t.net
            if t.day >= monday:
                week += t.net
            if t.result == 'Win':
                wins += 1
            elif t.result == 'Loss':
                losses += 1
        tday += a.day.realized() + a.day.unrealized()
        to_date += a.day.unrealized()
        week += a.day.unrealized()
        held += a.day.held()
    what = 'LIVE' if prod else '(' + c.core.run_mode + ')'
    verdict = (('NOT TRADING LIVE YET' if prod else 'NO TRADES YET') if not any_live
               else 'YES: MAKING MONEY ' + what if to_date > 0 else 'NO: LOSING MONEY ' + what)
    title = ('ARE WE MAKING MONEY?  Live trading, real money' if prod
             else f"IS CORE {c.core.name} MAKING MONEY?  {c.core.run_mode} account, not real money")
    line = (f"today {money(tday, True)}   week {money(week, True)}   to date {money(to_date, True)}   "
            f"{wins}W {losses}L, {held} held" if any_live
            else 'No live ledger yet: the go-live rule is a model making money on paper first (right)' if prod
            else 'No trades by this core yet')
    by: dict[str, dict[str, float]] = {}
    for a in c.accounts:
        if a.account.live and prod:
            continue
        for t in a.all():
            days = by.setdefault(t.model, {})
            days[t.day] = days.get(t.day, 0.0) + t.net + (t.open_pnl if t.day == c.day else 0)
    models = []
    for m in sorted(by):
        net = tdy = 0.0
        green = 0
        for d in sorted(by[m]):
            v = by[m][d]
            net += v
            if v > 0:
                green += 1
            if d == c.day:
                tdy = v
        models.append((m, net, tdy, green, len(by[m])))
    cxx_sort(models, lambda p, q: p[1] > q[1])
    making = sum(1 for m in models if m[1] > 0)
    rows = [(money(net, True) + '   ' + m + '   ' + f"{green} of {days} days green" +
             (', today ' + money(tdy, True) if tdy != 0 else ''), 'up' if net > 0 else 'down')
            for m, net, tdy, green, days in models[:4]]
    return {'title': title, 'verdict': verdict,
            'verdict_colour': 'warn' if not any_live else 'up' if to_date > 0 else 'down',
            'line': line, 'line_colour': 'text' if any_live else 'text2',
            'models_title': f"{'Paper' if prod else 'Core'} models making money: {making} of {len(models)}  "
                            f"(net to date since {JOURNAL_FIRST_DAY[5:]}, best first)",
            'models': rows or [('No paper trades yet', 'muted')]}


def header_cards(c: Cockpit) -> list:
    """All accounts together, then a card per account: {title, value, value_colour, lines, frame, banner}"""
    in_hours = c.day == today() and DAY_START <= now_seconds() < DAY_END
    today_all = net_all = 0.0
    wins = losses = held = working = 0
    for a in c.accounts:
        for t in a.all():
            net_all += t.net
            if t.result == 'Win':
                wins += 1
            elif t.result == 'Loss':
                losses += 1
        today_all += a.day.realized() + a.day.unrealized()
        held += a.day.held()
        working += a.day.working()
    host = socket.gethostname().split('.')[0]
    quotes = file_age(quote_file(c.main_root, today()))
    clk = clock_text(now_seconds(), False) + ' ' + session_name(now_seconds()) if c.day == today() else c.day
    cards = [{'title': ('Production' if c.core.production else 'Core ' + c.core.name) + '  ' + clk,
              'value': money(today_all, True) + ' today', 'value_colour': 'up' if today_all >= 0 else 'down',
              'lines': [f"to date {money(net_all, True)} since {JOURNAL_FIRST_DAY[5:]}, {wins}W {losses}L" +
                        (' (%.0f%%)' % (100.0 * wins / (wins + losses)) if wins + losses else ''),
                        f"{held} held, {working} orders working",
                        f"node {host}, quotes " + ('none today' if quotes < 0 else age_text(quotes) + ' ago')],
              'frame': 'warn' if quotes > 300 and in_hours else 'border', 'banner': ''}]
    monday = week_start(c.day)
    for a in c.accounts:
        d = a.day
        realized, opn = d.realized(), d.unrealized()
        total = realized + opn
        to_date = week = 0.0
        aw = al = 0
        for t in a.all():
            to_date += t.net
            if t.day >= monday:
                week += t.net
            if t.result == 'Win':
                aw += 1
            elif t.result == 'Loss':
                al += 1
        frame = 'live' if a.account.live else 'border'
        age = a.last_cycle_age()
        if d.kill_secs >= 0:
            pulse, frame = 'KILLED ' + clock_text(d.kill_secs, False) + ': ' + d.kill_reason, 'down'
        elif not a.src.file_exists():
            pulse = 'no ledger today'
        elif age >= 0:
            pulse = 'trader cycle ' + age_text(age) + ' ago'
            if age > 300 and in_hours and a.account.side != 'night':
                pulse += ' (STALE)'
                frame = 'warn'
        else:
            pulse = 'no cycles yet'
        goal = ''
        if isinstance(d.goal, dict):
            goal = 'day target ' + money(jnum(d.goal, 'day_target')) + ', week goal ' + money(jnum(d.goal, 'target'))
        lines = ['closed ' + money(realized, True) + ', open ' + money(opn, True) + f", {d.held()} held",
                 'week ' + money(week, True) + ', to date ' + money(to_date, True) + f", {aw}W {al}L"]
        if a.account.live:
            if not a.src.file_exists():
                pulse = 'not trading: no live ledger today'
            cards.append({'title': '', 'value': money(total, True), 'value_colour': 'up' if total >= 0 else 'down',
                          'lines': lines + [goal or pulse, pulse if goal else ''], 'frame': 'live',
                          'banner': '● REAL MONEY - ' + ('LIVE (public)' if not a.account.core
                                                              else 'core ' + a.account.core)})
            continue
        lines[1] += ' %.0f%%' % (100.0 * aw / (aw + al)) if aw + al else ''
        title = a.account.label + (f"  ({a.src.day[5:]} evening)" if a.src.day != c.day else '')
        cards.append({'title': title, 'value': money(total, True), 'value_colour': 'up' if total >= 0 else 'down',
                      'lines': lines + [goal or pulse, pulse if goal else ''], 'frame': frame, 'banner': ''})
    return cards


def core_text(c: Cockpit) -> str:
    return c.core.name + (' (production)' if c.core.production else f" ({c.core.run_mode})")


def status_text(c: Cockpit) -> str:
    scored = jstr(c.scorer.scorecard, 'updated') if isinstance(c.scorer.scorecard, dict) else 'not run yet'
    return (f"core {core_text(c)}, {len(c.accounts)} accounts, runners from {c.runner_source}, rule scorecard "
            f"{scored}   (read only)")


# ----------------------------------------------------------- #
# --dump: every section as text, the same lines as the C++ osa_cockpit --dump
# ----------------------------------------------------------- #


def _pad(s: str, width: int) -> str:
    """printf %-Ns on the UTF-8 bytes"""
    return s + ' ' * max(0, width - len(s.encode()))


def _dump_rows(out: list, title: str, head: list, rows: list) -> None:
    out.append(f"\n== {title} ({len(rows)})")
    out.append(' | '.join(head))
    for cells, _ in rows:
        out.append(' | '.join(cells))


def dump(main_root: str, var_root: str = '', core: str = '', day: str | None = None) -> str:
    c = Cockpit(main_root, var_root, core)
    c.open(day or today())
    out = []
    scored = jstr(c.scorer.scorecard, 'updated') if isinstance(c.scorer.scorecard, dict) else 'not run'
    out.append(f"OSA cockpit {c.day}  core {c.core.name}{' (production)' if c.core.production else ''}  "
               f"({len(c.accounts)} accounts, runners from {c.runner_source}, scorecard {scored})")
    out.append('Updated: ' + refresh_line(c, int(time.time())))
    alarm = list_alarm(c)
    if alarm:
        out.append(alarm)
    for a in c.accounts:
        to_date = 0.0
        w = l_ = 0
        for t in a.all():
            to_date += t.net
            if t.result == 'Win':
                w += 1
            elif t.result == 'Loss':
                l_ += 1
        d = a.day
        out.append(f"  {_pad(a.account.label, 22)} day {a.src.day}: today {money(d.realized() + d.unrealized(), True)} "
                   f"(closed {money(d.realized(), True)}, open {money(d.unrealized(), True)}), to date "
                   f"{money(to_date, True)}, {w}W {l_}L, {d.held()} held, {d.working()} working, cycle "
                   f"{age_text(a.last_cycle_age())} ago" + (' KILLED: ' + d.kill_reason if d.kill_secs >= 0 else ''))
    trades = c.all_trades()
    _dump_rows(out, 'Positions now', ['Account', 'Ticker', 'Model', 'Shares', 'Avg', 'Last', 'P&L', '%', 'Stop', 'T1',
                                      'Exits', 'Held'], position_rows(c))
    _dump_rows(out, 'Doing now', ['Account', 'Ticker', 'State', 'At', 'What'], doing_rows(c))
    pages = {p[0]: p for p in PAGES}
    for title in ('Buys & sells', 'Gainers now', 'Hot news', 'Runners', 'Round trips', 'Entry types', 'Models',
                  'Model days', 'Winners & losers', 'Missed picks', 'Rule scorecard', 'Refusals today'):
        p = pages[title]
        _dump_rows(out, title, p[1], p[3](c, trades))
    _dump_rows(out, 'Working orders', ['Account', 'Ticker', 'Leg', 'Side', 'Type', 'Qty', 'Price', 'Purpose',
                                       'Status', 'Placed', 'Age', 'Note'], working_rows(c))
    _dump_rows(out, 'Event feed', pages['Event feed'][1], feed_rows(c, 40))
    _dump_rows(out, 'Days', pages['Days'][1], day_rows(trades))
    return '\n'.join(out) + '\n'


# ----------------------------------------------------------- #
# The window (Tk)
# ----------------------------------------------------------- #

PALETTE = {
    'bg': '#f6f5f1', 'surface': '#fcfcfb', 'surface2': '#f0efea', 'border': '#e2e0d8', 'text': '#0b0b0b',
    'text2': '#52514e', 'muted': '#8a8880', 'accent': '#2a78d6', 'up': '#0b7a0b', 'down': '#c0392b',
    'warn': '#8a5a00', 'live': '#d01010', 'sell': '#e08a1e',
}


def _live_tint() -> str:
    s, lv = PALETTE['surface'], PALETTE['live']
    mix = [(int(s[i:i + 2], 16) * 3 + int(lv[i:i + 2], 16)) // 4 for i in (1, 3, 5)]
    return '#%02x%02x%02x' % tuple(mix)


def export_journal(day: str, core: str, timeout: float = 300) -> tuple[int, str, str]:
    """osa_public's automate/osa_journal_export.sh --day DAY --core CORE (read only): (exit, OUTPUT path, stderr)"""
    script = os.path.join(REPO, 'automate', 'osa_journal_export.sh')
    try:
        p = subprocess.run(['bash', script, '--day', day, '--core', core], capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, '', 'timed out'
    except OSError as e:
        return 127, '', str(e)
    out = p.stdout or ''
    path = ''
    at = out.rfind('OUTPUT ')
    if at >= 0:
        path = out[at + 7:].rstrip('\r\n ')
    return p.returncode, path, p.stderr or ''


def _tk():
    import tkinter as tk
    from tkinter import messagebox, ttk
    return tk, ttk, messagebox


def ask_core(main_root: str, master=None) -> str | None:
    """The core to monitor, asked at the start (production preselected: Enter takes it); None when cancelled"""
    tk, ttk, _ = _tk()
    cores = load_cores(main_root)
    if len(cores) < 2:
        return cores[0].name if cores else ''
    root = tk.Tk(className=WM_CLASS)
    from .window_icon import set_window_icon
    set_window_icon(root)
    root.title(TITLE)
    picked = {'core': None}
    ttk.Label(root, text='Which core do you want to monitor?', padding=(12, 10, 12, 4)).pack(anchor='w')
    lb = tk.Listbox(root, height=min(12, len(cores)), width=64, exportselection=False)
    for c in cores:
        lb.insert('end', c.label() + ('  - live, paper and the night trader' if c.production else ''))
    lb.selection_set(0)
    lb.activate(0)
    lb.pack(fill='both', expand=True, padx=12)

    def ok(_e=None):
        sel = lb.curselection()
        picked['core'] = cores[sel[0] if sel else 0].name
        root.quit()
    bar = ttk.Frame(root, padding=10)
    bar.pack(fill='x')
    ttk.Button(bar, text='OK', command=ok).pack(side='right')
    ttk.Button(bar, text='Cancel', command=root.quit).pack(side='right', padx=6)
    root.bind('<Return>', ok)
    lb.bind('<Double-Button-1>', ok)
    root.protocol('WM_DELETE_WINDOW', root.quit)
    lb.focus_set()
    root.mainloop()
    root.destroy()
    return picked['core']


def make_app(main_root: str, var_root: str = '', core: str = '', day: str | None = None, tab: int = 0):
    tk, ttk, messagebox = _tk()
    from .window_icon import set_window_icon

    class Table(ttk.Frame):
        live_names: set = set()

        def __init__(self, parent, columns):
            super().__init__(parent)
            ids = [f"c{i}" for i in range(len(columns))]
            self.tree = ttk.Treeview(self, columns=ids, show='headings', selectmode='browse')
            for cid, (head, w) in zip(ids, columns):
                self.tree.heading(cid, text=head, anchor='e' if w < 0 else 'w')
                self.tree.column(cid, width=abs(w), anchor='e' if w < 0 else 'w', stretch=False)
            ys = ttk.Scrollbar(self, orient='vertical', command=self.tree.yview)
            xs = ttk.Scrollbar(self, orient='horizontal', command=self.tree.xview)
            self.tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
            self.tree.grid(row=0, column=0, sticky='nsew')
            ys.grid(row=0, column=1, sticky='ns')
            xs.grid(row=1, column=0, sticky='ew')
            self.rowconfigure(0, weight=1)
            self.columnconfigure(0, weight=1)
            for name, colour in PALETTE.items():
                for bg, bgc in (('', PALETTE['surface']), ('s', PALETTE['surface2']), ('l', _live_tint())):
                    self.tree.tag_configure(name + bg, foreground=colour, background=bgc)

        def set_rows(self, rows):
            t = self.tree
            top = t.yview()[0]
            t.delete(*t.get_children())
            for i, (cells, colour) in enumerate(rows):
                live = any(cell in Table.live_names for cell in cells)
                t.insert('', 'end', values=cells, tags=((colour or 'text') + ('l' if live else 's' if i % 2 else ''),))
            if top > 0:
                t.yview_moveto(top)

    class App(tk.Tk):
        def __init__(self):
            super().__init__(className=WM_CLASS)
            set_window_icon(self)
            from .legal_notices import add_legal_menu
            add_legal_menu(self)   # Help > About / Legal Notices
            self.title(TITLE)
            self.geometry('1700x1000')
            self.configure(background=PALETTE['bg'])
            self.c = Cockpit(main_root, var_root, core)
            self.following = not day
            self.drawn = 0
            self.idle = 0
            self.exporting = False
            self.cores = load_cores(main_root)
            st = ttk.Style(self)
            st.configure('Big.TLabel', font=('TkDefaultFont', 15, 'bold'))
            st.configure('H.TLabel', font=('TkDefaultFont', 10, 'bold'))

            self.alarm = tk.Label(self, text='', bg=PALETTE['live'], fg='white', font=('TkDefaultFont', 11, 'bold'),
                                  anchor='w')
            self.money = tk.Frame(self, bg=PALETTE['bg'])
            self.money.pack(fill='x', padx=4, pady=(6, 0))
            self.cards = tk.Frame(self, bg=PALETTE['bg'])
            self.cards.pack(fill='x', padx=4, pady=4)

            bar = ttk.Frame(self)
            bar.pack(fill='x', pady=4)
            ttk.Label(bar, text='Core', style='H.TLabel').pack(side='left', padx=(10, 0))
            self.core_var = tk.StringVar()
            self.core_box = ttk.Combobox(bar, state='readonly', width=36, textvariable=self.core_var,
                                         values=[x.label() for x in self.cores])
            self.core_box.pack(side='left', padx=6)
            self.core_box.bind('<<ComboboxSelected>>', self._core_changed)
            self.export_btn = ttk.Button(bar, text='Export journal...', command=self.export)
            self.export_btn.pack(side='left', padx=12)
            self.clock = ttk.Label(bar, text='', style='Big.TLabel')
            self.clock.pack(side='left', padx=24)
            self.refresh = ttk.Label(bar, text='', foreground=PALETTE['text2'])
            self.refresh.pack(side='left', fill='x', expand=True, padx=16)

            split = ttk.PanedWindow(self, orient='vertical')
            split.pack(fill='both', expand=True, padx=4, pady=(0, 4))
            upper = ttk.PanedWindow(split, orient='horizontal')
            left = ttk.PanedWindow(upper, orient='vertical')
            self.pos_label, self.positions = self._titled(left, 'Positions now', POSITION_COLUMNS)
            self.work_label, self.working = self._titled(left, 'Working orders', WORKING_COLUMNS)
            self.doing_label, self.doing = self._titled(upper, 'Doing now', DOING_COLUMNS)
            left.add(self.positions.master, weight=6)
            left.add(self.working.master, weight=4)
            upper.add(left, weight=52)
            upper.add(self.doing.master, weight=48)
            self.book = ttk.Notebook(split)
            self.pages = []
            for title, _h, cols, fn in PAGES:
                t = Table(self.book, cols)
                self.book.add(t, text=title)
                self.pages.append((t, title, fn))
            if 0 < tab < len(PAGES):
                self.book.select(tab)
            split.add(upper, weight=45)
            split.add(self.book, weight=55)
            self.status = ttk.Label(self, text='', anchor='w', padding=(6, 2))
            self.status.pack(fill='x', side='bottom')

            self.c.open(day or today())
            self._mark_live()
            self.core_var.set(self.c.core.label())
            self.redraw()
            self.tick()
            self.after(1000, self._timer)

        def _titled(self, parent, title, columns):
            f = ttk.Frame(parent)
            lab = ttk.Label(f, text=title, style='H.TLabel')
            lab.pack(anchor='w', padx=6, pady=(6, 0))
            t = Table(f, columns)
            t.pack(fill='both', expand=True, padx=4, pady=4)
            return lab, t

        def _mark_live(self):
            Table.live_names = {a.account.name for a in self.c.accounts if a.account.live}

        def _core_changed(self, _e=None):
            i = self.core_box.current()
            if i < 0:
                return
            self.c.set_core(self.cores[i].name)
            self.c.open(self.c.day or today())
            self._mark_live()
            self.redraw()

        def _draw_money(self):
            for w in self.money.winfo_children():
                w.destroy()
            m = money_panel(self.c)
            left = tk.Frame(self.money, bg=PALETTE['surface'], highlightthickness=3,
                            highlightbackground=PALETTE['live'])
            left.pack(side='left', fill='both', padx=(4, 4))
            tk.Label(left, text=m['title'], bg=PALETTE['surface'], fg=PALETTE['text2'],
                     font=('TkDefaultFont', 9, 'bold')).pack(anchor='w', padx=10, pady=(4, 0))
            tk.Label(left, text=m['verdict'], bg=PALETTE['surface'], fg=PALETTE[m['verdict_colour']],
                     font=('TkDefaultFont', 17, 'bold')).pack(anchor='w', padx=10)
            tk.Label(left, text=m['line'], bg=PALETTE['surface'], fg=PALETTE[m['line_colour']],
                     font=('TkDefaultFont', 10, 'bold')).pack(anchor='w', padx=10, pady=(0, 6))
            right = tk.Frame(self.money, bg=PALETTE['surface'], highlightthickness=1,
                             highlightbackground=PALETTE['border'])
            right.pack(side='left', fill='both', expand=True, padx=(4, 4))
            tk.Label(right, text=m['models_title'], bg=PALETTE['surface'], fg=PALETTE['text2'],
                     font=('TkDefaultFont', 9, 'bold')).pack(anchor='w', padx=10, pady=(4, 0))
            for text, colour in m['models']:
                tk.Label(right, text=text, bg=PALETTE['surface'], fg=PALETTE[colour], anchor='w').pack(
                    anchor='w', padx=10)

        def _draw_cards(self):
            for w in self.cards.winfo_children():
                w.destroy()
            for card in header_cards(self.c):
                live = bool(card['banner'])
                f = tk.Frame(self.cards, bg=PALETTE['surface'], highlightthickness=3 if live else 1,
                             highlightbackground=PALETTE[card['frame']])
                f.pack(side='left', fill='both', expand=True, padx=4)
                if live:
                    tk.Label(f, text=card['banner'], bg=PALETTE['live'], fg='white',
                             font=('TkDefaultFont', 9, 'bold'), anchor='w').pack(fill='x')
                if card['title']:
                    tk.Label(f, text=card['title'], bg=PALETTE['surface'], fg=PALETTE['text2'],
                             font=('TkDefaultFont', 9, 'bold'), anchor='w').pack(fill='x', padx=8, pady=(4, 0))
                tk.Label(f, text=card['value'], bg=PALETTE['surface'], fg=PALETTE[card['value_colour']],
                         font=('TkDefaultFont', 16, 'bold'), anchor='w').pack(fill='x', padx=8)
                for line in card['lines']:
                    if line:
                        tk.Label(f, text=line, bg=PALETTE['surface'], fg=PALETTE['text2'], anchor='w').pack(
                            fill='x', padx=8)

        def redraw(self):
            c = self.c
            self.drawn = int(time.time())
            r = position_rows(c)
            self.positions.set_rows(r)
            self.pos_label.configure(text=f"Positions now ({len(r)})")
            r = doing_rows(c)
            self.doing.set_rows(r)
            self.doing_label.configure(text=f"Doing now: what each trader is doing with each ticker ({len(r)})")
            r = working_rows(c)
            self.working.set_rows(r)
            self.work_label.configure(text=f"Working orders ({len(r)})")
            trades = c.all_trades()
            for i, (t, title, fn) in enumerate(self.pages):
                rows = fn(c, trades)
                t.set_rows(rows)
                self.book.tab(i, text=f"{title} ({len(rows)})")
            self.title(f"OSA cockpit - core {core_text(c)} - {c.day}")
            self.status.configure(text=status_text(c))
            self._draw_money()
            self._draw_cards()

        def tick(self):
            self.clock.configure(text=time.strftime('%H:%M:%S ET  %a %m/%d') + '  ' + session_name(now_seconds()))
            self.refresh.configure(text=refresh_line(self.c, self.drawn))
            alarm = list_alarm(self.c)
            if alarm:
                self.alarm.configure(text=alarm)
                if not self.alarm.winfo_ismapped():
                    self.alarm.pack(fill='x', padx=6, pady=(6, 0), before=self.money)
            elif self.alarm.winfo_ismapped():
                self.alarm.pack_forget()

        def _timer(self):
            try:
                self.tick()
                if self.following and self.c.day != today():
                    self.c.open(today())
                    self.redraw()
                elif self.c.poll():
                    self.redraw()
                else:
                    self.idle += 1
                    if self.idle % 15 == 0:       # ages move with the clock
                        self._draw_money()
                        self._draw_cards()
            finally:
                self.after(1000, self._timer)

        def export(self):
            """automate/osa_journal_export.sh (osa_public's own, read only) for the shown day and core"""
            script = os.path.join(REPO, 'automate', 'osa_journal_export.sh')
            if not os.access(script, os.X_OK):
                messagebox.showwarning('Export journal', 'The exporter is not installed yet:\n' + script, parent=self)
                return
            if self.exporting:
                return
            self.exporting = True
            self.export_btn.configure(text='Exporting...', state='disabled')
            d, name = self.c.day, self.c.core.name
            result = {}

            def work():
                result['r'] = export_journal(d, name)
            th = threading.Thread(target=work, daemon=True)
            th.start()

            def wait():
                if th.is_alive():
                    self.after(200, wait)
                    return
                self.exporting = False
                self.export_btn.configure(text='Export journal...', state='normal')
                rc, path, err = result.get('r', (1, '', 'no result'))
                if rc == 2:
                    messagebox.showinfo('Export journal', f"No journal data for {d}, core {name}.", parent=self)
                    return
                if rc != 0 or not path:
                    messagebox.showerror('Export journal', f"The export failed (exit {rc}):\n" + err[-1500:],
                                         parent=self)
                    return
                if messagebox.askyesno('Export journal', 'Written:\n' + path +
                                       '\n\nImport it in Google Docs with File > Open > Upload.\n\nOpen its folder?',
                                       parent=self):
                    try:
                        subprocess.Popen(['xdg-open', os.path.dirname(path)], start_new_session=True,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    except OSError:
                        pass
            self.after(200, wait)

    return App()


def run(main_root: str, var_root: str = '', core: str | None = None, day: str | None = None, tab: int = 0,
        export_now: bool = False) -> int:
    if core is None:
        core = ask_core(main_root)
        if core is None:
            return 0
    app = make_app(main_root, var_root, core, day, tab)
    if export_now:                       # --export: press Export journal once the window is up
        app.after(500, app.export)
    app.mainloop()
    return 0


def smoke(main_root: str, var_root: str = '', core: str | None = None, day: str | None = None, tab: int = 0) -> int:
    """Open the window, draw it once, close it (start test; no core question)"""
    app = make_app(main_root, var_root, core or '', day, tab)
    app.update()
    rows = sum(len(fn(app.c, app.c.all_trades())) for _, _, fn in app.pages)
    print(f"osa_cockpit smoke: core {core_text(app.c)}, day {app.c.day}, {len(app.c.accounts)} accounts, "
          f"{rows} tab rows")
    app.destroy()
    return 0


def main(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog='osa_cockpit_app.py', description=DESCRIPTION)
    p.add_argument('--data', '--data-dir', dest='data', default=None,
                   help='OSA data root (default $OSA_DATA or ~/osa_data)')
    p.add_argument('--var', default='', help='OSA var root (default $OSAvar or <data>/var): the object database '
                                             'and the journal')
    p.add_argument('--day', default=None, help='day to show (default: today, following the date)')
    p.add_argument('--tab', type=int, default=0, help='the tab shown first: 0 buys & sells, 1 gainers, 2 hot news, '
                                                      '3 runners, 4 round trips, 5 entry types .. 13 days')
    p.add_argument('--core', default=None, help='the SIP model core to monitor (default: asked at the start, '
                                                'production preselected; production = live, paper and the night '
                                                'trader)')
    p.add_argument('--export', action='store_true', help="open the window and export the shown day's journal (the "
                                                         "Export journal button)")
    p.add_argument('--dump', action='store_true', help='print every section as text and exit (no window)')
    p.add_argument('--smoke', action='store_true', help='open the window, draw it once and close it')
    p.add_argument('--version', action='store_true')
    a = p.parse_args(argv)
    if a.version:
        print(f"{DESCRIPTION} version {VERSION}")
        return 0
    from .config import default_data_dir
    data = a.data or str(default_data_dir())
    if a.dump:
        try:
            sys.stdout.write(dump(data, a.var, a.core or '', a.day))
            sys.stdout.flush()
        except BrokenPipeError:          # | head: like the C++ printf, stop quietly
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    if a.smoke:
        return smoke(data, a.var, a.core, a.day, a.tab)
    return run(data, a.var, a.core, a.day, a.tab, a.export)

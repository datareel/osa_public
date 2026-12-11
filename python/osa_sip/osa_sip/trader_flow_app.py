# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP Trader Flow (Tk): what the SIP trader is doing, ticker by ticker - the DEV port of PROD's
cpp/osa_trader_flow (osa_prod, wxWidgets), same panels, numbers and --dump text.

  automate/osa_trader_flow_gui.sh [--mode paper|live|dry_run|live_preview|virtual] [--day YYYY-MM-DD]
                                  [--at HH:MM] [--data DIR] [--api webull] [--core NAME] [--side long|short|night]
                                  [--osa-home DIR] [--no-control] [--dump] [--smoke] [--version]

It reads the trader's event file and the SIP quote file every second, read only:

  <root>/trading/<api>/<mode>/YYYY-MM-DD.jsonl     (_short.jsonl: the short trader; night/<evening>.jsonl: overnight)
  <main root>/screeners/sip/quotes/YYYY-MM-DD.csv  (the last price for the open P&L)

and shows the goal, cash, P&L and trader health cards (kill switch and flatten in the Trader card), one lane per
ticker with its 04:00-20:00 timeline of refusals, orders, fills, cancels, replacements, stops and the owner's
commands, the event log (newest first, filtered), and a time slider that replays the day up to any minute (Live
follows the file).

The Trader tab acts on the trader of the mode shown through osa_public's own automate/osa_trader.sh (kill, kill
--flatten, flatten, unkill, the every-mode kill and unkill): every button shows the account and the exact command
and runs only after "Run it"; while a cycle holds the trader lock it is retried every 2 s for up to 3 minutes. The
human controls (entry pauses, and a lane's right-click menu: block, size down, buy lower, cancel / reprice one buy,
raise the stop, cancel buys, sell now) write trading/<api>/<mode>/human/controls.json and human/commands/<id>.json
in the format broker/human.py reads. Every action is recorded in db/monitor/human_actions.jsonl (else the old
var/osa_monitor/human_actions.jsonl).

The first half of this file is the data layer (no Tk: the tests and --dump use it); the window is App below.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

VERSION = '0.20'
DESCRIPTION = 'OSA monitor: SIP trader flow'
WM_CLASS = 'osa_trader_flow_tk'     # matches osa_trader_flow_tk.desktop, so GNOME shows the OSA icon
TITLE = 'OSA SIP trader flow'
REPO = Path(__file__).resolve().parents[3]     # the osa_public checkout this file runs from

MODES = ('paper', 'live', 'dry_run', 'live_preview', 'virtual')
DAY_START = 4 * 3600
DAY_END = 20 * 3600

# The broker stack (broker/apis API_NAMES in PROD's order of the Broker picker): WeBull is built, the rest frameworks
BROKERS = (('webull', 'WeBull', True), ('alpaca', 'Alpaca', False), ('ibkr', 'Interactive Brokers', False),
           ('schwab', 'Schwab', False), ('tradier', 'Tradier', False))


# ----------------------------------------------------------- #
# Times, numbers and json fields (the C++ view_common / trader_model helpers)
# ----------------------------------------------------------- #

def clock_seconds(iso) -> int:
    """Seconds since midnight of an ISO stamp ('2026-10-29T09:35:52', fractions / zone ignored); -1 without a time."""
    if not isinstance(iso, str) or len(iso) < 19 or iso[10] not in 'T ':
        return -1
    p = iso[11:19]
    if not all(p[i].isdigit() and p[i].isascii() for i in (0, 1, 3, 4, 6, 7)) or p[2] != ':' or p[5] != ':':
        return -1
    return int(p[0:2]) * 3600 + int(p[3:5]) * 60 + int(p[6:8])


def clock_text(secs: int, with_seconds: bool = True) -> str:
    if secs < 0:
        return '--:--'
    if with_seconds:
        return '%02d:%02d:%02d' % (secs // 3600, (secs // 60) % 60, secs % 60)
    return '%02d:%02d' % (secs // 3600, (secs // 60) % 60)


def fmt(f: str, v: float) -> str:
    return f % v


def money(v: float, sign: bool = False) -> str:
    """$1,234.56, $1.23M; with sign: + in front of a gain (the C++ Money)."""
    a = abs(v)
    if a >= 1000000:
        return '%s$%.2fM' % ('-' if v < 0 else ('+' if sign else ''), a / 1000000)
    digits = '%.2f' % a
    whole, frac = digits.split('.')
    grouped = ''
    for i, c in enumerate(whole):
        grouped += c
        left = len(whole) - i - 1
        if left > 0 and left % 3 == 0:
            grouped += ','
    return '%s$%s.%s' % ('-' if v < 0 else ('+' if sign and v > 0 else ''), grouped, frac)


def jdump(v) -> str:
    """A json value as nlohmann's dump() writes it (compact, keys sorted, UTF-8)."""
    return json.dumps(v, separators=(',', ':'), sort_keys=True, ensure_ascii=False)


def is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def jnum(j, key: str, dflt: float = 0.0) -> float:
    if not isinstance(j, dict):
        return dflt
    v = j.get(key)
    return float(v) if is_num(v) else dflt


def jstr(j, key: str) -> str:
    if not isinstance(j, dict):
        return ''
    v = j.get(key)
    if v is None:
        return ''
    return v if isinstance(v, str) else jdump(v)


# ----------------------------------------------------------- #
# The model: the trader's day rebuilt from its event file (cpp/osamon/trader_model)
# ----------------------------------------------------------- #

@dataclass
class TraderEvent:
    secs: int = -1
    time: str = ''
    event: str = ''
    ticker: str = ''
    data: dict = field(default_factory=dict)
    line: int = 0


def parse_trader_event(line: str, line_number: int) -> TraderEvent | None:
    """One line of the event file; None for a blank, bad or event-less line."""
    if not line.strip():
        return None
    try:
        j = json.loads(line)
    except ValueError:
        return None
    if not isinstance(j, dict):
        return None
    ev = TraderEvent(data=j, line=line_number)
    ev.time = jstr(j, 'time')
    ev.secs = clock_seconds(ev.time)
    ev.event = jstr(j, 'event')
    ev.ticker = jstr(j, 'ticker')
    if not ev.ticker and isinstance(j.get('intent'), dict):
        ev.ticker = jstr(j['intent'], 'ticker')
    return ev if ev.event else None


MARK_REFUSED, MARK_CANDIDATE, MARK_BUY_PLACED, MARK_BUY_FILLED, MARK_SELL_PLACED, MARK_SELL_FILLED, MARK_CANCEL, \
    MARK_REPLACED, MARK_STOP, MARK_EXIT_MODE, MARK_HUMAN = range(11)
FINAL_STATUSES = ('FILLED', 'CANCELLED', 'CANCELED', 'REJECTED', 'EXPIRED', 'FAILED')


@dataclass
class Order:
    client_order_id: str = ''
    leg: str = ''
    side: str = ''
    order_type: str = ''
    purpose: str = ''
    session: str = ''
    quantity: float = 0.0
    limit_price: float = 0.0
    stop_price: float = 0.0
    status: str = 'PLACED'
    filled_qty: float = 0.0
    filled_price: float = 0.0
    placed_secs: int = -1
    filled_secs: int = -1
    last_secs: int = -1
    versions: int = 1
    cancel_reason: str = ''

    def final(self) -> bool:
        return self.status in FINAL_STATUSES

    def working(self) -> bool:
        return not self.final()


@dataclass
class LaneMark:
    secs: int
    kind: int
    text: str


@dataclass
class Lane:
    ticker: str = ''
    first_secs: int = -1
    last_secs: int = -1
    entry_mode: str = ''
    exit_mode: str = ''
    entry_state: str = ''
    levels: dict = field(default_factory=dict)
    direction: str = ''
    refusals: int = 0
    last_refusal: str = ''
    orders: list = field(default_factory=list)
    marks: list = field(default_factory=list)
    last_price: float = 0.0
    last_price_secs: int = -1
    first_fill_secs: int = -1
    closed_secs: int = -1
    broken: bool = False
    slot: str = ''
    book: str = ''
    model: str = ''
    entry_type: str = ''
    type_state: str = ''
    type_news: str = ''
    type_slot: str = ''

    def slot_label(self) -> str:
        if self.slot == 'surge':
            return 'SLOT SURGE'
        if self.slot:
            return 'SLOT NEWS'
        if self.book == 'news':
            return 'NEWS BOOK'
        return ''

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
        q = value = 0.0
        for o in self.orders:
            if o.side == side and o.filled_qty > 0:
                q += o.filled_qty
                value += o.filled_qty * o.filled_price
        return value / q if q > 0 else 0.0

    def avg_buy(self) -> float:
        return self._avg('BUY')

    def avg_sell(self) -> float:
        return self._avg('SELL')

    def realized(self) -> float:
        sold = self.sold()
        return sold * (self.avg_sell() - self.avg_buy()) if sold > 0 else 0.0

    def unrealized(self) -> float:
        held = self.held()
        if held <= 0 or self.last_price <= 0:
            return 0.0
        return held * (self.last_price - self.avg_buy())

    def working_buys(self) -> int:
        return sum(1 for o in self.orders if o.side == 'BUY' and o.working())

    def working_sells(self) -> int:
        return sum(1 for o in self.orders if o.side == 'SELL' and o.working())

    def state(self) -> str:
        bought = self.bought()
        if bought > 0:
            if self.sold() >= bought:
                return 'Closed'
            if self.working_sells() > 0:
                return 'Exiting'
            return 'Held'
        any_buy = any(o.side == 'BUY' for o in self.orders)
        if self.working_buys() > 0:
            return 'Working'
        if any_buy:
            return 'Cancelled'
        if self.marks and self.marks[-1].kind == MARK_REFUSED:
            return 'Refused'
        if self.entry_mode or self.levels:
            return 'Candidate'
        return 'Refused'

    def find_order(self, client_order_id: str) -> Order | None:
        for o in self.orders:
            if o.client_order_id == client_order_id:
                return o
        return None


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


def _leg_of(cid: str, ticker: str) -> str:
    """The leg of a client order id osa<YYMMDD><TICKER><leg>: osa261029IOVAb1 -> b1."""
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
    """The whole day at one point in time (TraderDay of trader_model.cpp)."""

    def __init__(self):
        self.clear()

    def clear(self) -> None:
        self.lanes: list[Lane] = []
        self._by_ticker: dict[str, Lane] = {}
        self.goal = self.cash = self.corrections = None
        self.goal_secs = self.cash_secs = self.corrections_secs = -1
        self.start_settled = 0.0
        self.cycles, self.last_cycle_secs = 0, -1
        self.errors = self.counted_errors = 0
        self.last_error_secs, self.last_error = -1, ''
        self.kill_secs, self.kill_reason = -1, ''
        self.flatten_secs, self.flatten_reason = -1, ''
        self.human_controls, self.human_secs = None, -1
        self.last_event_secs = -1
        self.events_used = 0
        self.next_event = 0

    def build(self, events: list, until_secs: int = -1, quotes: dict | None = None) -> 'TraderDay':
        """Rebuilds the day from the events with secs <= until_secs (-1: all), then the last quote up to then."""
        self.clear()
        self.apply_until(events, until_secs)
        if quotes:
            for lane in self.lanes:
                for secs, price in quotes.get(lane.ticker, ()):
                    if until_secs >= 0 and secs > until_secs:
                        break
                    lane.last_price, lane.last_price_secs = price, secs
        return self

    def apply_until(self, events: list, until_secs: int) -> None:
        while self.next_event < len(events):
            ev = events[self.next_event]
            if until_secs >= 0 and ev.secs > until_secs:
                break
            self._apply(ev)
            self.next_event += 1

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

    def _lane_for(self, ticker: str, secs: int) -> Lane:
        lane = self._by_ticker.get(ticker)
        if lane is None:
            lane = Lane(ticker=ticker, first_secs=secs)
            self.lanes.append(lane)
            self._by_ticker[ticker] = lane
        return lane

    def _apply(self, ev: TraderEvent) -> None:
        d, e = ev.data, ev.event
        self.last_event_secs = ev.secs
        self.events_used += 1
        if e == 'cycle_ok':
            self.cycles += 1
            self.last_cycle_secs = ev.secs
            return
        if e == 'start_of_day':
            self.start_settled = jnum(d, 'settled_cash')
            return
        if e == 'goal':
            self.goal, self.goal_secs = d, ev.secs
            return
        if e == 'cash':
            self.cash, self.cash_secs = d, ev.secs
            return
        if e == 'corrections':
            self.corrections, self.corrections_secs = d, ev.secs
            return
        if e == 'error':
            self.errors += 1
            c = d.get('counts')
            if not isinstance(c, bool) or c:
                self.counted_errors += 1
            self.last_error_secs, self.last_error = ev.secs, jstr(d, 'message')
            return
        if e == 'kill':
            self.kill_secs, self.kill_reason = ev.secs, jstr(d, 'reason')
            return
        if e == 'flattened':
            self.flatten_secs, self.flatten_reason = ev.secs, jstr(d, 'reason')
            return
        if e == 'human_controls':
            self.human_controls, self.human_secs = d.get('controls'), ev.secs
            return
        if not ev.ticker:
            return

        lane = self._lane_for(ev.ticker, ev.secs)
        lane.last_secs = ev.secs
        if isinstance(d.get('model'), str) and d['model']:
            lane.model = d['model']
        marks = lane.marks
        if e == 'refused':
            lane.refusals += 1
            reason = jstr(d, 'reason')
            if reason != lane.last_refusal or not marks or marks[-1].kind != MARK_REFUSED:
                marks.append(LaneMark(ev.secs, MARK_REFUSED, 'refused: ' + reason))
            lane.last_refusal = reason
        elif e == 'reject':
            what = 'broker rejected the ' + jstr(d, 'side').lower() + ': ' + jstr(d, 'code')
            marks.append(LaneMark(ev.secs, MARK_REFUSED, what))
            lane.last_refusal = what
        elif e in ('entry_mode', 'exit_mode'):
            mode = jstr(d, 'mode')
            if e == 'entry_mode':
                if mode != lane.entry_mode:
                    marks.append(LaneMark(ev.secs, MARK_CANDIDATE, 'entry mode ' + mode))
                lane.entry_mode = mode
            else:
                if mode != lane.exit_mode:
                    marks.append(LaneMark(ev.secs, MARK_EXIT_MODE, 'exit mode ' + mode))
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
            marks.append(LaneMark(ev.secs, MARK_CANDIDATE, 'slot %s: volume %.1fx the usual (%s)'
                                  % (lane.slot, jnum(d, 'ratio'), jstr(d, 'source'))))
        elif e == 'news_entry':
            if jstr(d, 'book') == 'news':
                lane.book = 'news'
            if d.get('night') is True or jstr(d, 'entry_type') == 'night_news':
                lane.entry_type = 'night_news'
            else:
                lane.type_news = 'news_play' if jstr(d, 'book') == 'news' else 'news_pick'
        elif e == 'entry_levels':
            levels = d.get('levels')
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
            intent = d.get('intent')
            if not isinstance(intent, dict):
                return
            cid = jstr(intent, 'client_order_id')
            o = lane.find_order(cid)
            if o is None:
                o = Order(client_order_id=cid, placed_secs=ev.secs)
                lane.orders.append(o)
            else:
                o.versions += 1
            o.leg, o.side = jstr(intent, 'leg'), jstr(intent, 'side')
            o.order_type, o.purpose, o.session = jstr(intent, 'order_type'), jstr(intent, 'purpose'), jstr(intent, 'session')
            o.quantity = jnum(intent, 'quantity')
            o.limit_price, o.stop_price = jnum(intent, 'limit_price'), jnum(intent, 'stop_price')
            o.status, o.last_secs = 'PLACED', ev.secs
            price = o.limit_price if o.limit_price > 0 else o.stop_price
            marks.append(LaneMark(ev.secs, MARK_BUY_PLACED if o.side == 'BUY' else MARK_SELL_PLACED,
                                  '%s %s %s %.0f @ %.2f' % (o.leg, o.side, o.order_type, o.quantity, price)))
        elif e == 'status':
            cid = jstr(d, 'client_order_id')
            o = lane.find_order(cid)
            if o is None:      # the status of an order placed before the file starts
                o = Order(client_order_id=cid, placed_secs=ev.secs)
                o.leg = _leg_of(cid, lane.ticker)
                o.side = 'BUY' if o.leg[:1] == 'b' else 'SELL'
                lane.orders.append(o)
            status = jstr(d, 'status')
            filled, price = jnum(d, 'filled_qty'), jnum(d, 'filled_price')
            newly = filled > o.filled_qty
            o.status = status
            if filled > 0:
                o.filled_qty = filled
            if price > 0:
                o.filled_price = price
            o.last_secs = ev.secs
            if newly:
                o.filled_secs = ev.secs
                marks.append(LaneMark(ev.secs, MARK_BUY_FILLED if o.side == 'BUY' else MARK_SELL_FILLED,
                                      '%s filled %.0f @ %.2f' % (o.leg or cid, o.filled_qty, o.filled_price)))
                if o.side == 'BUY' and lane.first_fill_secs < 0:
                    lane.first_fill_secs = ev.secs
                if lane.bought() > 0 and lane.sold() >= lane.bought():
                    lane.closed_secs = ev.secs
            elif status in ('CANCELLED', 'CANCELED', 'REJECTED'):
                marks.append(LaneMark(ev.secs, MARK_CANCEL, (o.leg or cid) + ' ' + status.lower()))
        elif e == 'cancel_requested':
            o = lane.find_order(jstr(d, 'client_order_id'))
            if o:
                o.cancel_reason, o.last_secs = jstr(d, 'reason'), ev.secs
        elif e == 'replaced':
            o = lane.find_order(jstr(d, 'client_order_id'))
            price = jnum(d, 'limit_price')
            if o:
                o.versions += 1
                if price > 0:
                    o.limit_price = price
                o.last_secs = ev.secs
            marks.append(LaneMark(ev.secs, MARK_REPLACED, 'replaced @ %.2f' % price))
        elif e == 'human':
            text = 'human ' + jstr(d, 'action') + ' ' + jstr(d, 'status')
            if jstr(d, 'result'):
                text += ': ' + jstr(d, 'result')
            elif jstr(d, 'reason'):
                text += ' (' + jstr(d, 'reason') + ')'
            marks.append(LaneMark(ev.secs, MARK_HUMAN, text))
        elif e == 'night_quote':
            px = jnum(d, 'price')
            if px > 0 and ev.secs >= lane.last_price_secs:
                lane.last_price, lane.last_price_secs = px, ev.secs
        elif e in ('ext_stop', 'entry_broken'):
            last = jnum(d, 'last')
            if last > 0:
                lane.last_price = last
            lane.broken = True
            marks.append(LaneMark(ev.secs, MARK_STOP, '%s: last %.2f, stop %.2f' % (e, last, jnum(d, 'stop'))))


# ----------------------------------------------------------- #
# Files: the event file and the quote file, read as they grow
# ----------------------------------------------------------- #

def default_data_root() -> Path:
    from .config import default_data_dir
    return Path(default_data_dir())


def trader_event_file(root, api: str, mode: str, day: str, side: str = 'long') -> Path:
    """The ledger the trader writes (broker/settings.py TradePaths.ledger_file / night_ledger_file)."""
    base = Path(root) / 'trading' / api / mode
    if side == 'night':
        return base / 'night' / f'{day}.jsonl'
    return base / (day + ('_short' if side == 'short' else '') + '.jsonl')


def quote_file(root, day: str) -> Path:
    return Path(root) / 'screeners' / 'sip' / 'quotes' / f'{day}.csv'


def trader_days(root, api: str, mode: str, side: str = 'long') -> list[str]:
    """The days with an event file, newest first."""
    ext = '_short.jsonl' if side == 'short' else '.jsonl'
    folder = Path(root) / 'trading' / api / mode / ('night' if side == 'night' else '')
    days = []
    try:
        names = os.listdir(folder)
    except OSError:
        return days
    for name in names:
        if len(name) == 10 + len(ext) and name[10:] == ext and name[4] == '-' and name[7] == '-':
            days.append(name[:10])
    return sorted(days, reverse=True)


class FileTail:
    """New whole lines of a growing file; a partial last line waits for the next read. A file that got shorter
    (rewritten or rotated) is read again from the start."""

    def __init__(self, path=''):
        self.reset(path)

    def reset(self, path) -> None:
        self.path = Path(path) if path else None
        self.offset = 0
        self.partial = b''
        self.lines = 0

    def read(self) -> tuple[list[str], bool]:
        """(new lines, restarted)"""
        restarted = False
        if self.path is None:
            return [], False
        try:
            size = self.path.stat().st_size
        except OSError:
            return [], False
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
        data = self.partial + chunk
        parts = data.split(b'\n')
        self.partial = parts.pop()
        self.lines += len(parts)
        return [p.decode('utf-8', 'replace') for p in parts], restarted


_NUM_PREFIX = re.compile(r'\s*[-+]?(\d+\.?\d*([eE][-+]?\d+)?|\.\d+([eE][-+]?\d+)?)')


def _atof(s: str) -> float:
    m = _NUM_PREFIX.match(s)
    return float(m.group(0)) if m else 0.0


class QuoteSeries:
    """The SIP quote poller's file (Time,Ticker,Price,Volume) as a price series per ticker."""

    def __init__(self):
        self.tail = FileTail()
        self.series: dict[str, list[tuple[int, float]]] = {}
        self.header = False

    def reset(self, path) -> None:
        self.tail.reset(path)
        self.series = {}
        self.header = False

    def update(self) -> bool:
        lines, restarted = self.tail.read()
        if restarted:
            self.series, self.header = {}, False
        if not lines:
            return restarted
        for line in lines:
            if not self.header:
                self.header = True
                if line.startswith('Time,'):
                    continue
            cols = line.split(',', 3)
            if len(cols) < 3:
                continue
            secs, ticker, price = clock_seconds(cols[0]), cols[1], _atof(cols[2])
            if secs < 0 or not ticker or price <= 0:
                continue
            self.series.setdefault(ticker, []).append((secs, price))
        return True


class TraderSource:
    """One day's event file read as it grows, with the day's quotes."""

    def __init__(self):
        self.root = Path('.')
        self.api, self.mode, self.day, self.side = 'webull', 'paper', '', 'long'
        self.events: list[TraderEvent] = []
        self.tail = FileTail()
        self.quotes = QuoteSeries()

    def open(self, root, api: str, mode: str, day: str, side: str = 'long', quote_root=None) -> None:
        self.root, self.api, self.mode, self.day, self.side = Path(root), api, mode, day, side
        self.events = []
        self.tail.reset(trader_event_file(root, api, mode, day, side))
        self.quotes.reset(quote_file(quote_root or root, day))
        self.poll()

    def poll(self) -> bool:
        first = self.tail.lines + 1
        lines, restarted = self.tail.read()
        if restarted:
            self.events, first = [], 1
        for i, line in enumerate(lines):
            ev = parse_trader_event(line, first + i)
            if ev is None:
                continue
            if self.side == 'night' and 0 <= ev.secs < 12 * 3600:
                ev.secs += 24 * 3600          # after midnight runs on from 24:00
            self.events.append(ev)
        q = self.quotes.update()
        return bool(lines) or restarted or q

    def file_exists(self) -> bool:
        return self.tail.path is not None and self.tail.path.exists()

    def path(self) -> str:
        return str(self.tail.path or '')


# ----------------------------------------------------------- #
# Cores (cores/registry.py): production first, then the dev cores by name
# ----------------------------------------------------------- #

@dataclass
class CoreInfo:
    name: str
    role: str
    run_mode: str
    data_mode: str
    owner: str
    root: str
    production: bool

    def label(self) -> str:
        return f'{self.name} ({self.role}, {self.run_mode})'


def _read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def load_cores(main_root) -> list[CoreInfo]:
    from .cores import registry
    main_root = str(main_root)
    reg = _read_json(registry.registry_path(main_root))
    production = reg.get('production') if isinstance(reg, dict) and isinstance(reg.get('production'), str) else registry.PUBLIC
    names = [production]
    if isinstance(reg, dict) and isinstance(reg.get('cores'), dict):
        names += sorted(n for n in reg['cores'] if n != production)
    out = []
    for n in names:
        prod = n == production
        m = _read_json(registry.manifest_path(main_root, n))

        def s(k, dflt):
            return m[k] if isinstance(m, dict) and isinstance(m.get(k), str) else dflt
        run_mode = s('run_mode', 'paper' if prod else 'virtual')
        if prod and run_mode == 'virtual':
            run_mode = 'paper'
        out.append(CoreInfo(n, 'production' if prod else 'dev', run_mode,
                            s('data_mode', 'independent' if prod else 'shadow'), s('owner', ''),
                            main_root if prod else os.path.join(registry.cores_dir(main_root), n), prod))
    return out


def find_core(main_root, name: str | None) -> CoreInfo:
    cores = load_cores(main_root)
    for c in cores:
        if c.name == name:
            return c
    return cores[0]


def find_broker(api: str):
    for b in BROKERS:
        if b[0] == api:
            return b
    return None


def broker_own_dir(root, api: str) -> Path:
    """A broker's folder of profiles, kill switches and locks (TradePaths.own): trading/ for WeBull."""
    from .broker.settings import TradePaths
    return TradePaths(Path(root), api).own


# ----------------------------------------------------------- #
# The view state: what a window (or --dump) shows
# ----------------------------------------------------------- #

def today_str() -> str:
    return datetime.date.today().isoformat()


def now_seconds() -> int:
    n = datetime.datetime.now()
    return n.hour * 3600 + n.minute * 60 + n.second


class ViewState:
    """The data, the day built up to the cursor, the selected ticker. night: the overnight view (20:00-08:00)."""

    def __init__(self):
        self.data = TraderSource()
        self.day = TraderDay()
        self.cursor = -1                # -1: live
        self.selected = ''
        self.following_today = True
        self.night = False
        self.clock = None               # tests: a () -> datetime.datetime

    def now(self) -> datetime.datetime:
        return self.clock() if self.clock else datetime.datetime.now()

    def tl_start(self) -> int:
        return 20 * 3600 if self.night else DAY_START

    def tl_end(self) -> int:
        return 32 * 3600 if self.night else DAY_END

    def flow_now(self) -> int:
        n = self.now()
        s = n.hour * 3600 + n.minute * 60 + n.second
        return s + 24 * 3600 if self.night and s < 12 * 3600 else s

    def flow_today(self) -> str:
        """Today; for the overnight view the evening's date until noon."""
        n = self.now()
        if not self.night or n.hour >= 12:
            return n.date().isoformat()
        return (n - datetime.timedelta(days=1)).date().isoformat()

    def cursor_or_now(self) -> int:
        if self.cursor >= 0:
            return self.cursor
        if self.data.day == self.flow_today():
            return self.flow_now()
        return self.day.last_event_secs if self.day.last_event_secs >= 0 else self.tl_end()

    def rebuild(self) -> None:
        self.day.build(self.data.events, self.cursor, self.data.quotes.series)


# ----------------------------------------------------------- #
# Text of the view (header cards, lanes, event log): the same words as the C++ window
# ----------------------------------------------------------- #

NON_DISPLAY_KEYS = (
    'spread_pct', 'spread_trend', 'top_of_book_imbalance', 'spread_wide', 'spread_widening', 'tob_ask_heavy',
    'depth_levels', 'ask_wall', 'ask_wall_price', 'ask_wall_x', 'bid_stack_depth', 'depth_liquidity_shares',
    'thin_stop_liquidity', 'wall_absorbed', 'wall_pulled', 'spoof_suspect_ask', 'spoof_suspect_bid',
    'pulled_walls_10m', 'wall_cancel_ratio', 'book_reliability', 'book_unreliable')
TAPE_KEYS = ('tape_avg_size', 'tape_odd_lot_share', 'tape_prints_per_min', 'tape_burst', 'tape_odd_lot_heavy',
             'tape_source')


def scrub_non_display(d: dict) -> dict:
    """The record without Webull's non-display order book fields (the tape ones unless they came from Alpaca)."""
    d = dict(d)
    sh = d.get('shadow')
    if isinstance(sh, dict):
        sh = {k: v for k, v in sh.items() if k not in NON_DISPLAY_KEYS}
        if jstr(sh, 'tape_source') != 'alpaca':
            sh = {k: v for k, v in sh.items() if k not in TAPE_KEYS}
        d['shadow'] = sh
    return d


def event_detail(ev: TraderEvent) -> str:
    """One line describing an event for the log."""
    d, e = ev.data, ev.event
    if e in ('depth_sample', 'depth_wall'):
        return 'order book (non-display data: not shown)'
    if e == 'placed':
        i = d.get('intent') if isinstance(d.get('intent'), dict) else {}
        price = jnum(i, 'limit_price') if jnum(i, 'limit_price') > 0 else jnum(i, 'stop_price')
        normal = jstr(i, 'combo_type') == 'NORMAL'
        return '%s %s %s %.0f @ %.2f  (%s, %s%s%s)' % (
            jstr(i, 'leg'), jstr(i, 'side'), jstr(i, 'order_type'), jnum(i, 'quantity'), price, jstr(i, 'purpose'),
            jstr(i, 'session'), '' if normal else ', ', '' if normal else jstr(i, 'combo_type'))
    if e == 'status':
        if jnum(d, 'filled_qty') > 0:
            return '%s %s %.0f @ %.2f' % (jstr(d, 'client_order_id'), jstr(d, 'status'), jnum(d, 'filled_qty'),
                                          jnum(d, 'filled_price'))
        return '%s %s' % (jstr(d, 'client_order_id'), jstr(d, 'status'))
    if e in ('refused', 'cancel_requested', 'kill', 'flattened'):
        s = jstr(d, 'reason')
        return jstr(d, 'client_order_id') + ': ' + s if e == 'cancel_requested' else s
    if e == 'replaced':
        return jstr(d, 'client_order_id') + ' -> ' + '%.2f' % jnum(d, 'limit_price')
    if e == 'error':
        return ('[' + jstr(d, 'error_class') + '] ' if jstr(d, 'error_class') else '') + jstr(d, 'message')
    if e == 'goal':
        return 'today %s, period %s, remaining %s, day target %s, entries left %.0f, risk %s, %s' % (
            money(jnum(d, 'today_pnl'), True), money(jnum(d, 'period_pnl'), True), money(jnum(d, 'remaining')),
            money(jnum(d, 'day_target')), jnum(d, 'entries_left'), money(jnum(d, 'risk_per_trade')), jstr(d, 'session'))
    if e == 'cash':
        return 'settled %s, unsettled %s, spendable %s, working buys %s' % (
            money(jnum(d, 'settled')), money(jnum(d, 'unsettled')), money(jnum(d, 'spendable')),
            money(jnum(d, 'working_buys')))
    if e in ('entry_mode', 'exit_mode'):
        s = jstr(d, 'mode')
        if isinstance(d.get('reads'), dict) and jstr(d['reads'], 'Entry_State'):
            s += ' (' + jstr(d['reads'], 'Entry_State') + ')'
        return s
    if e == 'entry_levels' and 'levels' in d:
        lv = d['levels']
        return 'buy %.2f, add %.2f, stop %.2f, T1 %.2f, T2 %.2f, R/R %.2f %s' % (
            jnum(lv, 'Buy_Start'), jnum(lv, 'Add_Price'), jnum(lv, 'Stop_Exit'), jnum(lv, 'Sell_Target_1'),
            jnum(lv, 'Sell_Target_2'), jnum(lv, 'Reward_Risk'), jstr(lv, 'Direction'))
    if e == 'ext_stop':
        return 'last %.2f under stop %.2f (%s)' % (jnum(d, 'last'), jnum(d, 'stop'), jstr(d, 'session'))
    if e == 'corrections':
        return jstr(d, 'source')
    if e == 'human':
        return (jstr(d, 'action') + ' ' + jstr(d, 'status') + (': ' + jstr(d, 'result') if jstr(d, 'result') else '')
                + (' (' + jstr(d, 'reason') + ')' if jstr(d, 'reason') else ''))
    if e == 'human_controls' and 'controls' in d:
        return jdump(d['controls'])
    if e == 'start_of_day':
        return 'settled ' + money(jnum(d, 'settled_cash'))
    if e == 'cycle_ok':
        return ''
    rest = scrub_non_display(d)
    for k in ('time', 'event', 'ticker'):
        rest.pop(k, None)
    s = jdump(rest)
    return s[:300] + '...' if len(s) > 300 else s


FILTERS = ('Events (no cycle_ok)', 'All events', 'Orders', 'Decisions', 'Errors')


def keep_event(ev: TraderEvent, filt: int) -> bool:
    e = ev.event
    if filt == 1:
        return True
    if filt == 2:
        return e in ('placed', 'status', 'cancel_requested', 'replaced')
    if filt == 3:
        return e in ('entry_mode', 'exit_mode', 'entry_levels', 'refused', 'ext_stop', 'entry_broken')
    if filt == 4:
        return e in ('error', 'kill', 'flattened')
    return e != 'cycle_ok'


def event_rows(vs: ViewState, filt: int) -> list[int]:
    """Indexes of the events the log shows, newest first."""
    rows = []
    for i in range(len(vs.data.events) - 1, -1, -1):
        ev = vs.data.events[i]
        if vs.cursor >= 0 and ev.secs > vs.cursor:
            continue
        if vs.selected and ev.ticker != vs.selected:
            continue
        if keep_event(ev, filt):
            rows.append(i)
    return rows


def event_tag(ev: TraderEvent) -> str:
    if ev.event in ('error', 'kill', 'ext_stop', 'entry_broken'):
        return 'err'
    if ev.event in ('refused', 'cycle_ok'):
        return 'refused'
    if ev.event == 'status' and jnum(ev.data, 'filled_qty') > 0:
        return 'fill'
    return ''


def levels_text(lane: Lane) -> str:
    if not lane.levels:
        return lane.last_refusal if lane.refusals else ''
    g = lane.levels.get
    return 'buy %.2f  add %.2f  stop %.2f  T1 %.2f  T2 %.2f' % (
        g('Buy_Start', 0.0), g('Add_Price', 0.0), g('Stop_Exit', 0.0), g('Sell_Target_1', 0.0), g('Sell_Target_2', 0.0))


def lane_modes(lane: Lane) -> str:
    modes = lane.entry_mode or '-'
    if lane.slot_label():
        modes += ' · ' + lane.slot_label()
    if lane.exit_mode:
        modes += ' / ' + lane.exit_mode
    return modes


def lane_position(lane: Lane) -> tuple[str, str]:
    """(the Position column, its colour: up, down or text2)"""
    held = lane.held()
    if held > 0:
        u = lane.unrealized()
        pos = '%.0f @ %.2f' % (held, lane.avg_buy())
        if lane.last_price > 0:
            pos += '  last %.2f  %s' % (lane.last_price, money(u, True))
        return pos, 'up' if u >= 0 else 'down'
    if lane.sold() > 0:
        r = lane.realized()
        return ('%.0f sold %.2f -> %.2f  %s' % (lane.sold(), lane.avg_buy(), lane.avg_sell(), money(r, True)),
                'up' if r >= 0 else 'down')
    if lane.working_buys() > 0:
        n = lane.working_buys()
        pos = '%d buy order%s working' % (n, '' if n == 1 else 's')
        if lane.last_price > 0:
            pos += ', last %.2f' % lane.last_price
        return pos, 'text2'
    if lane.refusals > 0 and not lane.orders:
        return 'refused x%d' % lane.refusals, 'text2'
    return '', 'text2'


def lane_state_text(lane: Lane) -> str:
    state = lane.state()
    return state + '!' if lane.broken and state != 'Closed' else state


def lane_spans(lane: Lane, end: int) -> tuple:
    """((working from, to) or None, (held from, to) or None) for the timeline."""
    working = held = None
    buys = [o for o in lane.orders if o.side == 'BUY']
    if buys:
        first_buy = -1
        for o in buys:
            if first_buy < 0 or o.placed_secs < first_buy:
                first_buy = o.placed_secs
        done = lane.first_fill_secs if lane.first_fill_secs >= 0 else (end if lane.working_buys() > 0 else -1)
        if done < 0:
            for o in buys:
                done = max(done, o.last_secs)
        working = (first_buy, done)
    if lane.first_fill_secs >= 0:
        held = (lane.first_fill_secs, lane.closed_secs if lane.closed_secs >= 0 else end)
    return working, held


def lane_tooltip(lane: Lane, mark: LaneMark | None = None) -> str:
    tip = lane.ticker + '  ' + lane.state()
    if lane.entry_state:
        tip += ' (' + lane.entry_state + ')'
    if lane.slot_label():
        tip += '  [' + lane.slot_label() + ']'
    if mark is not None:
        tip += '\n' + clock_text(mark.secs) + '  ' + mark.text
    for o in lane.orders:
        price = o.limit_price if o.limit_price > 0 else o.stop_price
        tip += '\n%-4s %-4s %-9s %4.0f @ %.2f  %s' % (o.leg, o.side, o.order_type, o.quantity, price, o.status)
        if o.filled_qty > 0:
            tip += ' %.0f' % o.filled_qty + ' @ %.2f' % o.filled_price
        if o.versions > 1:
            tip += ' v%d' % o.versions
        if o.cancel_reason:
            tip += ' (' + o.cancel_reason + ')'
    if lane.refusals:
        tip += '\nrefused x%d: %s' % (lane.refusals, lane.last_refusal)
    return tip


@dataclass
class KillFile:
    present: bool = False
    path: str = ''
    reason: str = ''
    category: str = ''
    time: str = ''
    auto_reset_at: str = ''

    def text(self) -> str:
        if not self.present:
            return 'clear'
        t = 'TRIPPED ' + (self.time[11:16] if len(self.time) >= 16 else self.time) + ': ' + \
            (self.reason or 'kill file present') + ' [' + self.category
        t += ', clear by hand]' if not self.auto_reset_at or self.auto_reset_at == 'null' else \
            ', auto reset ' + self.auto_reset_at + ']'
        return t


def read_kill_file(path) -> KillFile:
    """A kill file through the trader's own KillSwitch (broker/risk.py): reason, category (manual when none), ..."""
    from .broker.risk import KillSwitch
    k = KillFile(path=str(path))
    info = KillSwitch(Path(path), env={}).info()
    if not info:
        return k
    k.present = True
    k.reason, k.category = jstr(info, 'reason'), jstr(info, 'category') or 'manual'
    k.time, k.auto_reset_at = jstr(info, 'time'), jstr(info, 'auto_reset_at')
    return k


def header_cards(vs: ViewState) -> list[dict]:
    """The five header cards: {label, value, colour, lines, frame} (colours by palette name)."""
    d = vs.day
    live = vs.data.mode == 'live'
    now = vs.cursor_or_now()
    today = vs.data.day == vs.flow_today()
    cards = []
    fresh_c = 'text2'
    if vs.cursor >= 0:
        fresh = 'replay at ' + clock_text(vs.cursor, False)
    elif not today:
        fresh = 'past day'
    elif d.last_cycle_secs < 0:
        fresh, fresh_c = 'no trader cycle yet', 'warn'
    else:
        age = now - d.last_cycle_secs
        fresh = 'last cycle %s (%d min ago)' % (clock_text(d.last_cycle_secs), int(age / 60))
        is_open = vs.tl_start() <= now <= vs.tl_end()
        if is_open and age > 1200:
            fresh_c = 'down'
        elif is_open and age > 600:
            fresh_c = 'warn'
    cards.append({'label': 'SIP trader flow', 'value': ('LIVE' if live else vs.data.mode) + '  ' + vs.data.day,
                  'colour': 'live' if live else 'text', 'frame': 'live' if live else 'border', 'fresh': fresh_c,
                  'lines': [fresh, '%d events, %d tickers' % (len(vs.data.events), len(d.lanes)),
                            'data ' + str(vs.data.root)]})
    if isinstance(d.goal, dict):
        g = d.goal
        t = jnum(g, 'today_pnl')
        cards.append({'label': 'Goal (' + jstr(g, 'period') + ', ' + jstr(g, 'session') + ')',
                      'value': money(t, True) + ' today', 'colour': 'up' if t >= 0 else 'down', 'frame': 'border',
                      'lines': ['day target ' + money(jnum(g, 'day_target')) + ', remaining ' + money(jnum(g, 'remaining')),
                                'period ' + money(jnum(g, 'period_pnl'), True) + ' of ' + money(jnum(g, 'target')),
                                'entries %.0f (left %.0f), risk %s' % (jnum(g, 'entries_today'), jnum(g, 'entries_left'),
                                                                        money(jnum(g, 'risk_per_trade')))]})
    else:
        cards.append({'label': 'Goal', 'value': '-', 'colour': 'muted', 'frame': 'border', 'lines': ['no goal event yet']})
    if isinstance(d.cash, dict):
        c = d.cash
        cards.append({'label': 'Cash at ' + clock_text(d.cash_secs, False), 'value': money(jnum(c, 'spendable')) + ' spendable',
                      'colour': 'text', 'frame': 'border',
                      'lines': ['settled ' + money(jnum(c, 'settled')) + ', unsettled ' + money(jnum(c, 'unsettled')),
                                'bought ' + money(jnum(c, 'bought_today')) + ', sold ' + money(jnum(c, 'sold_today')),
                                'working buys ' + money(jnum(c, 'working_buys'))]})
    else:
        cards.append({'label': 'Cash', 'value': '-', 'colour': 'muted', 'frame': 'border', 'lines': ['no cash event yet']})
    realized, unrealized = d.realized(), d.unrealized()
    total = realized + unrealized
    closed = [lane for lane in d.lanes if lane.state() == 'Closed']
    wins = sum(1 for lane in closed if lane.realized() > 0)
    cards.append({'label': 'P&L from fills and quotes', 'value': money(total, True), 'colour': 'up' if total >= 0 else 'down',
                  'frame': 'border',
                  'lines': ['realized ' + money(realized, True) + ', open ' + money(unrealized, True),
                            '%d held, %d working orders' % (d.held(), d.working()),
                            '%d closed (%d won)' % (len(closed), wins)]})
    # Health: live, the kill files say whether the switch is on now (an unkill leaves no ledger line)
    value, vc, frame = 'running', 'up', 'border'
    lines = ['%d cycles, %d errors (%d counted)' % (d.cycles, d.errors, d.counted_errors)]
    killed, kill_text = d.kill_secs >= 0, d.kill_reason
    if vs.cursor < 0 and today:
        mk = read_kill_file(vs.data.root / 'trading' / f'KILL_{vs.data.mode}')
        ak = read_kill_file(vs.data.root / 'trading' / 'KILL')
        killed = mk.present or ak.present
        if killed:
            kill_text = mk.reason if mk.present else 'every mode: ' + ak.reason
        elif d.kill_secs >= 0:
            lines.append('kill at ' + clock_text(d.kill_secs, False) + ' removed')
    if killed:
        value = 'KILL ' + clock_text(d.kill_secs, False) if d.kill_secs >= 0 else 'KILL'
        vc = frame = 'down'
        lines.append(kill_text)
    elif d.flatten_secs >= 0:
        value, vc = 'flattened ' + clock_text(d.flatten_secs, False), 'warn'
        lines.append(d.flatten_reason)
    elif d.cycles == 0:
        value, vc = 'not started', 'muted'
    if d.last_error_secs >= 0:
        lines.append('last error ' + clock_text(d.last_error_secs, False) + ': ' + d.last_error)
    cards.append({'label': 'Trader', 'value': value, 'colour': vc, 'frame': frame, 'lines': lines})
    return cards


def dump(root, api: str, mode: str, day: str, at_secs: int = -1, side: str = 'long', quote_root=None) -> tuple[int, str]:
    """(rc, text): the lanes as text, the same as `osa_trader_flow --dump` (rc 1 and an error without a file)."""
    data = TraderSource()
    data.open(root, api, mode, day, side, quote_root)
    if not data.file_exists():
        return 1, 'ERROR - No trader file: %s\n' % data.path()
    d = TraderDay().build(data.events, at_secs, data.quotes.series)
    out = ['%s %s: %d events to %s, %d tickers, %d cycles, %d errors (%d counted)%s%s' % (
        mode, day, d.events_used, clock_text(d.last_event_secs), len(d.lanes), d.cycles, d.errors, d.counted_errors,
        ', KILL ' + clock_text(d.kill_secs) + ' ' + d.kill_reason if d.kill_secs >= 0 else '',
        ', flattened ' + clock_text(d.flatten_secs) if d.flatten_secs >= 0 else '')]
    if isinstance(d.goal, dict):
        g = d.goal
        out.append('goal: today %s, period %s, remaining %s, entries left %.0f' % (
            money(jnum(g, 'today_pnl'), True), money(jnum(g, 'period_pnl'), True), money(jnum(g, 'remaining')),
            jnum(g, 'entries_left')))
    out.append('P&L from fills: realized %s, open %s' % (money(d.realized(), True), money(d.unrealized(), True)))
    out.append('%-6s %-10s %-18s %8s %8s %8s %8s %10s %10s  %s' % (
        'Ticker', 'State', 'Entry/exit', 'Bought', 'AvgBuy', 'Sold', 'AvgSell', 'Realized', 'Open', 'Orders'))
    for lane in d.lanes:
        modes = (lane.entry_mode or '-') + ('/' + lane.exit_mode if lane.exit_mode else '')
        if lane.slot_label():
            modes += ' ' + lane.slot_label()
        orders = ''
        for o in lane.orders:
            orders += o.leg + ':' + o.status[:4]
            if o.filled_qty > 0:
                orders += '(%.0f)' % o.filled_qty
            orders += ' '
        if not lane.orders and lane.refusals:
            orders = 'refused x%d: %s' % (lane.refusals, lane.last_refusal)
        out.append('%-6s %-10s %-18s %8.0f %8.2f %8.0f %8.2f %10.2f %10.2f  %s' % (
            lane.ticker, lane.state(), modes, lane.bought(), lane.avg_buy(), lane.sold(), lane.avg_sell(),
            lane.realized(), lane.unrealized(), orders))
    return 0, '\n'.join(out) + '\n'


# ----------------------------------------------------------- #
# Human controls files (broker/human.py reads them; cpp/osamon/human_controls)
# ----------------------------------------------------------- #

def human_dir(root, api: str, mode: str) -> Path:
    from .broker import human
    return human.human_dir(Path(root) / 'trading' / api / mode)


def _empty_controls(day: str) -> dict:
    return {'day': day, 'pause_entries': {'all': False, 'pre': False, 'regular': False, 'post': False, 'reason': ''},
            'tickers': {}}


def load_human_controls(hdir, day: str) -> dict:
    """The day's controls: the file's when it is for `day`, else an empty set for `day`."""
    doc = _read_json(Path(hdir) / 'controls.json')
    if not isinstance(doc, dict) or not isinstance(doc.get('day'), str) or doc['day'][:10] != day:
        return _empty_controls(day)
    base = _empty_controls(day)
    if isinstance(doc.get('pause_entries'), dict):
        base['pause_entries'].update(doc['pause_entries'])
    if isinstance(doc.get('tickers'), dict):
        base['tickers'] = doc['tickers']
    return base


def _write_atomic(path: Path, text: str) -> str:
    """'' or the error: a temporary file and a rename, so the trader never reads half a file."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + '.tmp%d' % os.getpid())
        tmp.write_text(text)
        os.replace(tmp, path)
        return ''
    except OSError as error:
        return f'cannot write {path}: {error}'


def _now(clock=None) -> datetime.datetime:
    return clock() if clock else datetime.datetime.now()


def save_human_controls(hdir, doc: dict, clock=None) -> str:
    out = dict(doc)
    out['updated'] = _now(clock).strftime('%Y-%m-%dT%H:%M:%S')
    out['by'] = 'osa_monitor'
    return _write_atomic(Path(hdir) / 'controls.json',
                         json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False) + '\n')


def write_human_command(hdir, ticker: str, action: str, reason: str, extra: dict | None = None,
                        clock=None) -> tuple[str, str]:
    """(id, error): commands/<id>.json for cancel_buys, sell_now, cancel_order, reprice_buy or raise_stop."""
    now = _now(clock)
    if now.tzinfo is None:
        now = now.astimezone()
    cid = 'h' + now.strftime('%Y%m%d%H%M%S') + ticker + action[:1] + '%04x' % ((int.from_bytes(os.urandom(2), 'big')
                                                                              ^ os.getpid()) & 0xffff)
    tz = now.strftime('%z')
    if len(tz) == 5:
        tz = tz[:3] + ':' + tz[3:]
    cmd = {'id': cid, 'ticker': ticker, 'action': action, 'reason': reason,
           'time': now.strftime('%Y-%m-%dT%H:%M:%S') + tz, 'by': 'osa_monitor'}
    cmd.update(extra or {})
    return cid, _write_atomic(Path(hdir) / 'commands' / f'{cid}.json', jdump(cmd) + '\n')


def human_summary(doc: dict) -> str:
    out = ''
    p = doc.get('pause_entries') or {}
    paused = ', '.join(k for k in ('all', 'pre', 'regular', 'post') if p.get(k) is True)
    if paused:
        out += 'entries paused: ' + paused
    for ticker, c in (doc.get('tickers') or {}).items():
        if not isinstance(c, dict):
            continue
        s = 'blocked' if c.get('block') is True else ''
        f, o = c.get('size_factor', 1.0), c.get('buy_offset_pct', 0.0)
        f = f if is_num(f) else 1.0
        o = o if is_num(o) else 0.0
        if f < 1:
            s += ('' if not s else ', ') + 'size x%.2g' % f
        if o != 0:
            s += ('' if not s else ', ') + 'buy %+.1f%%' % o
        if s:
            out += ('' if not out else '\n') + ticker + ': ' + s
    return out or 'none'


def trader_has_human_controls(osa_home) -> bool:
    """True when the checkout's trader reads the human controls (python/osa_sip/osa_sip/broker/human.py)."""
    return (Path(osa_home) / 'python' / 'osa_sip' / 'osa_sip' / 'broker' / 'human.py').exists()


def human_actions_file(root) -> Path:
    from .var_paths import pick
    return pick(Path(root) / 'db' / 'monitor' / 'human_actions.jsonl',
                Path(root) / 'var' / 'osa_monitor' / 'human_actions.jsonl')


def append_human_action(root, record: dict) -> bool:
    path = human_actions_file(root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a') as f:
            f.write(jdump(record) + '\n')
        return True
    except OSError:
        return False


def default_osa_home() -> str:
    """The osa_public checkout whose trader the Trader tab runs: $OSA_PUBLIC_REPO, else this file's checkout."""
    return os.environ.get('OSA_PUBLIC_REPO') or str(REPO)


# ----------------------------------------------------------- #
# The trader control (no Tk): commands, confirmations, files and records; the panel below draws it
# ----------------------------------------------------------- #

RETRY_MS = 2000
MAX_TRIES = 90
LOCK_BUSY = 'another trader run holds the lock'


@dataclass
class Action:
    label: str
    what: str
    args: tuple
    needs_reason: bool


ACTIONS = (
    Action('Stop new buys (kill)',
           'Trips this mode\'s kill switch: no new buys, every working entry order is cancelled. Exit orders '
           '(targets and stops) stay, so held positions are still managed. Stays until you remove it.',
           ('kill', '--mode', '@MODE', '--reason', '@REASON'), True),
    Action('Kill and sell everything',
           'Trips this mode\'s kill switch and flattens: cancels every order the trader owns, then sells every '
           'position it holds (market in the regular session, a limit just under the last price outside it).',
           ('kill', '--mode', '@MODE', '--flatten', '--reason', '@REASON'), True),
    Action('Flatten now (no kill)',
           'Cancels the trader\'s orders and sells what it holds, WITHOUT the kill switch: the next cycle can '
           'buy again from the current list. Use the kill buttons to stop buying too.',
           ('flatten', '--mode', '@MODE'), False),
    Action('Remove kill (resume)',
           'Clears this mode\'s kill switch: the next cycle trades again within the trader\'s own limits.',
           ('unkill', '--mode', '@MODE'), False),
    Action('Kill every mode',
           'Trips the every-mode kill switch (trading/KILL): no mode buys until it is removed. It cancels no '
           'orders; use the mode buttons for that.',
           ('kill', '--reason', '@REASON'), True),
    Action('Remove every-mode kill',
           'Clears the every-mode kill switch (trading/KILL). Each mode\'s own switch stays as it is.',
           ('unkill',), False),
)


class TraderControl:
    """What the Trader tab does, without the window: the command of an action and its confirmation text, the
    lock retry, the human controls files and the human_actions records."""

    def __init__(self, root, osa_home, mode, api: str = 'webull', core: str = '', clock=None):
        self.root, self.home, self.api, self.core = Path(root), str(osa_home), api, core
        self.mode = mode if callable(mode) else (lambda: mode)
        self.clock = clock
        self.reason = ''
        self.sent: list[list[str]] = []         # commands this window wrote: id, ticker, action, time

    def set_core(self, name: str, root, production: bool) -> None:
        self.core = '' if production else name
        self.root = Path(root)
        self.sent = []

    def now_iso(self) -> str:
        return _now(self.clock).strftime('%Y-%m-%dT%H:%M:%S')

    def today(self) -> str:
        return _now(self.clock).date().isoformat()

    def script(self) -> str:
        return self.home + '/automate/osa_trader.sh'

    # -- osa_trader.sh actions --
    def command(self, i: int) -> dict:
        """The argv, the shown command, the target and the confirmation text of action i."""
        a = ACTIONS[i]
        mode = self.mode()
        reason = self.reason or ('monitor' if a.needs_reason else '')
        reason = 'human: ' + reason
        argv, shown = [self.script()], self.script()
        uses_mode = '@MODE' in a.args
        args = list(a.args)
        if uses_mode and self.api != 'webull':
            args[1:1] = ['--api', self.api]
        if self.core:
            args[1:1] = ['--core', self.core]
        for arg in args:
            v = mode if arg == '@MODE' else (reason if arg == '@REASON' else arg)
            argv.append(v)
            shown += ' ' + ('"' + v + '"' if ' ' in v else v)
        b = find_broker(self.api)
        target = ('core ' + self.core + ': ' if self.core else '') + (
            (b[1] if b else self.api) + ' ' + ('LIVE (real money)' if mode == 'live' else mode) if uses_mode
            else 'every mode of every broker')
        text = a.label + '\n\nAccount: ' + target + '\n\n' + a.what + '\n\nCommand:\n' + shown
        return {'argv': argv, 'shown': shown, 'target': target, 'text': text, 'label': a.label,
                'mode': mode if uses_mode else 'all', 'reason': reason if a.needs_reason else '',
                'warn': mode == 'live' and uses_mode}

    def result_text(self, rc: int, out: str, err: str) -> str:
        """The panel's line for a finished run: stdout plus the trader's WARNING / ERROR lines of stderr."""
        text = out
        for line in err.splitlines():
            if 'WARNING' in line or 'ERROR' in line:
                text += line + '\n'
        text = text.rstrip('\n ')
        if LOCK_BUSY in out:
            text = 'gave up: the lock was busy for %d s' % (MAX_TRIES * RETRY_MS // 1000)
        return text

    def record_run(self, cmd: dict, rc: int, output: str, tries: int) -> bool:
        return append_human_action(self.root, {
            'time': self.now_iso(), 'action': cmd['label'], 'mode': cmd['mode'], 'reason': cmd['reason'],
            'command': cmd['argv'], 'rc': rc, 'output': output[:2000], 'tries': tries,
            'user': os.environ.get('USER', '')})

    def run(self, cmd: dict, runner=None, sleep=time.sleep) -> tuple[int, str, int]:
        """Runs a command to the end (the lock retry included); (rc, text, tries). The window runs it in the
        background with the same rules (run_once / result_text)."""
        runner = runner or run_once
        tries = 0
        while True:
            tries += 1
            rc, out, err = runner(cmd['argv'])
            if LOCK_BUSY in out and tries < MAX_TRIES:
                sleep(RETRY_MS / 1000)
                continue
            text = self.result_text(rc, out, err)
            self.record_run(cmd, rc, text, tries)
            return rc, text, tries

    # -- human controls --
    def human_path(self) -> Path:
        return human_dir(self.root, self.api, self.mode())

    def human_ok(self) -> bool:
        return trader_has_human_controls(self.home)

    def controls(self) -> dict:
        return load_human_controls(self.human_path(), self.today())

    def confirm_text(self, title: str, what: str) -> str:
        mode = self.mode()
        return (title + '\n\nAccount: ' + ('LIVE (real money)' if mode == 'live' else mode) + '\n\n' + what +
                '\n\nThe trader reads it in its next pass (about 30 s while something is held or working, '
                'else the next 5 minute cycle).\nFile: ' + str(self.human_path()))

    @staticmethod
    def pause_text(session: str, on: bool) -> tuple[str, str]:
        which = 'all sessions' if session == 'all' else f'the {session} session'
        what = ('No new entries in ' + which + ' today. Working buys, held positions and exits are left alone.' if on
                else 'New entries in ' + which + ' allowed again (within the trader\'s own limits).')
        return ('Pause new entries' if on else 'Resume new entries'), what

    def set_pause(self, session: str, on: bool) -> tuple[bool, str]:
        doc = self.controls()
        doc['pause_entries'][session] = on
        if on and self.reason:
            doc['pause_entries']['reason'] = self.reason
        error = save_human_controls(self.human_path(), doc, self.clock)
        self.record_human('pause_entries' if on else 'resume_entries', '', session, not error)
        which = 'all sessions' if session == 'all' else f'the {session} session'
        return not error, self.now_iso()[11:] + '  ' + ('pause ' if on else 'resume ') + which + (': ' + error if error else '')

    def set_ticker(self, ticker: str, key: str, value, what: str) -> tuple[bool, str]:
        doc = self.controls()
        t = doc['tickers'].get(ticker)
        if not isinstance(t, dict):
            t = {}
        t[key] = value
        if self.reason:
            t['reason'] = self.reason
        doc['tickers'][ticker] = t
        size, offset = t.get('size_factor', 1.0), t.get('buy_offset_pct', 0.0)
        if t.get('block') is not True and (not is_num(size) or size >= 1) and (not is_num(offset) or offset == 0):
            del doc['tickers'][ticker]          # a ticker back at its defaults leaves the file
        error = save_human_controls(self.human_path(), doc, self.clock)
        self.record_human('set_' + key, ticker, jdump(value), not error)
        return not error, self.now_iso()[11:] + '  ' + ticker + ': ' + what + (': ' + error if error else '')

    def send_command(self, ticker: str, action: str, extra: dict | None = None) -> tuple[bool, str, str]:
        cid, error = write_human_command(self.human_path(), ticker, action, self.reason, extra, self.clock)
        self.record_human(action, ticker, cid, not error)
        if not error:
            self.sent.append([cid, ticker, action, self.now_iso()])
        return not error, cid, self.now_iso()[11:] + '  ' + ticker + ': ' + action + (
            ' sent, waiting for the trader (' + cid + ')' if not error else ': ' + error)

    def record_human(self, action: str, ticker: str, detail: str, ok: bool) -> bool:
        return append_human_action(self.root, {
            'time': self.now_iso(), 'action': action, 'mode': self.mode(), 'ticker': ticker, 'detail': detail,
            'reason': self.reason, 'rc': 0 if ok else 1, 'file': str(self.human_path()),
            'user': os.environ.get('USER', '')})

    def command_rows(self, events: list) -> list[dict]:
        """Today's commands, newest first: this window's sent ones and the trader's human lines (done only when
        the ledger says so)."""
        rows, n = {}, 0
        for cid, ticker, action, when in self.sent:
            rows[cid] = {'time': when[11:16], 'ticker': ticker, 'action': action,
                         'status': 'sent, waiting for the trader', 'order': n}
            n += 1
        for ev in events:
            if ev.event != 'human':
                continue
            cid, status, result = jstr(ev.data, 'id'), jstr(ev.data, 'status'), jstr(ev.data, 'result')
            r = rows.get(cid)
            if r is None or not r['ticker']:
                r = {'time': ev.time[11:16] if len(ev.time) >= 16 else ev.time, 'ticker': ev.ticker,
                     'action': jstr(ev.data, 'action'), 'status': '', 'order': n}
                n += 1
                rows[cid] = r
            r['status'] = 'started (working)' if status == 'started' else status + (': ' + result if result else '')
        return sorted(rows.values(), key=lambda r: -r['order'])

    @staticmethod
    def order_stop(lane: Lane) -> float:
        stop = 0.0
        for o in lane.orders:
            if o.order_type == 'STOP_LOSS' and o.working():
                stop = max(stop, o.stop_price)
        if stop <= 0 and 'Stop_Exit' in lane.levels:
            stop = lane.levels['Stop_Exit']
        return stop


def run_once(argv: list[str], timeout: float = 600) -> tuple[int, str, str]:
    """One run of a trader command: (rc, stdout, stderr)."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.SubprocessError) as error:
        return 127, '', f'ERROR - could not start {argv[0]}: {error}'


def ticker_menu_items(tc: TraderControl, lane: Lane) -> list:
    """The right-click menu of a lane, as data: [(path, label, enabled, kind, args)], path '' (top) or a submenu
    name; kind is what selecting it does: ticker (set_ticker args), command (send_command args), reprice, stop."""
    ticker = lane.ticker
    held, working_buys = lane.held() > 0, lane.working_buys() > 0
    doc = tc.controls()
    t = doc['tickers'].get(ticker) if isinstance(doc['tickers'].get(ticker), dict) else {}
    blocked = t.get('block') is True
    size = t.get('size_factor', 1.0) if is_num(t.get('size_factor', 1.0)) else 1.0
    offset = t.get('buy_offset_pct', 0.0) if is_num(t.get('buy_offset_pct', 0.0)) else 0.0
    ok = tc.human_ok()
    items = [('', ticker + ('' if ok else ' (trader update needed)'), False, 'title', None), ('', '-', False, 'sep', None)]

    def add(path, label, enable, kind, args):
        items.append((path, label, enable and ok, kind, args))
    add('', 'Unblock new entries' if blocked else 'Block new entries today', True, 'ticker',
        (ticker, 'block', not blocked, 'allow new entries again' if blocked else 'no new entry today'))
    sizes, offsets = 'Size new entries down', 'Buy lower'
    for f in (0.75, 0.5, 0.25):
        add(sizes, 'x%.2g' % f + ('  (now)' if size == f else ''), size != f, 'ticker',
            (ticker, 'size_factor', f, 'new entries sized x%.2g' % f))
    add(sizes, 'back to full size', size < 1, 'ticker', (ticker, 'size_factor', 1.0, 'new entries at full size'))
    for o in (-0.5, -1.0, -2.0):
        add(offsets, '%.1f%%' % o + ('  (now)' if offset == o else ''), offset != o, 'ticker',
            (ticker, 'buy_offset_pct', o, 'new entry buys priced %.1f%% lower' % o))
    add(offsets, "back to the trader's price", offset != 0, 'ticker',
        (ticker, 'buy_offset_pct', 0.0, "new entry buys at the trader's price"))
    items.append(('', '-', False, 'sep', None))
    for o in lane.orders:
        if o.side != 'BUY' or o.purpose != 'entry' or not o.working():
            continue
        sub = 'Pending %s: buy %.0f @ %.2f' % (o.leg, o.quantity, o.limit_price)
        add(sub, 'Cancel this buy', True, 'command',
            (ticker, 'cancel_order', 'Cancels the pending buy %s (%.0f @ %.2f). The other orders stay.'
             % (o.leg, o.quantity, o.limit_price), {'order': o.client_order_id}))
        add(sub, 'Reprice lower...', o.order_type == 'LIMIT', 'reprice', (ticker, o.client_order_id, o.leg, o.limit_price))
    if held:
        stop, last = TraderControl.order_stop(lane), lane.last_price
        add('', 'Raise the stop... (now %.2f%s)' % (stop, ', last %.2f' % last if last > 0 else ''), True, 'stop',
            (ticker, stop, last))
    items.append(('', '-', False, 'sep', None))
    add('', 'Cancel working buys', working_buys, 'command',
        (ticker, 'cancel_buys', "Cancels the ticker's working entry buys now. It is not entered again today.", None))
    add('', 'Sell now', held, 'command',
        (ticker, 'sell_now', "Cancels the ticker's orders and sells what the trader holds with a marketable limit "
                             "order, kept marketable until it fills. Shares the trader did not buy are never sold.", None))
    return items


def reprice_check(price: float, limit: float) -> str:
    return '' if 0 < price < limit else 'A buy only moves lower.'


def stop_check(price: float, stop: float, last: float) -> str:
    return 'A stop only moves up, and stays under the last price.' if price <= stop or (last > 0 and price >= last) else ''


# ----------------------------------------------------------- #
# The window (Tk)
# ----------------------------------------------------------- #

PALETTE = {
    'bg': '#f6f5f1', 'surface': '#fcfcfb', 'surface2': '#f0efea', 'border': '#e2e0d8', 'text': '#0b0b0b',
    'text2': '#52514e', 'muted': '#8a8880', 'accent': '#2a78d6', 'up': '#0b7a0b', 'down': '#c0392b', 'warn': '#8a5a00',
    'live': '#d01010', 'held': '#d6efd6', 'working': '#dbe8f8', 'pre': '#eeecf4', 'post': '#f4eeea', 'grid': '#e6e4dd',
    'sell': '#e08a1e', 'human': '#8e44ad'}
PALETTE.update(buy=PALETTE['accent'], cancel=PALETTE['muted'], refused=PALETTE['muted'], stop=PALETTE['down'])
STATE_COLOURS = {'Held': 'up', 'Exiting': 'sell', 'Working': 'accent', 'Closed': 'text2', 'Candidate': 'warn'}

HEADER_HEIGHT = 124
ROW_HEIGHT = 34
TOP_HEIGHT = 26
COL_BASE = (64, 82, 130, 250, 230)
LEGEND = ('△ buy placed  ▲ filled  ▽ sell placed  ▼ sold  | cancel  □ replaced  '
          '○ mode  × refused  red bar: under stop  ◆ your command  (right-click a lane: controls)')


def _blend(c: str, base: str, alpha: float) -> str:
    a = [int(c[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(base[i:i + 2], 16) for i in (1, 3, 5)]
    return '#%02x%02x%02x' % tuple(round(x * alpha + y * (1 - alpha)) for x, y in zip(a, b))


def _tk():
    import tkinter as tk
    from tkinter import font as tkfont, simpledialog, ttk
    return tk, ttk, tkfont, simpledialog


def ask(parent, title: str, text: str, yes: str, no: str = 'Cancel', warn: bool = False) -> bool:
    """A confirmation with the whole text (and the command) in a read-only box; Cancel is the default."""
    tk, ttk, _f, _s = _tk()
    from .settings_gui import fill, text_widget
    dlg = tk.Toplevel(parent)
    dlg.title(title)
    dlg.transient(parent)
    head = ttk.Label(dlg, text=title, font=('TkDefaultFont', 12, 'bold'),
                     foreground=PALETTE['down'] if warn else PALETTE['text'])
    head.pack(anchor='w', padx=14, pady=(14, 6))
    frame, t = text_widget(dlg, height=min(24, 4 + text.count('\n') + len(text) // 80))
    t.configure(width=84)
    fill(t, [(text, None)])
    frame.pack(fill='both', expand=True, padx=14)
    result = {'yes': False}
    bar = ttk.Frame(dlg)
    bar.pack(fill='x', padx=14, pady=14)

    def done(v):
        result['yes'] = v
        dlg.destroy()
    no_b = ttk.Button(bar, text=no or 'OK', command=lambda: done(False))
    if yes:
        tk.Button(bar, text=yes, command=lambda: done(True), foreground='white',
                  background=PALETTE['down'] if warn else PALETTE['accent']).pack(side='right', padx=(8, 0))
    no_b.pack(side='right')
    dlg.bind('<Escape>', lambda _e: done(False))
    no_b.focus_set()
    dlg.wait_visibility()
    dlg.grab_set()
    parent.wait_window(dlg)
    return result['yes']


class Tooltip:
    def __init__(self, widget):
        self.widget, self.win, self.text = widget, None, ''

    def show(self, text: str, x: int, y: int):
        tk, _t, _f, _s = _tk()
        if text == self.text and self.win:
            self.win.geometry(f'+{x + 16}+{y + 16}')
            return
        self.hide()
        self.text = text
        self.win = tk.Toplevel(self.widget)
        self.win.wm_overrideredirect(True)
        tk.Label(self.win, text=text, justify='left', background='#ffffe8', relief='solid', borderwidth=1,
                 font=('TkFixedFont', 9)).pack()
        self.win.geometry(f'+{x + 16}+{y + 16}')

    def hide(self):
        if self.win:
            self.win.destroy()
        self.win, self.text = None, ''


class ControlPanel:
    """The Trader tab (trader_control.cpp TraderControlPanel) on top of a TraderControl."""

    def __init__(self, parent, app, tc: TraderControl):
        tk, ttk, _f, _s = _tk()
        from .settings_gui import text_widget
        self.app, self.tc = app, tc
        self.frame = f = ttk.Frame(parent, padding=6)
        ttk.Label(f, text='Trader control (human bias)', font=('TkDefaultFont', 10, 'bold')).pack(anchor='w')

        def label(t):
            ttk.Label(f, text=t, foreground=PALETTE['muted'], font=('TkDefaultFont', 8)).pack(anchor='w', pady=(6, 0))
        wrap = 330
        label("This broker and mode's kill switch")
        self.mode_kill = ttk.Label(f, text='', wraplength=wrap)
        self.mode_kill.pack(anchor='w', fill='x')
        label('Every-mode, every-broker kill switch (trading/KILL)')
        self.all_kill = ttk.Label(f, text='', wraplength=wrap)
        self.all_kill.pack(anchor='w', fill='x')
        label('Reason (recorded with the action)')
        self.reason = tk.StringVar()
        ttk.Entry(f, textvariable=self.reason).pack(fill='x')
        self.buttons = []
        for i, a in enumerate(ACTIONS):
            b = tk.Button(f, text=a.label, command=lambda i=i: self.ask_action(i),
                          foreground=PALETTE['down'] if i < 3 or i == 4 else PALETTE['text'])
            b.pack(fill='x', pady=(8 if i in (3, 4) else 2, 0))
            self.buttons.append(b)
        label('Pause new entries today (human bias)')
        row = ttk.Frame(f)
        row.pack(anchor='w')
        self.pause = {}
        for s in ('all', 'pre', 'regular', 'post'):
            v = tk.BooleanVar()
            cb = ttk.Checkbutton(row, text=s, variable=v, command=lambda s=s: self.set_pause(s))
            cb.pack(side='left', padx=(0, 6))
            self.pause[s] = (v, cb)
        label('Ticker controls (right-click a lane)')
        self.human_state = ttk.Label(f, text='none', wraplength=wrap, foreground=PALETTE['text2'])
        self.human_state.pack(anchor='w', fill='x')
        label("Commands today (done only when the trader's ledger says so)")
        self.commands = ttk.Treeview(f, columns=('time', 'ticker', 'action', 'status'), show='', height=4)
        for c, w in (('time', 46), ('ticker', 52), ('action', 90), ('status', 200)):
            self.commands.column(c, width=w, stretch=c == 'status')
        for tag in ('done', 'expired', 'wait'):
            self.commands.tag_configure(tag, foreground={'done': PALETTE['up'], 'expired': PALETTE['down'],
                                                         'wait': PALETTE['warn']}[tag])
        self.commands.pack(fill='x')
        self.human_note = ttk.Label(f, text='', foreground=PALETTE['warn'], font=('TkDefaultFont', 8))
        self.human_note.pack(anchor='w')
        self.busy = ttk.Label(f, text='', foreground=PALETTE['warn'])
        self.busy.pack(anchor='w', pady=4)
        lf, self.log = text_widget(f, height=7)
        self.log.configure(width=40, state='disabled')
        lf.pack(fill='both', expand=True)
        self.note = ttk.Label(f, text='Runs ' + tc.script(), foreground=PALETTE['muted'], font=('TkDefaultFont', 8),
                              wraplength=wrap)
        self.note.pack(anchor='w', pady=(4, 0))
        self.running = None       # (cmd, tries) while a command runs
        self._result = None
        self.update_state()

    def log_line(self, line: str, colour: str = 'text2'):
        self.log.configure(state='normal')
        self.log.tag_configure(colour, foreground=PALETTE[colour])
        self.log.insert('end', line + '\n', colour)
        self.log.see('end')
        self.log.configure(state='disabled')

    def update_state(self):
        tc = self.tc
        tc.reason = self.reason.get().strip()
        mode = tc.mode()
        m = read_kill_file(broker_own_dir(tc.root, tc.api) / f'KILL_{mode}')
        a = read_kill_file(tc.root / 'trading' / 'KILL')
        b = find_broker(tc.api)
        framework = b is not None and not b[2] and mode != 'dry_run'
        self.mode_kill.configure(text=((b[1] if b else tc.api) + ' ' + mode + ': ' +
                                       ('framework only (not built yet)' if framework else m.text())),
                                 foreground=PALETTE['down' if m.present else 'up'])
        self.all_kill.configure(text=a.text(), foreground=PALETTE['down' if a.present else 'up'])
        ok = tc.human_ok()
        doc = tc.controls()
        for s, (v, cb) in self.pause.items():
            on = doc['pause_entries'].get(s) is True
            if v.get() != on:
                v.set(on)
            cb.state(['!disabled'] if ok else ['disabled'])
        self.human_state.configure(text=human_summary(doc))
        self.human_note.configure(text='' if ok else 'Not read by the installed trader yet:\nno broker/human.py in '
                                                     + tc.home)

    def update_commands(self, events: list):
        rows = self.tc.command_rows(events)
        self.commands.delete(*self.commands.get_children())
        for r in rows:
            tag = 'done' if r['status'].startswith('done') else 'expired' if r['status'].startswith('expired') else 'wait'
            self.commands.insert('', 'end', values=(r['time'], r['ticker'], r['action'], r['status']), tags=(tag,))
        if not rows:
            self.commands.insert('', 'end', values=('none', '', '', ''))

    # -- osa_trader.sh --
    def ask_action(self, i: int):
        from tkinter import messagebox
        if self.running:
            return
        self.tc.reason = self.reason.get().strip()
        if not os.path.exists(self.tc.script()):
            messagebox.showerror('OSA trader control', 'The trader script is not there:\n' + self.tc.script(),
                                 parent=self.frame)
            return
        cmd = self.tc.command(i)
        if not ask(self.frame.winfo_toplevel(), 'Confirm trader action', cmd['text'], 'Run it', warn=cmd['warn']):
            return
        self.log_line(self.tc.now_iso()[11:] + '  ' + cmd['label'] + ' (' + cmd['target'] + ')', 'text')
        self.running = [cmd, 0]
        self._start()

    def _start(self):
        cmd = self.running[0]
        self.running[1] += 1
        tries = self.running[1]
        for b in self.buttons:
            b.configure(state='disabled')
        self.busy.configure(text='running...' if tries == 1 else 'a trader run holds the lock: try %d' % tries)
        self._result = None

        def work():
            self._result = run_once(cmd['argv'])
        threading.Thread(target=work, daemon=True).start()
        self.frame.after(200, self._poll)

    def _poll(self):
        if self._result is None:
            self.frame.after(200, self._poll)
            return
        rc, out, err = self._result
        cmd, tries = self.running
        if LOCK_BUSY in out and tries < MAX_TRIES:
            self.frame.after(RETRY_MS, self._start)
            return
        self.running = None
        self.busy.configure(text='')
        for b in self.buttons:
            b.configure(state='normal')
        text = self.tc.result_text(rc, out, err)
        self.log_line(('done: ' if rc == 0 else 'rc %d: ' % rc) + (text or '(no output)'), 'up' if rc == 0 else 'down')
        self.tc.record_run(cmd, rc, text, tries)
        self.update_state()
        self.app.poll_now()

    # -- human controls --
    def confirm(self, title: str, what: str) -> bool:
        return ask(self.frame.winfo_toplevel(), 'Confirm human control', self.tc.confirm_text(title, what), 'Apply',
                   warn=self.tc.mode() == 'live')

    def set_pause(self, session: str):
        on = self.pause[session][0].get()
        self.tc.reason = self.reason.get().strip()
        title, what = self.tc.pause_text(session, on)
        if self.tc.human_ok() and self.confirm(title, what):
            ok, line = self.tc.set_pause(session, on)
            self.log_line(line, 'up' if ok else 'down')
        self.update_state()

    def ticker_menu(self, lane: Lane, x: int, y: int):
        tk, _t, _f, simpledialog = _tk()
        from tkinter import messagebox
        tc = self.tc
        tc.reason = self.reason.get().strip()
        top = self.frame.winfo_toplevel()
        menu = tk.Menu(top, tearoff=False)
        subs = {}

        def do(kind, args):
            tc.reason = self.reason.get().strip()
            if kind == 'ticker':
                ticker, key, value, what = args
                if self.confirm(ticker + ': ' + what, what + ' (today only; never more size or a looser limit).'):
                    ok, line = tc.set_ticker(ticker, key, value, what)
                    self.log_line(line, 'up' if ok else 'down')
                self.update_state()
            elif kind == 'command':
                ticker, action, what, extra = args
                if self.confirm(ticker + ': ' + action.replace('_', ' '), what):
                    ok, _cid, line = tc.send_command(ticker, action, extra)
                    self.log_line(line, 'text2' if ok else 'down')
            elif kind == 'reprice':
                ticker, cid, leg, limit = args
                v = simpledialog.askstring('Reprice buy', 'New limit for %s (under %.2f):' % (leg, limit),
                                           initialvalue='%.2f' % (limit * 0.99), parent=top)
                try:
                    p = float(v) if v else None
                except ValueError:
                    p = None
                if p is None:
                    return
                if reprice_check(p, limit):
                    messagebox.showinfo('Reprice buy', reprice_check(p, limit), parent=top)
                    return
                do('command', (ticker, 'reprice_buy', 'Moves the pending buy %s from %.2f to %.2f.' % (leg, limit, p),
                               {'order': cid, 'price': p}))
            elif kind == 'stop':
                ticker, stop, last = args
                v = simpledialog.askstring(
                    'Raise stop', 'New stop for %s (above %.2f%s):' % (ticker, stop, ', under the last %.2f' % last
                                                                      if last > 0 else ''),
                    initialvalue='%.2f' % ((stop + last) / 2 if last > 0 else stop * 1.01), parent=top)
                try:
                    p = float(v) if v else None
                except ValueError:
                    p = None
                if p is None:
                    return
                if stop_check(p, stop, last):
                    messagebox.showinfo('Raise stop', stop_check(p, stop, last), parent=top)
                    return
                do('command', (ticker, 'raise_stop', 'Raises the stop from %.2f to %.2f (the resting stop orders are '
                                                     'replaced; the watched stop moves too).' % (stop, p), {'price': p}))
        for path, label, enabled, kind, args in ticker_menu_items(tc, lane):
            if path and path not in subs:       # a submenu sits where its first item comes
                subs[path] = tk.Menu(menu, tearoff=False)
                menu.add_cascade(label=path, menu=subs[path])
            m = subs[path] if path else menu
            if kind == 'sep':
                m.add_separator()
            elif kind == 'title':
                m.add_command(label=label, state='disabled')
            else:
                m.add_command(label=label, state='normal' if enabled else 'disabled',
                              command=lambda k=kind, a=args: do(k, a))
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()


class App:
    """The window (FlowFrame of osa_trader_flow.cpp)."""

    def __init__(self, opt: dict):
        tk, ttk, tkfont, _s = _tk()
        from .window_icon import set_window_icon
        self.opt = dict(opt)
        self.vs = ViewState()
        self.vs.night = self.opt['side'] == 'night'
        self.root = root = tk.Tk(className=WM_CLASS)
        set_window_icon(root)
        from .legal_notices import add_legal_menu
        add_legal_menu(root)   # Help > About / Legal Notices
        root.title(TITLE)
        root.configure(background=PALETTE['bg'])
        self.f_small = tkfont.Font(family='TkDefaultFont', size=8)
        self.f_head = tkfont.Font(family='TkDefaultFont', size=8, weight='bold')
        self.f_body = tkfont.Font(family='TkDefaultFont', size=9)
        self.f_bold = tkfont.Font(family='TkDefaultFont', size=10, weight='bold')
        self.f_big = tkfont.Font(family='TkDefaultFont', size=13, weight='bold')
        self.col_scale = max(1.0, self.f_body.measure('Cancelled') / 55.0)
        # 1600 x 960 at the default font, wider with a bigger one (the columns grow with it); a small screen: all of it
        want_w, want_h = int(1600 * self.col_scale), 960
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        if want_w >= sw - 20 or want_h >= sh - 20:
            try:
                root.attributes('-zoomed', True)
            except tk.TclError:
                root.geometry(f'{sw}x{sh}+0+0')
        else:
            root.geometry('%dx%d+%d+%d' % (want_w, want_h, (sw - want_w) // 2, (sh - want_h) // 2))
        self.filter = 0
        self.tooltip = None
        self.cores = load_cores(self.opt['main_root'])

        self.header = tk.Canvas(root, height=HEADER_HEIGHT, background=PALETTE['bg'], highlightthickness=0)
        self.header.pack(fill='x')
        bar = ttk.Frame(root)
        bar.pack(fill='x', pady=4)
        ttk.Label(bar, text='Core').pack(side='left', padx=(10, 4))
        self.core_v = tk.StringVar()
        core_cb = ttk.Combobox(bar, textvariable=self.core_v, state='readonly', width=26,
                               values=[c.label() for c in self.cores])
        core_cb.pack(side='left')
        cur = find_core(self.opt['main_root'], self.opt['core'])
        self.core_v.set(cur.label())
        core_cb.bind('<<ComboboxSelected>>', lambda _e: self.on_core())
        ttk.Label(bar, text='Broker').pack(side='left', padx=(12, 4))
        self.broker_v = tk.StringVar()
        names = [t + ('' if built else ' (framework)') for _a, t, built in BROKERS]
        broker_cb = ttk.Combobox(bar, textvariable=self.broker_v, state='readonly', width=22, values=names)
        broker_cb.pack(side='left')
        self.broker_v.set(next((n for n, b in zip(names, BROKERS) if b[0] == self.opt['api']), names[0]))
        broker_cb.bind('<<ComboboxSelected>>', lambda _e: self.on_broker(names.index(self.broker_v.get())))
        self.side_v = tk.StringVar(value={'short': 'Short', 'night': 'Overnight'}.get(self.opt['side'], 'Long'))
        side_cb = ttk.Combobox(bar, textvariable=self.side_v, state='readonly', width=10,
                               values=['Long', 'Short', 'Overnight'])
        side_cb.pack(side='left', padx=(6, 0))
        side_cb.bind('<<ComboboxSelected>>', lambda _e: self.on_side())
        ttk.Label(bar, text='Mode').pack(side='left', padx=(12, 4))
        self.mode_v = tk.StringVar(value=self.opt['mode'])
        mode_cb = ttk.Combobox(bar, textvariable=self.mode_v, state='readonly', width=12, values=MODES)
        mode_cb.pack(side='left')
        mode_cb.bind('<<ComboboxSelected>>', lambda _e: self.on_mode())
        ttk.Label(bar, text='Day').pack(side='left', padx=(12, 4))
        self.day_v = tk.StringVar()
        self.day_cb = ttk.Combobox(bar, textvariable=self.day_v, state='readonly', width=12)
        self.day_cb.pack(side='left')
        self.day_cb.bind('<<ComboboxSelected>>', lambda _e: self.on_day())
        self.live_v = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text='Live', variable=self.live_v, command=self.on_live).pack(side='left', padx=(12, 0))
        self.slider = ttk.Scale(bar, from_=self.vs.tl_start() // 60, to=self.vs.tl_end() // 60, orient='horizontal',
                                command=self.on_slider)
        self.slider.pack(side='left', fill='x', expand=True, padx=(8, 0))
        self.time_l = ttk.Label(bar, text='--:--', width=8)
        self.time_l.pack(side='left', padx=6)
        self.filter_v = tk.StringVar(value=FILTERS[0])
        filt = ttk.Combobox(bar, textvariable=self.filter_v, state='readonly', width=20, values=FILTERS)
        filt.pack(side='left', padx=10)
        filt.bind('<<ComboboxSelected>>', lambda _e: self.on_filter())
        ttk.Label(root, text=LEGEND, foreground=PALETTE['muted']).pack(anchor='w', padx=10, pady=(0, 4))

        self.status = ttk.Frame(root)
        self.status.pack(side='bottom', fill='x')
        self.status_l = ttk.Label(self.status, text='')
        self.status_l.pack(side='left', padx=6)
        self.status_r = ttk.Label(self.status, text='')
        self.status_r.pack(side='right', padx=6)

        body = ttk.Frame(root)
        body.pack(fill='both', expand=True)
        self.control = None
        if self.opt['control']:
            side = ttk.Notebook(body, width=360)
            side.pack(side='right', fill='y', padx=(4, 0))
            tc = TraderControl(cur.root, self.opt['osa_home'], lambda: self.opt['mode'], self.opt['api'])
            tc.set_core(cur.name, cur.root, cur.production)
            self.control = ControlPanel(side, self, tc)
            side.add(self.control.frame, text='Trader')
        split = ttk.PanedWindow(body, orient='vertical')
        split.pack(side='left', fill='both', expand=True)
        lanes = ttk.Frame(split)
        self.lanes_top = tk.Canvas(lanes, height=TOP_HEIGHT, background=PALETTE['surface2'], highlightthickness=0)
        self.lanes_top.pack(fill='x')
        holder = ttk.Frame(lanes)
        holder.pack(fill='both', expand=True)
        self.lanes = tk.Canvas(holder, background=PALETTE['surface'], highlightthickness=0,
                               yscrollincrement=ROW_HEIGHT)
        sb = ttk.Scrollbar(holder, orient='vertical', command=self.lanes.yview)
        self.lanes.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        self.lanes.pack(side='left', fill='both', expand=True)
        split.add(lanes, weight=65)
        ev = ttk.Frame(split)
        self.events = ttk.Treeview(ev, columns=('time', 'event', 'ticker', 'detail'), show='headings')
        for c, h, w in (('time', 'Time', 80), ('event', 'Event', 170), ('ticker', 'Ticker', 70), ('detail', 'Detail', 900)):
            self.events.heading(c, text=h)
            self.events.column(c, width=w, stretch=c == 'detail', anchor='w')
        self.events.tag_configure('err', foreground=PALETTE['down'])
        self.events.tag_configure('fill', foreground=PALETTE['up'])
        self.events.tag_configure('refused', foreground=PALETTE['muted'])
        esb = ttk.Scrollbar(ev, orient='vertical', command=self.events.yview)
        self.events.configure(yscrollcommand=esb.set)
        esb.pack(side='right', fill='y')
        self.events.pack(fill='both', expand=True)
        split.add(ev, weight=35)

        self.header.bind('<Configure>', lambda _e: self.draw_header())
        self.lanes.bind('<Configure>', lambda _e: self.draw_lanes())
        self.lanes.bind('<Motion>', self.on_motion)
        self.lanes.bind('<Leave>', lambda _e: self.tooltip and self.tooltip.hide())
        self.lanes.bind('<Button-1>', self.on_click)
        self.lanes.bind('<Button-3>', self.on_menu)
        self.lanes.bind('<Button-4>', lambda _e: self.lanes.yview_scroll(-1, 'units'))
        self.lanes.bind('<Button-5>', lambda _e: self.lanes.yview_scroll(1, 'units'))
        self.tooltip = Tooltip(self.lanes)

        self.load_days()
        self.vs.following_today = not self.opt['day']
        self.open_day(self.opt['day'] or self.vs.flow_today())
        self.set_time(self.opt['at_secs'] if self.opt['at_secs'] >= 0 else -1)
        self.ticks = 0
        root.after(1000, self.on_timer)

    # -- geometry --
    def col_w(self, i: int) -> int:
        return int(COL_BASE[i] * self.col_scale)

    def timeline_left(self) -> int:
        return 8 + sum(self.col_w(i) for i in range(5))

    def tl_width(self) -> int:
        return max(200, self.lanes.winfo_width() - self.timeline_left() - 12)

    def time_x(self, secs: int, left: int, width: int) -> int:
        s0, s1 = self.vs.tl_start(), self.vs.tl_end()
        secs = min(max(secs, s0), s1)
        return left + int((secs - s0) / (s1 - s0) * width)

    def fit(self, s: str, width: int, font) -> str:
        if font.measure(s) <= width:
            return s
        while s and font.measure(s + '...') > width:
            s = s[:-1]
        return s + '...'

    # -- drawing --
    def draw_header(self):
        c, P = self.header, PALETTE
        c.delete('all')
        width = max(c.winfo_width(), 800)
        pad, y, h, n = 10, 8, HEADER_HEIGHT - 16, 5
        w = max(150, (width - pad * (n + 1)) // n)
        x = pad
        for i, card in enumerate(header_cards(self.vs)):
            frame = P[card['frame']]
            c.create_rectangle(x, y, x + w, y + h, outline=frame, width=1 if card['frame'] == 'border' else 2,
                               fill=P['surface'])
            c.create_text(x + 10, y + 6, text=card['label'], anchor='nw', fill=P['muted'], font=self.f_small)
            c.create_text(x + 10, y + 20, text=self.fit(card['value'], w - 20, self.f_big), anchor='nw',
                          fill=P[card['colour']], font=self.f_big)
            ly = y + 46
            for j, line in enumerate(card['lines']):
                colour = P[card.get('fresh', 'text2')] if i == 0 and j == 0 else P['text2']
                c.create_text(x + 10, ly, text=self.fit(line, w - 20, self.f_small), anchor='nw', fill=colour,
                              font=self.f_small)
                ly += 15
            x += w + pad

    def draw_mark(self, c, m: LaneMark, x: int, cy: int):
        P = PALETTE
        k = m.kind
        if k == MARK_REFUSED:
            c.create_line(x - 3, cy - 3, x + 4, cy + 4, fill=P['refused'])
            c.create_line(x - 3, cy + 3, x + 4, cy - 4, fill=P['refused'])
        elif k in (MARK_CANDIDATE, MARK_EXIT_MODE):
            c.create_oval(x - 4, cy - 4, x + 4, cy + 4, outline=P['warn'])
        elif k in (MARK_BUY_PLACED, MARK_SELL_PLACED):
            col = P['buy'] if k == MARK_BUY_PLACED else P['sell']
            pts = (x, cy - 6, x - 5, cy + 4, x + 5, cy + 4) if k == MARK_BUY_PLACED else (x, cy + 6, x - 5, cy - 4, x + 5, cy - 4)
            c.create_polygon(*pts, outline=col, fill='')
        elif k in (MARK_BUY_FILLED, MARK_SELL_FILLED):
            col = P['buy'] if k == MARK_BUY_FILLED else P['sell']
            pts = (x, cy - 7, x - 6, cy + 5, x + 6, cy + 5) if k == MARK_BUY_FILLED else (x, cy + 7, x - 6, cy - 5, x + 6, cy - 5)
            c.create_polygon(*pts, outline=col, fill=col)
        elif k == MARK_CANCEL:
            c.create_line(x, cy - 6, x, cy + 6, fill=P['cancel'], width=2)
        elif k == MARK_REPLACED:
            c.create_rectangle(x - 3, cy - 3, x + 4, cy + 4, outline=P['accent'])
        elif k == MARK_STOP:
            c.create_line(x, cy - 9, x, cy + 9, fill=P['stop'], width=3)
        elif k == MARK_HUMAN:
            c.create_polygon(x, cy - 7, x + 6, cy, x, cy + 7, x - 6, cy, outline=P['human'], fill=P['human'])

    def draw_lanes(self):
        c, top, P, vs = self.lanes, self.lanes_top, PALETTE, self.vs
        d = vs.day
        c.delete('all')
        top.delete('all')
        width = max(c.winfo_width(), 600)
        left, tl_w = self.timeline_left(), self.tl_width()
        full = max(len(d.lanes) * ROW_HEIGHT + 4, c.winfo_height())
        c.configure(scrollregion=(0, 0, width, full))
        if vs.night:
            morning = self.time_x(28 * 3600, left, tl_w)
            c.create_rectangle(left, 0, morning, full, fill=P['post'], outline='')
            c.create_rectangle(morning, 0, left + tl_w, full, fill=P['pre'], outline='')
        else:
            pre_end, post_start = self.time_x(9 * 3600 + 1800, left, tl_w), self.time_x(16 * 3600, left, tl_w)
            c.create_rectangle(left, 0, pre_end, full, fill=P['pre'], outline='')
            c.create_rectangle(post_start, 0, left + tl_w, full, fill=P['post'], outline='')
        for hr in range(vs.tl_start() // 3600, vs.tl_end() // 3600 + 1):
            x = self.time_x(hr * 3600, left, tl_w)
            c.create_line(x, 0, x, full, fill=P['grid'])
        end = vs.cursor_or_now()
        y = 0
        for lane in d.lanes:
            if lane.ticker == vs.selected:
                c.create_rectangle(0, y, left, y + ROW_HEIGHT, fill=P['surface2'], outline='')
            c.create_line(0, y + ROW_HEIGHT - 1, width, y + ROW_HEIGHT - 1, fill=P['border'])
            cy = y + ROW_HEIGHT // 2
            x = 8
            c.create_text(x, cy, text=lane.ticker, anchor='w', fill=P['text'], font=self.f_bold)
            x += self.col_w(0)
            col = P[STATE_COLOURS.get(lane.state(), 'muted')]
            st = lane_state_text(lane)
            pw = self.f_small.measure(st) + 14
            c.create_rectangle(x, cy - 9, x + pw, cy + 9, outline=col, fill=_blend(col, P['surface'], 40 / 255))
            c.create_text(x + 7, cy, text=st, anchor='w', fill=col, font=self.f_small)
            x += self.col_w(1)
            c.create_text(x, cy, text=self.fit(lane_modes(lane), self.col_w(2) - 8, self.f_body), anchor='w',
                          fill=P['text2'], font=self.f_body)
            x += self.col_w(2)
            pos, pc = lane_position(lane)
            c.create_text(x, cy, text=self.fit(pos, self.col_w(3) - 8, self.f_body), anchor='w', fill=P[pc],
                          font=self.f_body)
            x += self.col_w(3)
            c.create_text(x, cy, text=self.fit(levels_text(lane), self.col_w(4) - 8, self.f_small), anchor='w',
                          fill=P['muted'], font=self.f_small)
            working, held = lane_spans(lane, end)
            if working:
                x1, x2 = self.time_x(working[0], left, tl_w), self.time_x(working[1], left, tl_w)
                c.create_rectangle(x1, cy - 4, x1 + max(2, x2 - x1), cy + 4, fill=P['working'], outline='')
            if held:
                x1, x2 = self.time_x(held[0], left, tl_w), self.time_x(held[1], left, tl_w)
                c.create_rectangle(x1, cy - 7, x1 + max(2, x2 - x1), cy + 7, fill=P['held'], outline='')
            for m in lane.marks:
                self.draw_mark(c, m, self.time_x(m.secs, left, tl_w), cy)
            y += ROW_HEIGHT
        self.draw_now()
        if not d.lanes:
            c.create_text(16, 16, anchor='nw', fill=P['muted'], font=self.f_body,
                          text='No ticker events yet' if vs.data.file_exists() else 'No trader file: ' + vs.data.path())
        # column titles and hours (a fixed strip the rows scroll under)
        top.create_line(0, TOP_HEIGHT - 1, width, TOP_HEIGHT - 1, fill=P['border'])
        x = 8
        for i, t in enumerate(('Ticker', 'State', 'Entry / exit', 'Position', 'Levels')):
            top.create_text(x, 6, text=t, anchor='nw', fill=P['text2'], font=self.f_head)
            x += self.col_w(i)
        h0, h1 = vs.tl_start() // 3600, vs.tl_end() // 3600
        step = 2 if tl_w < 700 else 1
        while step < 8 and tl_w * step / max(1, h1 - h0) < self.f_small.measure('20:00') + 6:
            step *= 2                   # a narrow timeline (a big font): fewer labels, never on top of each other
        for hr in range(h0, h1 + 1, step):
            hx = self.time_x(hr * 3600, left, tl_w)
            label = '%d:00' % (hr % 24)
            lw = self.f_small.measure(label)
            if hr in (h0, h1) and tl_w < 900:
                continue
            lx = hx + 2 if hr == h0 else (hx - lw - 2 if hr == h1 else hx - lw // 2)
            top.create_text(lx, 7, text=label, anchor='nw', fill=P['muted'], font=self.f_small)

    def draw_now(self):
        c, vs = self.lanes, self.vs
        c.delete('now')
        t = vs.cursor_or_now()
        if vs.tl_start() <= t <= vs.tl_end():
            x = self.time_x(t, self.timeline_left(), self.tl_width())
            full = max(len(vs.day.lanes) * ROW_HEIGHT + 4, c.winfo_height())
            c.create_line(x, 0, x, full, fill=PALETTE['warn' if vs.cursor >= 0 else 'accent'], dash=(4, 3), tags='now')

    def draw_events(self):
        t = self.events
        t.delete(*t.get_children())
        evs = self.vs.data.events
        for i in event_rows(self.vs, self.filter):
            ev = evs[i]
            t.insert('', 'end', values=(clock_text(ev.secs), ev.event, ev.ticker, event_detail(ev)),
                     tags=(event_tag(ev),) if event_tag(ev) else ())

    def update_status(self):
        vs = self.vs
        self.status_l.configure(text=vs.data.path() + ('   showing ' + vs.selected if vs.selected else ''))
        self.status_r.configure(text='%d events, %d quoted tickers, read only' % (len(vs.data.events),
                                                                                   len(vs.data.quotes.series)))

    def redraw(self, rebuild: bool = True):
        vs = self.vs
        if rebuild:
            vs.rebuild()
        live = vs.data.mode == 'live'
        self.root.title('%s - %s - %s' % (TITLE, 'LIVE' if live else vs.data.mode, vs.data.day))
        if vs.cursor < 0:
            self._set_slider(min(vs.tl_end(), max(vs.tl_start(), vs.cursor_or_now())) // 60)
        self.time_l.configure(text='live' if vs.cursor < 0 else clock_text(vs.cursor, False))
        self.draw_header()
        self.draw_lanes()
        self.draw_events()
        self.update_status()

    # -- data --
    def load_days(self):
        days = trader_days(self.opt['root'], self.opt['api'], self.opt['mode'], self.opt['side'])
        today = self.vs.flow_today()
        if today not in days:
            days.insert(0, today)
        self.days = days
        self.day_cb.configure(values=days)

    def open_day(self, day: str = ''):
        day = day or self.vs.data.day or self.vs.flow_today()
        o = self.opt
        self.vs.data.open(o['root'], o['api'], o['mode'], day, o['side'], o['main_root'])
        if day not in self.days:
            self.days.insert(0, day)
            self.day_cb.configure(values=self.days)
        self.day_v.set(day)
        self.vs.selected = ''
        self.redraw(True)

    def _set_slider(self, minute: int):
        self._sliding = True
        self.slider.set(minute)
        self._sliding = False

    def set_time(self, secs: int):
        self.vs.cursor = secs
        self.live_v.set(secs < 0)
        if secs >= 0:
            self._set_slider(secs // 60)
        self.redraw(True)

    def poll_now(self):
        if self.vs.data.poll():
            self.redraw(True)

    # -- events --
    def on_slider(self, value):
        if getattr(self, '_sliding', False):
            return
        secs = int(float(value)) * 60
        if secs != self.vs.cursor:
            self.set_time(secs)

    def on_live(self):
        self.set_time(-1 if self.live_v.get() else int(float(self.slider.get())) * 60)

    def on_filter(self):
        self.filter = FILTERS.index(self.filter_v.get())
        self.draw_events()

    def on_mode(self):
        self.opt['mode'] = self.mode_v.get()
        self.load_days()
        self.open_day()
        if self.control:
            self.control.update_state()

    def on_day(self):
        d = self.day_v.get()
        self.vs.following_today = d == self.vs.flow_today()
        self.open_day(d)

    def on_core(self):
        c = next(c for c in self.cores if c.label() == self.core_v.get())
        self.opt['core'], self.opt['root'] = c.name, c.root
        self.opt['mode'] = 'paper' if c.production else c.run_mode
        self.mode_v.set(self.opt['mode'])
        if self.control:
            self.control.tc.set_core(c.name, c.root, c.production)
            self.control.update_state()
        self.load_days()
        self.open_day(self.vs.flow_today())

    def on_broker(self, i: int):
        self.opt['api'] = BROKERS[i][0]
        if self.control:
            self.control.tc.api = self.opt['api']
            self.control.tc.sent = []
            self.control.update_state()
        self.load_days()
        self.open_day()

    def on_side(self):
        self.opt['side'] = {'Short': 'short', 'Overnight': 'night'}.get(self.side_v.get(), 'long')
        self.vs.night = self.opt['side'] == 'night'
        self.slider.configure(from_=self.vs.tl_start() // 60, to=self.vs.tl_end() // 60)
        self.vs.cursor = -1
        self.load_days()
        self.open_day(self.vs.flow_today())

    def lane_at(self, y: int) -> Lane | None:
        row = int(self.lanes.canvasy(y)) // ROW_HEIGHT
        lanes = self.vs.day.lanes
        return lanes[row] if 0 <= row < len(lanes) else None

    def on_motion(self, e):
        lane = self.lane_at(e.y)
        if lane is None:
            self.tooltip.hide()
            return
        left, tl_w = self.timeline_left(), self.tl_width()
        best = None
        if e.x >= left:
            best_d = 12
            for m in lane.marks:
                dx = abs(self.time_x(m.secs, left, tl_w) - e.x)
                if dx <= best_d:
                    best, best_d = m, dx
        self.tooltip.show(lane_tooltip(lane, best), e.x_root, e.y_root)

    def on_click(self, e):
        lane = self.lane_at(e.y)
        t = lane.ticker if lane else ''
        self.vs.selected = '' if t == self.vs.selected else t
        self.draw_lanes()
        self.draw_events()
        self.update_status()

    def on_menu(self, e):
        from tkinter import messagebox
        lane = self.lane_at(e.y)
        if lane is None or not self.control:
            return
        self.tooltip.hide()
        if self.vs.cursor >= 0 or self.vs.data.day != self.vs.flow_today():
            messagebox.showinfo('OSA trader control', "Controls act on today's live trading: switch to Live on today "
                                                      "first.", parent=self.root)
            return
        self.control.ticker_menu(lane, e.x_root, e.y_root)

    def on_timer(self):
        vs = self.vs
        try:
            if vs.following_today and vs.data.day != vs.flow_today():
                self.load_days()
                self.open_day(vs.flow_today())
            else:
                if self.control:
                    self.control.update_state()
                    self.control.update_commands(vs.data.events if vs.data.day == vs.flow_today() else [])
                if vs.data.poll():
                    self.redraw(True)
                elif vs.cursor < 0:
                    self.draw_header()
                    self.draw_now()
        finally:
            self.root.after(1000, self.on_timer)


# ----------------------------------------------------------- #
# Command line
# ----------------------------------------------------------- #

def parse_at(v: str) -> int:
    m = re.match(r'^\s*(-?\d+):(-?\d+)', v or '')
    if not m:
        raise ValueError('--at needs HH:MM')
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60


def options(data=None, mode=None, day=None, at=None, api='webull', core=None, side='long', osa_home=None,
            control=True) -> dict:
    """The resolved options (the core's own data root; a dev core opens on its run mode). ValueError when bad."""
    main_root = str(data or default_data_root())
    c = find_core(main_root, core)
    opt = {'main_root': main_root, 'core': c.name, 'root': c.root, 'api': api or 'webull',
           'mode': mode or ('paper' if c.production else c.run_mode), 'day': day or '',
           'at_secs': parse_at(at) if at else -1, 'side': side or 'long',
           'osa_home': osa_home or default_osa_home(), 'control': control}
    if opt['mode'] not in MODES:
        raise ValueError('Unknown mode ' + opt['mode'])
    return opt


def dump_options(opt: dict) -> tuple[int, str]:
    vs = ViewState()
    vs.night = opt['side'] == 'night'
    return dump(opt['root'], opt['api'], opt['mode'], opt['day'] or vs.flow_today(), opt['at_secs'], opt['side'],
                opt['main_root'])


def run(opt: dict) -> int:
    App(opt).root.mainloop()
    return 0


def smoke(opt: dict) -> int:
    """Opens the window, draws it once and closes (the start test)."""
    app = App(opt)
    app.root.update()
    app.redraw(True)
    app.root.update()
    app.root.destroy()
    return 0

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP Trader Trades (Tk): the SIP trader's positions and results, live - the DEV port of PROD's C++ window
cpp/osa_trades (wxWidgets). The same data and numbers: it reads every trader event file of the mode
(trading/<api>/<mode>/*.jsonl) and the SIP quote file (screeners/sip/quotes/YYYY-MM-DD.csv), checks for new
lines every second, and shows

  header cards   today's P&L (closed and open, day target), open positions (cost and value), working orders
                 (buys and exits), the week (closed P&L, goal remaining) and all days (trades, win rate)
  intraday P&L   closed + open P&L minute by minute from 04:00 to 20:00 (open P&L from the quotes), closed
                 only as a dashed line, a dot and the net at every round trip close
  net by day     the closed P&L of the last 20 days
  tables         open positions, today's round trips, working orders, every trade of every day, the days

The round trips are computed from the fills the same way as the C++ window (its osamon/trader_model.cpp,
ported here line for line), so `--dump` prints the same CSV as `osa_trades --dump`.

The Trader panel on the right is osa_trader_flow's (kill, unkill, flatten, entry pauses, today's commands): every
button runs this checkout's automate/osa_trader.sh after a confirmation that shows the exact command, and a
right-click on a ticker in Open positions, Round trips or Working orders opens its controls (block, size down,
buy lower, cancel / reprice one pending buy, raise the stop, cancel buys, sell now), written to the trader's
trading/<api>/<mode>/human/ files (broker/human.py reads them). They act on today only. --no-control: watch only.

  automate/osa_trades_gui.sh [--mode=paper] [--day=YYYY-MM-DD] [--data=DIR] [--api=webull] [--core=NAME]
                             [--side=long|short|night] [--dump] [--smoke] [--no-control] [--osa-home=DIR]
"""
from __future__ import annotations

import datetime
import json
import math
import os
import random
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

WM_CLASS = 'osa_trades_tk'
TITLE = 'OSA SIP Trader Trades'
VERSION = '0.10'
DESCRIPTION = 'OSA monitor: SIP trader trades'
REPO = Path(__file__).resolve().parents[3]

MODES = ('paper', 'live', 'dry_run', 'live_preview', 'virtual')
DAY_START = 4 * 3600
DAY_END = 20 * 3600
HEADER_HEIGHT = 124
CHART_HEIGHT = 250
DUMP_HEADER = 'Day,Ticker,Session,Entry,Exit_Mode,Result,Net,Net_Pct,Shares,Cost,Avg_Buy,Avg_Sell,Exits'
DOT = '·'

# The SIP trader's API stack (python broker/apis API_NAMES): (api, title, built)
BROKERS = (('webull', 'WeBull', True), ('alpaca', 'Alpaca', False), ('ibkr', 'Interactive Brokers', False),
           ('schwab', 'Schwab', False), ('tradier', 'Tradier', False))


# ----------------------------------------------------------- #
# Numbers and times (C++ printf / round semantics)
# ----------------------------------------------------------- #

def c_round(v: float) -> float:
    """C round(): half away from zero."""
    return math.copysign(math.floor(abs(v) + 0.5), v)


def fmt(f: str, v: float) -> str:
    return f % v


def money(v: float, sign: bool = False) -> str:
    """$1,234.56, $1.23M, with + when sign (view_common Money)."""
    a = abs(v)
    if a >= 1000000:
        return f"{'-' if v < 0 else ('+' if sign else '')}${a / 1000000:.2f}M"
    d = '%.2f' % a
    whole, frac = d.split('.')
    grouped = f"{int(whole):,}" if whole.isdigit() else whole
    return f"{'-' if v < 0 else ('+' if sign and v > 0 else '')}${grouped}.{frac}"


def clock_seconds(iso: str) -> int:
    """Clock seconds of an ISO stamp ('2026-10-29T09:35:52...'); -1 without a time."""
    if not isinstance(iso, str) or len(iso) < 19 or iso[10] not in 'T ':
        return -1
    p = iso[11:19]
    if any(not p[i].isdigit() or not p[i].isascii() for i in (0, 1, 3, 4, 6, 7)) or p[2] != ':' or p[5] != ':':
        return -1
    return int(p[0:2]) * 3600 + int(p[3:5]) * 60 + int(p[6:8])


def clock_text(secs: int, with_seconds: bool = True) -> str:
    if secs < 0:
        return '--:--'
    if with_seconds:
        return '%02d:%02d:%02d' % (secs // 3600, (secs // 60) % 60, secs % 60)
    return '%02d:%02d' % (secs // 3600, (secs // 60) % 60)


def today() -> str:
    return datetime.date.today().isoformat()


def now_seconds() -> int:
    n = datetime.datetime.now()
    return n.hour * 3600 + n.minute * 60 + n.second


def now_iso() -> str:
    return datetime.datetime.now().strftime('%Y-%m-%dT%H:%M:%S')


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


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def jstr(d, key: str) -> str:
    """nlohmann Str / JStr: a string as is, null or missing as '', anything else as its JSON text."""
    if not isinstance(d, dict) or key not in d or d[key] is None:
        return ''
    v = d[key]
    if isinstance(v, str):
        return v
    return json.dumps(v, separators=(',', ':'))


def jnum(d, key: str, dflt: float = 0.0) -> float:
    if not isinstance(d, dict):
        return dflt
    v = d.get(key)
    return float(v) if _is_num(v) else dflt


def _strict_constant(name):
    raise ValueError(name)      # nlohmann refuses NaN / Infinity: so does this reader


def parse_json(text: str):
    return json.loads(text, parse_constant=_strict_constant)


# ----------------------------------------------------------- #
# Paths and cores
# ----------------------------------------------------------- #

def default_data_root() -> str:
    env = os.environ.get('OSA_DATA')
    return env if env else str(Path.home() / 'osa_data')


def default_osa_home() -> str:
    """The osa_public checkout whose trader the controls run: $OSA_PUBLIC_REPO, else this checkout."""
    return os.environ.get('OSA_PUBLIC_REPO') or str(REPO)


def trader_event_file(root: str, api: str, mode: str, day: str, side: str = 'long') -> str:
    if side == 'night':
        return f"{root}/trading/{api}/{mode}/night/{day}.jsonl"
    return f"{root}/trading/{api}/{mode}/{day}{'_short' if side == 'short' else ''}.jsonl"


def quote_file(root: str, day: str) -> str:
    return f"{root}/screeners/sip/quotes/{day}.csv"


def trader_days(root: str, api: str, mode: str, side: str = 'long') -> list[str]:
    """The days with a trader file, newest first."""
    ext = '_short.jsonl' if side == 'short' else '.jsonl'
    folder = Path(f"{root}/trading/{api}/{mode}" + ('/night' if side == 'night' else ''))
    days = []
    try:
        names = [p.name for p in folder.iterdir()]
    except OSError:
        return []
    for name in names:
        if len(name) == 10 + len(ext) and name[10:] == ext and name[4] == '-' and name[7] == '-':
            days.append(name[:10])
    return sorted(days, reverse=True)


def broker_own_dir(root: str, api: str) -> str:
    return f"{root}/trading" + ('' if api == 'webull' else f"/{api}")


def find_broker(api: str):
    return next((b for b in BROKERS if b[0] == api), None)


def _read_json(path) -> object:
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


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
        return f"{self.name} ({self.role}, {self.run_mode})"


def load_cores(main_root: str) -> list[CoreInfo]:
    """The SIP model cores of cores/registry.json, production first (C++ LoadCores). DEV's registry and cores
    ($OSA_DEV_DATA/cores, cores/registry.py cores_dir, 12/04/2026); production's root is the main root."""
    from .cores import registry
    cores_dir = registry.cores_dir(main_root)
    reg = _read_json(registry.registry_path(main_root))
    production = reg['production'] if isinstance(reg, dict) and isinstance(reg.get('production'), str) else 'public'
    names = [production]
    if isinstance(reg, dict) and isinstance(reg.get('cores'), dict):
        names += sorted(k for k in reg['cores'] if k != production)
    out = []
    for n in names:
        prod = n == production
        m = _read_json(f"{cores_dir}/{n}/core.json")

        def s(k, dflt):
            return m[k] if isinstance(m, dict) and isinstance(m.get(k), str) else dflt
        run_mode = s('run_mode', 'paper' if prod else 'virtual')
        if prod and run_mode == 'virtual':
            run_mode = 'paper'
        out.append(CoreInfo(n, 'production' if prod else 'dev', run_mode,
                            s('data_mode', 'independent' if prod else 'shadow'), s('owner', ''),
                            main_root if prod else f"{cores_dir}/{n}", prod))
    return out


def find_core(main_root: str, name: str) -> CoreInfo:
    cores = load_cores(main_root)
    return next((c for c in cores if c.name == name), cores[0])


def pick_path(new: str, old: str) -> str:
    if os.path.exists(new):
        return new
    if os.path.exists(old):
        return old
    return new


def human_actions_file(root: str) -> str:
    return pick_path(f"{root}/db/monitor/human_actions.jsonl", f"{root}/var/osa_monitor/human_actions.jsonl")


def append_human_action(root: str, record: dict) -> bool:
    path = human_actions_file(root)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(record, sort_keys=True, separators=(',', ':')) + '\n')
        return True
    except OSError:
        return False


# ----------------------------------------------------------- #
# The trader's day, rebuilt from its event file (osamon/trader_model.cpp)
# ----------------------------------------------------------- #

FINAL = ('FILLED', 'CANCELLED', 'CANCELED', 'REJECTED', 'EXPIRED', 'FAILED')


@dataclass
class TraderEvent:
    secs: int
    time: str
    event: str
    ticker: str
    data: dict
    line: int


def parse_trader_event(line: str, line_number: int) -> TraderEvent | None:
    if not line.strip(' \t\r\n'):
        return None
    try:
        j = parse_json(line)
    except ValueError:
        return None
    if not isinstance(j, dict):
        return None
    t = jstr(j, 'time')
    ticker = jstr(j, 'ticker')
    if not ticker and isinstance(j.get('intent'), dict):
        ticker = jstr(j['intent'], 'ticker')
    ev = TraderEvent(clock_seconds(t), t, jstr(j, 'event'), ticker, j, line_number)
    return ev if ev.event else None


def leg_of(cid: str, ticker: str) -> str:
    pos = cid.find(ticker, 3)
    return '' if pos < 0 else cid[pos + len(ticker):]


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
        return self.status in FINAL

    def working(self) -> bool:
        return not self.final()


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
    marks: list = field(default_factory=list)       # (secs, kind, text)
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

    def avg_buy(self) -> float:
        q = cost = 0.0
        for o in self.orders:
            if o.side == 'BUY' and o.filled_qty > 0:
                q += o.filled_qty
                cost += o.filled_qty * o.filled_price
        return cost / q if q > 0 else 0.0

    def avg_sell(self) -> float:
        q = value = 0.0
        for o in self.orders:
            if o.side == 'SELL' and o.filled_qty > 0:
                q += o.filled_qty
                value += o.filled_qty * o.filled_price
        return value / q if q > 0 else 0.0

    def realized(self) -> float:
        sold = self.sold()
        return sold * (self.avg_sell() - self.avg_buy()) if sold > 0 else 0.0

    def unrealized(self) -> float:
        held = self.held()
        if held <= 0 or self.last_price <= 0:
            return 0.0
        return held * (self.last_price - self.avg_buy())

    def cost(self) -> float:
        return self.bought() * self.avg_buy()

    def working_buys(self) -> int:
        return sum(1 for o in self.orders if o.side == 'BUY' and o.working())

    def working_sells(self) -> int:
        return sum(1 for o in self.orders if o.side == 'SELL' and o.working())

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
            elif o.leg and o.leg[-1] == 't':
                out.append('T' + o.leg[1:-1])
            else:
                out.append('stop')
        return ', '.join(out)

    def slot_label(self) -> str:
        if self.slot == 'surge':
            return 'SLOT SURGE'
        if self.slot:
            return 'SLOT NEWS'
        if self.book == 'news':
            return 'NEWS BOOK'
        return ''

    def find_order(self, cid: str) -> Order | None:
        return next((o for o in self.orders if o.client_order_id == cid), None)


def _read_levels(lane: Lane, levels) -> None:
    if not isinstance(levels, dict):
        return
    for k, v in levels.items():
        if _is_num(v):
            lane.levels[k] = float(v)
        elif k == 'Direction' and isinstance(v, str):
            lane.direction = v
        elif k == 'Model' and isinstance(v, str):
            lane.model = v


class TraderDay:
    def __init__(self):
        self.lanes: list[Lane] = []
        self.goal = None
        self.cash = None
        self.corrections = None
        self.goal_secs = self.cash_secs = self.corrections_secs = -1
        self.start_settled = 0.0
        self.cycles = 0
        self.last_cycle_secs = -1
        self.errors = self.counted_errors = 0
        self.last_error_secs = -1
        self.last_error = ''
        self.kill_secs = -1
        self.kill_reason = ''
        self.flatten_secs = -1
        self.flatten_reason = ''
        self.human_controls = None
        self.human_secs = -1
        self.last_event_secs = -1
        self.events_used = 0
        self.next_event = 0

    def lane_for(self, ticker: str, secs: int) -> Lane:
        for lane in self.lanes:
            if lane.ticker == ticker:
                return lane
        lane = Lane(ticker=ticker, first_secs=secs)
        self.lanes.append(lane)
        return lane

    def apply(self, ev: TraderEvent) -> None:
        d = ev.data
        self.last_event_secs = ev.secs
        self.events_used += 1
        e = ev.event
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
            self.last_error_secs = ev.secs
            self.last_error = jstr(d, 'message')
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
        lane = self.lane_for(ev.ticker, ev.secs)
        lane.last_secs = ev.secs
        if isinstance(d.get('model'), str) and d['model']:
            lane.model = d['model']
        if e == 'refused':
            lane.refusals += 1
            reason = jstr(d, 'reason')
            if reason != lane.last_refusal or not lane.marks or lane.marks[-1][1] != 'refused':
                lane.marks.append((ev.secs, 'refused', 'refused: ' + reason))
            lane.last_refusal = reason
        elif e == 'reject':
            what = 'broker rejected the ' + jstr(d, 'side').lower() + ': ' + jstr(d, 'code')
            lane.marks.append((ev.secs, 'refused', what))
            lane.last_refusal = what
        elif e in ('entry_mode', 'exit_mode'):
            mode = jstr(d, 'mode')
            if e == 'entry_mode':
                if mode != lane.entry_mode:
                    lane.marks.append((ev.secs, 'candidate', 'entry mode ' + mode))
                lane.entry_mode = mode
            else:
                if mode != lane.exit_mode:
                    lane.marks.append((ev.secs, 'exit_mode', 'exit mode ' + mode))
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
            lane.marks.append((ev.secs, 'candidate', 'slot %s: volume %.1fx the usual (%s)'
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
            i = d.get('intent')
            if not isinstance(i, dict):
                return
            cid = jstr(i, 'client_order_id')
            o = lane.find_order(cid)
            if o is None:
                o = Order(client_order_id=cid, placed_secs=ev.secs)
                lane.orders.append(o)
            else:
                o.versions += 1
            o.leg, o.side, o.order_type = jstr(i, 'leg'), jstr(i, 'side'), jstr(i, 'order_type')
            o.purpose, o.session = jstr(i, 'purpose'), jstr(i, 'session')
            o.quantity, o.limit_price, o.stop_price = jnum(i, 'quantity'), jnum(i, 'limit_price'), jnum(i, 'stop_price')
            o.status = 'PLACED'
            o.last_secs = ev.secs
            price = o.limit_price if o.limit_price > 0 else o.stop_price
            lane.marks.append((ev.secs, 'buy_placed' if o.side == 'BUY' else 'sell_placed',
                               '%s %s %s %.0f @ %.2f' % (o.leg, o.side, o.order_type, o.quantity, price)))
        elif e == 'status':
            cid = jstr(d, 'client_order_id')
            o = lane.find_order(cid)
            if o is None:               # status of an order placed before the file starts
                o = Order(client_order_id=cid, placed_secs=ev.secs)
                o.leg = leg_of(cid, lane.ticker)
                o.side = 'BUY' if o.leg and o.leg[0] == 'b' else 'SELL'
                lane.orders.append(o)
            status = jstr(d, 'status')
            filled = jnum(d, 'filled_qty')
            price = jnum(d, 'filled_price')
            newly = filled > o.filled_qty
            o.status = status
            if filled > 0:
                o.filled_qty = filled
            if price > 0:
                o.filled_price = price
            o.last_secs = ev.secs
            if newly:
                o.filled_secs = ev.secs
                lane.marks.append((ev.secs, 'buy_filled' if o.side == 'BUY' else 'sell_filled',
                                   '%s filled %.0f @ %.2f' % (o.leg or cid, o.filled_qty, o.filled_price)))
                if o.side == 'BUY' and lane.first_fill_secs < 0:
                    lane.first_fill_secs = ev.secs
                if lane.bought() > 0 and lane.sold() >= lane.bought():
                    lane.closed_secs = ev.secs
            elif status in ('CANCELLED', 'CANCELED', 'REJECTED'):
                lane.marks.append((ev.secs, 'cancel', (o.leg or cid) + ' ' + status.lower()))
        elif e == 'cancel_requested':
            o = lane.find_order(jstr(d, 'client_order_id'))
            if o is not None:
                o.cancel_reason = jstr(d, 'reason')
                o.last_secs = ev.secs
        elif e == 'replaced':
            o = lane.find_order(jstr(d, 'client_order_id'))
            price = jnum(d, 'limit_price')
            if o is not None:
                o.versions += 1
                if price > 0:
                    o.limit_price = price
                o.last_secs = ev.secs
            lane.marks.append((ev.secs, 'replaced', 'replaced @ %.2f' % price))
        elif e == 'human':
            text = 'human ' + jstr(d, 'action') + ' ' + jstr(d, 'status')
            if jstr(d, 'result'):
                text += ': ' + jstr(d, 'result')
            elif jstr(d, 'reason'):
                text += ' (' + jstr(d, 'reason') + ')'
            lane.marks.append((ev.secs, 'human', text))
        elif e == 'night_quote':
            px = jnum(d, 'price')
            if px > 0 and ev.secs >= lane.last_price_secs:
                lane.last_price, lane.last_price_secs = px, ev.secs
        elif e in ('ext_stop', 'entry_broken'):
            last = jnum(d, 'last')
            if last > 0:
                lane.last_price = last
            lane.broken = True
            lane.marks.append((ev.secs, 'stop', '%s: last %.2f, stop %.2f' % (e, last, jnum(d, 'stop'))))

    def apply_until(self, events: list, until_secs: int) -> None:
        while self.next_event < len(events):
            ev = events[self.next_event]
            if until_secs >= 0 and ev.secs > until_secs:
                break
            self.apply(ev)
            self.next_event += 1

    def build(self, events: list, until_secs: int = -1, quotes: dict | None = None) -> 'TraderDay':
        self.__init__()
        self.apply_until(events, until_secs)
        if quotes:
            for lane in self.lanes:
                for secs, price in quotes.get(lane.ticker, ()):
                    if until_secs >= 0 and secs > until_secs:
                        break
                    lane.last_price, lane.last_price_secs = price, secs
        return self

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


class FileTail:
    """New whole lines of a growing file; a file that got shorter is read again from the start."""

    def __init__(self, path: str = ''):
        self.reset(path)

    def reset(self, path: str) -> None:
        self.path, self.offset, self.partial, self.lines = path, 0, b'', 0

    def read(self) -> tuple[list[str], bool]:
        restarted = False
        try:
            size = os.path.getsize(self.path)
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
        buf = self.partial + chunk
        parts = buf.split(b'\n')
        self.partial = parts.pop()
        self.lines += len(parts)
        return [p.decode('utf-8', 'replace') for p in parts], restarted


class QuoteSeries:
    """The SIP quote poller's file (Time,Ticker,Price,Volume) as a price series per ticker."""

    def __init__(self):
        self.tail = FileTail()
        self.series: dict[str, list] = {}
        self.header = False

    def reset(self, path: str) -> None:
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
            cols = line.split(',')
            if len(cols) < 3:
                continue
            secs = clock_seconds(cols[0])
            ticker = cols[1]
            try:
                price = float(cols[2].strip() or 0)
            except ValueError:
                price = 0.0
            if secs < 0 or not ticker or price <= 0:
                continue
            self.series.setdefault(ticker, []).append((secs, price))
        return True


class TraderSource:
    """The trader's event file of one day, read as it grows."""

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
            self.events, first = [], 1
        for i, line in enumerate(lines):
            ev = parse_trader_event(line, first + i)
            if ev is not None:
                if self.side == 'night' and 0 <= ev.secs < 12 * 3600:
                    ev.secs += 24 * 3600
                self.events.append(ev)
        q = self.quotes.update()
        return bool(lines) or restarted or q

    def file_exists(self) -> bool:
        return os.path.exists(self.tail.path)


def load_trader_day(root, api, mode, day, side='long') -> TraderDay | None:
    src = TraderSource()
    src.open(root, api, mode, day, side)
    if not src.file_exists():
        return None
    return TraderDay().build(src.events, -1, src.quotes.series)


# ----------------------------------------------------------- #
# Trades and days (osa_trades.cpp)
# ----------------------------------------------------------- #

@dataclass
class Trade:
    day: str = ''
    ticker: str = ''
    session: str = ''
    entry: str = ''
    exit_mode: str = ''
    result: str = ''
    exits: str = ''
    net: float = 0.0
    net_pct: float = 0.0
    shares: float = 0.0
    cost: float = 0.0
    avg_buy: float = 0.0
    avg_sell: float = 0.0
    opened: int = -1
    closed: int = -1
    has_pct: bool = False


@dataclass
class DaySummary:
    day: str = ''
    trades: int = 0
    wins: int = 0
    closed: int = 0
    orders: int = 0
    net: float = 0.0
    note: str = ''


def day_trades(day: str, d: TraderDay) -> list[Trade]:
    out = []
    for lane in d.lanes:
        if lane.bought() <= 0:
            continue
        t = Trade(day=day, ticker=lane.ticker, session=lane.entry_session())
        if lane.slot_label():
            t.session += f" {DOT} " + lane.slot_label()
        t.entry, t.exit_mode, t.exits = lane.entry_mode, lane.exit_mode, lane.exits()
        t.net = c_round(lane.realized() * 100) / 100
        t.shares, t.cost, t.avg_buy, t.avg_sell = lane.bought(), lane.cost(), lane.avg_buy(), lane.avg_sell()
        t.result = 'Open' if lane.held() > 0 else ('Win' if t.net > 0 else 'Loss')
        if t.cost > 0:
            t.net_pct, t.has_pct = t.net / t.cost, True
        t.opened, t.closed = lane.first_fill_secs, lane.closed_secs
        out.append(t)
    out.sort(key=lambda t: t.opened)        # stable, in the order of the first fill (the trader report)
    return out


def summarize(day: str, d: TraderDay, trades: list[Trade]) -> DaySummary:
    s = DaySummary(day=day, trades=len(trades))
    for t in trades:
        s.net += t.net
        if t.result != 'Open':
            s.closed += 1
            if t.result == 'Win':
                s.wins += 1
    s.net = c_round(s.net * 100) / 100
    s.orders = sum(len(lane.orders) for lane in d.lanes)
    notes = []
    if d.kill_secs >= 0:
        notes.append('kill switch ' + clock_text(d.kill_secs, False) + ': ' + d.kill_reason)
    if isinstance(d.goal, dict) and jstr(d.goal, 'stop'):
        notes.append('AGBRF: ' + jstr(d.goal, 'stop'))
    if d.flatten_secs >= 0:
        notes.append('flattened')
    s.note = '; '.join(notes)
    return s


def week_start(day: str) -> str:
    try:
        d = datetime.date.fromisoformat(day)
    except ValueError:
        return day
    return (d - datetime.timedelta(days=d.weekday())).isoformat()


def dump_lines(root, api, mode, side='long', day=None):
    """(is_error, line) of `osa_trades --dump`: the CSV header, then each day's rows or its error line."""
    days = sorted(trader_days(root, api, mode, side))
    if day:
        days = [day]
    yield False, DUMP_HEADER
    for dd in days:
        td = load_trader_day(root, api, mode, dd, side)
        if td is None:
            yield True, f"ERROR - No trader file for {dd}"
            continue
        for t in day_trades(dd, td):
            exits = f'"{t.exits}"' if ',' in t.exits else t.exits
            yield False, '%s,%s,%s,%s,%s,%s,%.2f,%.5f,%.0f,%.2f,%.4f,%s,%s' % (
                t.day, t.ticker, t.session, t.entry, t.exit_mode, t.result, t.net, t.net_pct, t.shares, t.cost,
                t.avg_buy, '%.4f' % t.avg_sell if t.avg_sell > 0 else '', exits)


def dump_rows(root, api, mode, side='long', day=None) -> tuple[list[str], list[str]]:
    """The CSV lines (header first) and the error lines."""
    out, errors = [], []
    for is_error, line in dump_lines(root, api, mode, side, day):
        (errors if is_error else out).append(line)
    return out, errors


def dump(root, api, mode, side='long', day=None, out=None, err=None) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    status = 0
    for is_error, line in dump_lines(root, api, mode, side, day):
        if is_error:
            out.flush()
            err.write(line + '\n')
            err.flush()
            status = 1
        else:
            out.write(line + '\n')
    out.flush()
    return status


@dataclass
class EquityPoint:
    secs: int
    realized: float
    total: float


class TradesState:
    def __init__(self):
        self.src = TraderSource()
        self.day = TraderDay()
        self.today_trades: list[Trade] = []
        self.equity: list[EquityPoint] = []
        self.history_mode = ''
        self.history: dict[str, tuple] = {}
        self.following_today = True
        self.clock = now_seconds            # tests set a fixed clock
        self.today = today

    def end_secs(self) -> int:
        if self.src.day == self.today():
            return min(self.clock(), DAY_END)
        return max(self.day.last_event_secs, DAY_END) if self.day.last_event_secs >= 0 else DAY_END

    def load_history(self) -> None:
        if self.history_mode == self.src.mode and self.history:
            return
        self.history = {}
        self.history_mode = self.src.mode
        for d in trader_days(self.src.root, self.src.api, self.src.mode, self.src.side):
            if d == self.src.day:
                continue
            td = load_trader_day(self.src.root, self.src.api, self.src.mode, d, self.src.side)
            if td is None:
                continue
            trades = day_trades(d, td)
            self.history[d] = (summarize(d, td, trades), trades)

    def rebuild(self) -> None:
        self.day.build(self.src.events, -1, self.src.quotes.series)
        self.today_trades = day_trades(self.src.day, self.day)
        self.build_equity()
        self.load_history()
        self.history.pop(self.src.day, None)

    def build_equity(self) -> None:
        """Closed and open P&L every minute from the first event to now (or 20:00)."""
        self.equity = []
        ev = self.src.events
        if not ev:
            return
        start = max(DAY_START, ev[0].secs - ev[0].secs % 60)
        end = self.end_secs()
        step = TraderDay()
        series = self.src.quotes.series
        cursor: dict[str, list] = {}           # ticker -> [index of the first quote after t, price]
        t = start
        while t <= end + 59:
            if t > end:
                t = end
            step.apply_until(ev, t)
            realized, opn = step.realized(), 0.0
            for lane in step.lanes:
                held = lane.held()
                if held <= 0:
                    continue
                price = 0.0
                qs = series.get(lane.ticker)
                if qs is not None:
                    c = cursor.setdefault(lane.ticker, [0, 0.0])
                    while c[0] < len(qs) and qs[c[0]][0] <= t:
                        c[1] = qs[c[0]][1]
                        c[0] += 1
                    price = c[1]
                if price <= 0:
                    price = lane.last_price
                if price > 0:
                    opn += held * (price - lane.avg_buy())
            self.equity.append(EquityPoint(t, realized, realized + opn))
            if t == end:
                break
            t += 60

    def days(self) -> list[DaySummary]:
        out = [h[0] for h in self.history.values()]
        if self.src.file_exists():
            out.append(summarize(self.src.day, self.day, self.today_trades))
        return sorted(out, key=lambda s: s.day)


def axis_money(v: float) -> str:
    a = abs(v)
    if a >= 10000:
        return '%s$%.0fK' % ('-' if v < 0 else '', a / 1000)
    return '%s$%.0f' % ('-' if v < 0 else '', a)


def nice_step(rng: float, ticks: int) -> float:
    raw = rng / max(1, ticks)
    mag = 10 ** math.floor(math.log10(raw if raw > 0 else 1))
    for m in (1.0, 2.0, 2.5, 5.0, 10.0):
        if m * mag >= raw:
            return m * mag
    return 10 * mag


def pct(v: float) -> str:
    return '%+.2f%%' % (v * 100)


def price_text(v: float) -> str:
    return '%.2f' % v if v > 0 else '-'


def held_for(start: int, to: int) -> str:
    if start < 0:
        return '-'
    m = int((to - start) / 60)
    return f"{m // 60}h {m % 60}m" if m >= 60 else f"{m}m"


def trade_row(t: Trade, with_day: bool) -> list[str]:
    r = [t.day] if with_day else []
    r += [t.ticker, t.session, t.entry, t.exit_mode, t.result, money(t.net, True),
          pct(t.net_pct) if t.has_pct else '-', '%.0f' % t.shares, money(t.cost), price_text(t.avg_buy),
          price_text(t.avg_sell), t.exits, clock_text(t.opened, False), clock_text(t.closed, False)]
    return r


def header_cards(ts: TradesState) -> list[dict]:
    """The five header cards: label, value, value colour key, lines, frame key (DrawHeader)."""
    d = ts.day
    live = ts.src.mode == 'live'
    realized, opn = d.realized(), d.unrealized()
    total = realized + opn
    closed = sum(1 for t in ts.today_trades if t.result != 'Open')
    wins = sum(1 for t in ts.today_trades if t.result == 'Win')
    last_q = max([lane.last_price_secs for lane in d.lanes if lane.held() > 0], default=-1)
    quotes_at = f", quotes {clock_text(last_q, False)}" if last_q >= 0 else ''
    goal = d.goal if isinstance(d.goal, dict) else None
    cards = [dict(label=f"SIP trader trades - {'LIVE' if live else ts.src.mode}  {ts.src.day}",
                  value=money(total, True) + ' today', colour='up' if total >= 0 else 'down',
                  lines=[f"closed {money(realized, True)}, open {money(opn, True)}{quotes_at}",
                         f"{closed} closed: {wins} won, {closed - wins} lost",
                         f"day target {money(jnum(goal, 'day_target'))}" if goal else ''],
                  frame='live' if live else 'border')]
    held = 0
    value = cost = 0.0
    for lane in d.lanes:
        if lane.held() <= 0:
            continue
        held += 1
        cost += lane.held() * lane.avg_buy()
        value += lane.held() * (lane.last_price if lane.last_price > 0 else lane.avg_buy())
    cards.append(dict(label='Open positions', value=f"{held} position{'' if held == 1 else 's'}", colour='text',
                      lines=[f"cost {money(cost)}, value {money(value)}",
                             f"open P&L {money(opn, True)}" if held else 'nothing held'], frame='border'))
    buys = sells = 0
    buy_value = 0.0
    for lane in d.lanes:
        for o in lane.orders:
            if not o.working():
                continue
            if o.side == 'BUY':
                buys += 1
                buy_value += o.quantity * o.limit_price
            else:
                sells += 1
    cards.append(dict(label='Working orders', value=f"{buys + sells} working", colour='accent',
                      lines=[f"{buys} buys ({money(buy_value)})", f"{sells} exits (targets and stops)"], frame='border'))
    days = ts.days()
    week = week_start(ts.src.day)
    week_net = all_net = 0.0
    week_days = all_trades = all_wins = all_closed = 0
    for s in days:
        all_net += s.net
        all_trades += s.trades
        all_wins += s.wins
        all_closed += s.closed
        if week <= s.day <= ts.src.day:
            week_net += s.net
            week_days += 1
    cards.append(dict(label=f"Week of {week}", value=money(week_net, True), colour='up' if week_net >= 0 else 'down',
                      lines=[f"{week_days} trading day{'' if week_days == 1 else 's'}, closed P&L",
                             f"goal {money(jnum(goal, 'target'))}, remaining {money(jnum(goal, 'remaining'))}"
                             if goal else ''], frame='border'))
    cards.append(dict(label=f"All days ({len(days)})", value=money(all_net, True), colour='up' if all_net >= 0 else 'down',
                      lines=[f"{all_trades} trades, {all_wins} won of {all_closed} closed",
                             f"win rate {100.0 * all_wins / all_closed:.0f}%" if all_closed else ''], frame='border'))
    return cards


def table_rows(ts: TradesState) -> dict:
    """Every table's rows and row colour keys (Redraw)."""
    d = ts.day
    now = ts.end_secs()
    out = {}
    rows, colours = [], []
    for lane in d.lanes:
        held = lane.held()
        if held <= 0:
            continue
        exits = []
        for o in lane.orders:
            if o.side != 'SELL' or not o.working():
                continue
            exits.append(f"{o.leg} {o.quantity:.0f} @ {price_text(o.limit_price if o.limit_price > 0 else o.stop_price)}")
        u, cost = lane.unrealized(), held * lane.avg_buy()
        lv = lane.levels.get
        rows.append([lane.ticker, lane.entry_session() + (f" {DOT} " + lane.slot_label() if lane.slot_label() else ''),
                     '%.0f' % held, price_text(lane.avg_buy()), price_text(lane.last_price),
                     clock_text(lane.last_price_secs, False) if lane.last_price_secs >= 0
                     else ('trader' if lane.last_price > 0 else '-'),
                     money(u, True) if lane.last_price > 0 else '-',
                     pct(u / cost) if lane.last_price > 0 and cost > 0 else '-',
                     price_text(lv('Stop_Exit', 0.0)), price_text(lv('Sell_Target_1', 0.0)),
                     price_text(lv('Sell_Target_2', 0.0)), ', '.join(exits) if exits else 'none working',
                     held_for(lane.first_fill_secs, now)])
        colours.append('up' if u >= 0 else 'down')
    out['open'] = (rows, colours)

    def result_colour(t):
        return 'accent' if t.result == 'Open' else ('up' if t.net >= 0 else 'down')
    out['trips'] = ([trade_row(t, False) for t in ts.today_trades], [result_colour(t) for t in ts.today_trades])
    rows, colours = [], []
    for lane in d.lanes:
        for o in lane.orders:
            if not o.working():
                continue
            rows.append([lane.ticker, o.leg, o.side, o.order_type, '%.0f' % o.quantity,
                         price_text(o.limit_price if o.limit_price > 0 else o.stop_price), o.purpose, o.session,
                         o.status, clock_text(o.placed_secs, False), held_for(o.placed_secs, now), str(o.versions),
                         'cancel requested: ' + o.cancel_reason if o.cancel_reason else ''])
            colours.append('accent' if o.side == 'BUY' else 'sell')
    out['working'] = (rows, colours)
    days = ts.days()
    rows, colours = [], []
    for s in reversed(days):
        trades = ts.today_trades if s.day == ts.src.day else ts.history.get(s.day, (None, []))[1]
        for t in trades:
            rows.append(trade_row(t, True))
            colours.append(result_colour(t))
    out['all'] = (rows, colours)
    cumulative = 0.0
    day_rows = []
    for s in days:
        cumulative += s.net
        day_rows.append([s.day, str(s.trades), str(s.wins), '%.0f%%' % (100.0 * s.wins / s.closed) if s.closed else '-',
                         money(s.net, True), money(cumulative, True), str(s.orders), s.note])
    day_rows.reverse()
    out['days'] = (day_rows, ['down' if r[4].startswith('-') else 'up' for r in day_rows])
    return out


# ----------------------------------------------------------- #
# Human controls (osamon/human_controls.cpp; the trader side is broker/human.py)
# ----------------------------------------------------------- #

def human_dir(root: str, api: str, mode: str) -> str:
    return f"{root}/trading/{api}/{mode}/human"


def _empty_controls(day: str) -> dict:
    return {'day': day, 'pause_entries': {'all': False, 'pre': False, 'regular': False, 'post': False, 'reason': ''},
            'tickers': {}}


def load_human_controls(hdir: str, day: str) -> dict:
    doc = _read_json(f"{hdir}/controls.json")
    if not isinstance(doc, dict) or not isinstance(doc.get('day'), str) or doc['day'][:10] != day:
        return _empty_controls(day)
    base = _empty_controls(day)
    if isinstance(doc.get('pause_entries'), dict):
        base['pause_entries'].update(doc['pause_entries'])
    if isinstance(doc.get('tickers'), dict):
        base['tickers'] = doc['tickers']
    return base


def _write_atomic(path: str, text: str) -> str:
    """'' or the error."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp{os.getpid()}"
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, path)
        return ''
    except OSError as error:
        return f"cannot write {path}: {error}"


def save_human_controls(hdir: str, doc: dict) -> str:
    out = dict(doc)
    out['updated'] = now_iso()
    out['by'] = 'osa_monitor'
    return _write_atomic(f"{hdir}/controls.json", json.dumps(out, indent=1, sort_keys=True) + '\n')


def write_human_command(hdir: str, ticker: str, action: str, reason: str, extra: dict | None = None) -> tuple[str, str]:
    """(id, error) of commands/<id>.json."""
    now = datetime.datetime.now().astimezone()
    suffix = '%04x' % ((random.getrandbits(16) ^ os.getpid()) & 0xffff)
    cid = 'h' + now.strftime('%Y%m%d%H%M%S') + ticker + action[:1] + suffix
    tz = now.strftime('%z')
    if len(tz) == 5:
        tz = tz[:3] + ':' + tz[3:]
    cmd = {'id': cid, 'ticker': ticker, 'action': action, 'reason': reason,
           'time': now.strftime('%Y-%m-%dT%H:%M:%S') + tz, 'by': 'osa_monitor'}
    cmd.update(extra or {})
    return cid, _write_atomic(f"{hdir}/commands/{cid}.json", json.dumps(cmd, sort_keys=True, separators=(',', ':')) + '\n')


def human_summary(doc: dict) -> str:
    out = []
    p = doc.get('pause_entries') or {}
    paused = [k for k in ('all', 'pre', 'regular', 'post') if p.get(k) is True]
    if paused:
        out.append('entries paused: ' + ', '.join(paused))
    for ticker in sorted(doc.get('tickers') or {}):
        c = doc['tickers'][ticker]
        if not isinstance(c, dict):
            continue
        s = []
        if c.get('block') is True:
            s.append('blocked')
        f, o = jnum(c, 'size_factor', 1.0), jnum(c, 'buy_offset_pct', 0.0)
        if f < 1:
            s.append('size x%.2g' % f)
        if o != 0:
            s.append('buy %+.1f%%' % o)
        if s:
            out.append(f"{ticker}: {', '.join(s)}")
    return '\n'.join(out) if out else 'none'


def trader_has_human_controls(osa_home: str) -> bool:
    """osa_public's trader reads the human controls in python (broker/human.py)."""
    return os.path.exists(f"{osa_home}/python/osa_sip/osa_sip/broker/human.py")


def read_kill_file(path: str) -> dict:
    k = {'present': False, 'path': path, 'reason': '', 'category': '', 'time': '', 'auto_reset_at': ''}
    if not os.path.exists(path):
        return k
    k['present'] = True
    j = _read_json(path)
    if isinstance(j, dict):
        for key in ('reason', 'category', 'time', 'auto_reset_at'):
            k[key] = jstr(j, key)
    if not k['category']:
        k['category'] = 'manual'
    return k


def kill_text(k: dict) -> str:
    if not k['present']:
        return 'clear'
    t = k['time']
    t = 'TRIPPED ' + (t[11:16] if len(t) >= 16 else t) + ': ' + (k['reason'] or 'kill file present') + ' [' + k['category']
    return t + (', clear by hand]' if not k['auto_reset_at'] or k['auto_reset_at'] == 'null'
                else ', auto reset ' + k['auto_reset_at'] + ']')


# The trader actions of the panel (trader_control.cpp): label, what, osa_trader.sh args, needs a reason
TRADER_ACTIONS = (
    ('Stop new buys (kill)',
     'Trips this mode\'s kill switch: no new buys, every working entry order is cancelled. Exit orders '
     '(targets and stops) stay, so held positions are still managed. Stays until you remove it.',
     ('kill', '--mode', '@MODE', '--reason', '@REASON'), True),
    ('Kill and sell everything',
     'Trips this mode\'s kill switch and flattens: cancels every order the trader owns, then sells every '
     'position it holds (market in the regular session, a limit just under the last price outside it).',
     ('kill', '--mode', '@MODE', '--flatten', '--reason', '@REASON'), True),
    ('Flatten now (no kill)',
     'Cancels the trader\'s orders and sells what it holds, WITHOUT the kill switch: the next cycle can '
     'buy again from the current list. Use the kill buttons to stop buying too.',
     ('flatten', '--mode', '@MODE'), False),
    ('Remove kill (resume)',
     'Clears this mode\'s kill switch: the next cycle trades again within the trader\'s own limits.',
     ('unkill', '--mode', '@MODE'), False),
    ('Kill every mode',
     'Trips the every-mode kill switch (trading/KILL): no mode buys until it is removed. It cancels no '
     'orders; use the mode buttons for that.',
     ('kill', '--reason', '@REASON'), True),
    ('Remove every-mode kill',
     'Clears the every-mode kill switch (trading/KILL). Each mode\'s own switch stays as it is.',
     ('unkill',), False),
)
LOCK_BUSY = 'another trader run holds the lock'
RETRY_MS = 2000
MAX_TRIES = 90


def trader_command(home: str, action: tuple, mode: str, reason: str, api: str = 'webull', core: str = '') -> dict:
    """The osa_trader.sh command of a panel action: argv, the shown command, the account it acts on (Ask)."""
    label, what, args, needs_reason = action
    if needs_reason and not reason:
        reason = 'monitor'
    reason = 'human: ' + reason
    script = f"{home}/automate/osa_trader.sh"
    args = list(args)
    uses_mode = '@MODE' in args
    if uses_mode and api != 'webull':
        args[1:1] = ['--api', api]
    if core:
        args[1:1] = ['--core', core]
    argv, shown = [script], script
    for a in args:
        v = mode if a == '@MODE' else (reason if a == '@REASON' else a)
        argv.append(v)
        shown += ' ' + (f'"{v}"' if ' ' in v else v)
    b = find_broker(api)
    target = (f"core {core}: " if core else '') + (
        f"{b[1] if b else api} {'LIVE (real money)' if mode == 'live' else mode}" if uses_mode
        else 'every mode of every broker')
    text = f"{label}\n\nAccount: {target}\n\n{what}\n\nCommand:\n{shown}"
    return {'argv': argv, 'shown': shown, 'target': target, 'text': text, 'uses_mode': uses_mode,
            'mode': mode if uses_mode else 'all', 'reason': reason if needs_reason else '', 'label': label}


def command_rows(sent: list, events: list) -> list[tuple]:
    """Today's commands, newest first: (time, ticker, action, status) (UpdateCommands)."""
    rows: dict[str, list] = {}
    n = 0
    for cid, ticker, action, t in sent:
        rows[cid] = [t[11:16], ticker, action, 'sent, waiting for the trader', n]
        n += 1
    for ev in events:
        if ev.event != 'human':
            continue
        cid, status, result = jstr(ev.data, 'id'), jstr(ev.data, 'status'), jstr(ev.data, 'result')
        r = rows.get(cid)
        if r is None or not r[1]:
            r = rows[cid] = [ev.time[11:16] if len(ev.time) >= 16 else ev.time, ev.ticker, jstr(ev.data, 'action'), '', n]
            n += 1
        r[3] = 'started (working)' if status == 'started' else status + (': ' + result if result else '')
    return [tuple(r[:4]) for r in sorted(rows.values(), key=lambda r: -r[4])]


def chart_trade_argv(home: str, ticker: str, mode: str = 'paper', core: str = '') -> list[str]:
    """The chart trading window of a ticker (filled in only: it never sends without its own confirmation)."""
    script = f"{home}/automate/osa_manual_trade_gui.sh"
    if not os.path.exists(script):
        return []
    argv = [script, '--mode', mode if mode in ('paper', 'dry_run', 'live', 'virtual') else 'paper', '--ticker', ticker]
    if core:
        argv += ['--core', core]
    return argv


# ----------------------------------------------------------- #
# Tk view
# ----------------------------------------------------------- #

LIGHT = dict(bg='#f6f5f1', surface='#fcfcfb', surface2='#f0efea', border='#e2e0d8', text='#0b0b0b', text2='#52514e',
             muted='#8a8880', accent='#2a78d6', up='#0b7a0b', down='#c0392b', warn='#8a5a00', live='#d01010',
             held='#d6efd6', working='#dbe8f8', pre='#eeecf4', post='#f4eeea', grid='#e6e4dd', sell='#e08a1e',
             white='#ffffff')
DARK = dict(bg='#121211', surface='#1a1a19', surface2='#232321', border='#33322f', text='#f0efec', text2='#c3c2b7',
            muted='#8f8e86', accent='#3987e5', up='#4cc04c', down='#ef6b5e', warn='#f0c060', live='#ff3b30',
            held='#163a16', working='#1d3352', pre='#1e1c26', post='#261e1c', grid='#2b2b29', sell='#e08a1e',
            white='#ffffff')


def desktop_is_dark() -> bool:
    if os.environ.get('OSA_THEME') in ('dark', 'light'):
        return os.environ['OSA_THEME'] == 'dark'
    try:
        p = subprocess.run(['gsettings', 'get', 'org.gnome.desktop.interface', 'color-scheme'],
                           capture_output=True, text=True, timeout=2)
        return 'dark' in (p.stdout or '')
    except (OSError, subprocess.SubprocessError):
        return False


def palette() -> dict:
    return dict(DARK if desktop_is_dark() else LIGHT)


def blend(c: str, bg: str, alpha: int) -> str:
    """c over bg at alpha (0-255): Tk has no alpha."""
    a = alpha / 255
    rgb = [int(c[i:i + 2], 16) * a + int(bg[i:i + 2], 16) * (1 - a) for i in (1, 3, 5)]
    return '#%02x%02x%02x' % tuple(int(round(v)) for v in rgb)


class Painter:
    """Canvas drawing helpers with the C++ view_common names."""

    def __init__(self, canvas, pal: dict):
        import tkinter.font as tkfont
        self.c, self.pal = canvas, pal
        self._fonts = {}
        self._tkfont = tkfont

    def font(self, points: float, bold: bool = False):
        key = (points, bold)
        if key not in self._fonts:
            self._fonts[key] = self._tkfont.Font(root=self.c, size=int(round(points)),
                                                 weight='bold' if bold else 'normal')
        return self._fonts[key]

    def width(self, s: str, f) -> int:
        return f.measure(s)

    def text(self, s: str, x, y, colour: str, f, anchor='nw'):
        self.c.create_text(x, y, text=s, fill=colour, font=f, anchor=anchor)

    def fit(self, s: str, w: int, f) -> str:
        if f.measure(s) <= w:
            return s
        t = s
        while t and f.measure(t + '...') > w:
            t = t[:-1]
        return t + '...'

    def round_rect(self, x, y, w, h, r=8, fill='', outline='', width=1):
        pts = [x + r, y, x + w - r, y, x + w, y, x + w, y + r, x + w, y + h - r, x + w, y + h, x + w - r, y + h,
               x + r, y + h, x, y + h, x, y + h - r, x, y + r, x, y]
        self.c.create_polygon(pts, smooth=True, fill=fill, outline=outline, width=width)

    def card(self, x, y, w, h, label, value, value_colour, lines, frame):
        p = self.pal
        self.round_rect(x, y, w, h, 8, fill=p['surface'], outline=frame, width=1 if frame == p['border'] else 2)
        small, big = self.font(8.5), self.font(13, True)
        self.text(label, x + 10, y + 6, p['muted'], small)
        self.text(self.fit(value, w - 20, big), x + 10, y + 20, value_colour, big)
        ly = y + 46
        for line in lines:
            self.text(self.fit(line, w - 20, small), x + 10, ly, p['text2'], small)
            ly += 15


def draw_header(pt: Painter, width: int, ts: TradesState) -> None:
    p = pt.pal
    pt.c.create_rectangle(0, 0, width, HEADER_HEIGHT, fill=p['bg'], outline='')
    pad, y, h, n = 10, 8, HEADER_HEIGHT - 16, 5
    w = max(150, (width - pad * (n + 1)) // n)
    x = pad
    for c in header_cards(ts):
        pt.card(x, y, w, h, c['label'], c['value'], p[c['colour']], c['lines'], p[c['frame']])
        x += w + pad


def draw_equity(pt: Painter, r: tuple, ts: TradesState) -> None:
    p = pt.pal
    rx, ry, rw, rh = r
    pt.round_rect(rx, ry, rw, rh, 8, fill=p['surface'], outline=p['border'])
    small, head = pt.font(8), pt.font(9, True)
    pt.text('Intraday P&L: closed + open (solid), closed only (dashed)', rx + 12, ry + 8, p['text2'], head)
    left, right, top, bottom = rx + 64, rx + rw - 14, ry + 32, ry + rh - 26
    if right - left < 50 or bottom - top < 40:
        return
    eq = ts.equity
    lo = hi = 0.0
    for q in eq:
        lo, hi = min(lo, q.total, q.realized), max(hi, q.total, q.realized)
    if hi - lo < 50:
        hi, lo = hi + 25, lo - 25
    step = nice_step(hi - lo, 4)
    lo, hi = math.floor(lo / step) * step, math.ceil(hi / step) * step

    def X(secs):
        return left + int((min(max(secs, DAY_START), DAY_END) - DAY_START) / (DAY_END - DAY_START) * (right - left))

    def Y(v):
        return bottom - int((v - lo) / (hi - lo) * (bottom - top))
    pt.c.create_rectangle(X(DAY_START), top, X(9 * 3600 + 1800), bottom, fill=p['pre'], outline='')
    pt.c.create_rectangle(X(16 * 3600), top, X(DAY_END), bottom, fill=p['post'], outline='')
    v = lo
    while v <= hi + step / 2:
        yy = Y(v)
        pt.c.create_line(left, yy, right, yy, fill=p['text2'] if abs(v) < step / 1000 else p['grid'])
        label = axis_money(v)
        pt.text(label, left - 8 - pt.width(label, small), yy - 7, p['muted'], small)
        v += step
    for hh in range(4, 21, 2):
        xx = X(hh * 3600)
        pt.c.create_line(xx, top, xx, bottom, fill=p['grid'])
        label = f"{hh}:00"
        pt.text(label, xx - pt.width(label, small) // 2, bottom + 6, p['muted'], small)
    if not eq:
        pt.text('No trader events for this day', left + 12, top + 12, p['muted'], pt.font(9))
        return
    closed = [c for q in eq for c in (X(q.secs), Y(q.realized))]
    total = [c for q in eq for c in (X(q.secs), Y(q.total))]
    if len(closed) >= 4:
        pt.c.create_line(*closed, fill=p['muted'], dash=(4, 3))
    last = eq[-1]
    if len(total) >= 4:
        pt.c.create_line(*total, fill=p['up'] if last.total >= 0 else p['down'], width=2)
    for t in ts.today_trades:
        if t.closed < 0:
            continue
        v = 0.0
        for q in eq:
            if q.secs > t.closed + 59:
                break
            v = q.realized
        xx, yy = X(t.closed), Y(v)
        c = p['up'] if t.net >= 0 else p['down']
        pt.c.create_oval(xx - 4, yy - 4, xx + 4, yy + 4, fill=c, outline=c)
        label = t.ticker + ' ' + money(t.net, True)
        lw = pt.width(label, small)
        lx = xx - 6 - lw if xx + 6 + lw > right else xx + 6
        pt.text(label, lx, yy - (18 if t.net >= 0 else -4), c, small)
    now = clock_text(last.secs, False) + '  ' + money(last.total, True)
    pt.text(now, right - pt.width(now, head), ry + 8, p['up'] if last.total >= 0 else p['down'], head)


def draw_days(pt: Painter, r: tuple, ts: TradesState) -> None:
    p = pt.pal
    rx, ry, rw, rh = r
    pt.round_rect(rx, ry, rw, rh, 8, fill=p['surface'], outline=p['border'])
    small, head = pt.font(8), pt.font(9, True)
    pt.text('Net by day (closed P&L)', rx + 12, ry + 8, p['text2'], head)
    days = ts.days()[-20:]
    left, right, top, bottom = rx + 56, rx + rw - 12, ry + 32, ry + rh - 26
    if not days or right - left < 40:
        pt.text('No days yet', left, top + 12, p['muted'], pt.font(9))
        return
    lo = min([0.0] + [d.net for d in days])
    hi = max([0.0] + [d.net for d in days])
    if hi - lo < 50:
        hi, lo = hi + 25, lo - 25
    step = nice_step(hi - lo, 4)
    lo, hi = math.floor(lo / step) * step, math.ceil(hi / step) * step

    def Y(v):
        return bottom - int((v - lo) / (hi - lo) * (bottom - top))
    v = lo
    while v <= hi + step / 2:
        yy = Y(v)
        pt.c.create_line(left, yy, right, yy, fill=p['text2'] if abs(v) < step / 1000 else p['grid'])
        label = axis_money(v)
        pt.text(label, left - 6 - pt.width(label, small), yy - 7, p['muted'], small)
        v += step
    slot = (right - left) // len(days)
    bw = max(6, min(48, slot * 2 // 3))
    for i, d in enumerate(days):
        cx, y0, y1 = left + slot * i + slot // 2, Y(0), Y(d.net)
        c = p['up'] if d.net >= 0 else p['down']
        fillc = c if d.day == ts.src.day else blend(c, p['surface'], 170)
        pt.c.create_rectangle(cx - bw // 2, min(y0, y1), cx - bw // 2 + bw, min(y0, y1) + max(1, abs(y1 - y0)),
                              fill=fillc, outline='')
        val = money(d.net, True)
        vy = y1 - 15 if d.net >= 0 else y1 + 2
        vc = c
        if vy < top - 14 or vy > bottom - 14:
            vy, vc = (y1 + 2 if d.net >= 0 else y1 - 15), p['white']
        if pt.width(val, small) < slot:
            pt.text(val, cx - pt.width(val, small) // 2, vy, vc, small)
        label = d.day[5:]
        if pt.width(label, small) >= slot and d.day != ts.src.day and i % 2:
            continue                        # a narrow chart: every other day's label (C++ draws them over each other)
        pt.text(label, cx - pt.width(label, small) // 2, bottom + 6, p['text'] if d.day == ts.src.day else p['muted'], small)


def draw_charts(pt: Painter, width: int, height: int, ts: TradesState) -> None:
    pt.c.create_rectangle(0, 0, width, height, fill=pt.pal['bg'], outline='')
    pad = 10
    w = width - 3 * pad
    eq_w = w * 64 // 100
    draw_equity(pt, (pad, 4, eq_w, height - 10), ts)
    draw_days(pt, (2 * pad + eq_w, 4, w - eq_w, height - 10), ts)


OPEN_COLS = [('Ticker', 70), ('Session', 90), ('Shares', -70), ('Avg buy', -80), ('Last', -80), ('Quote at', 70),
             ('Open P&L', -100), ('Open %', -80), ('Stop', -70), ('T1', -70), ('T2', -70), ('Exit orders', 260),
             ('Held', -70)]
TRIP_COLS = [('Ticker', 70), ('Session', 90), ('Entry', 80), ('Exit mode', 80), ('Result', 60), ('Net', -90),
             ('Net %', -70), ('Shares', -60), ('Cost', -100), ('Avg buy', -75), ('Avg sell', -75), ('Exits', 120),
             ('Opened', 60), ('Closed', 60)]
WORK_COLS = [('Ticker', 70), ('Leg', 50), ('Side', 50), ('Type', 90), ('Qty', -60), ('Price', -75), ('Purpose', 70),
             ('Session', 60), ('Status', 90), ('Placed', 70), ('Age', -60), ('Version', -60), ('Note', 300)]
ALL_COLS = [('Day', 90)] + TRIP_COLS
DAY_COLS = [('Day', 90), ('Trades', -60), ('Wins', -60), ('Win rate', -70), ('Net', -100), ('Cumulative', -100),
            ('Orders', -60), ('Note', 600)]
TABS = (('open', 'Open positions', OPEN_COLS), ('trips', 'Round trips', TRIP_COLS), ('working', 'Working orders', WORK_COLS),
        ('all', 'All trades', ALL_COLS), ('days', 'Days', DAY_COLS))


def make_table(parent, columns, pal):
    """A Treeview list with scroll bars; columns [(name, width)], a negative width is right aligned."""
    from tkinter import ttk
    frame = ttk.Frame(parent)
    ids = [f"c{i}" for i in range(len(columns))]
    tree = ttk.Treeview(frame, columns=ids, show='headings', selectmode='browse')
    for cid, (name, w) in zip(ids, columns):
        tree.heading(cid, text=name, anchor='e' if w < 0 else 'w')
        tree.column(cid, width=abs(w), anchor='e' if w < 0 else 'w', stretch=False)
    ys = ttk.Scrollbar(frame, orient='vertical', command=tree.yview)
    xs = ttk.Scrollbar(frame, orient='horizontal', command=tree.xview)
    tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
    tree.grid(row=0, column=0, sticky='nsew')
    ys.grid(row=0, column=1, sticky='ns')
    xs.grid(row=1, column=0, sticky='ew')
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    for key, colour in pal.items():
        tree.tag_configure(key, foreground=colour)
    return frame, tree


def set_rows(tree, rows, colours=()) -> None:
    top = tree.yview()[0]
    tree.delete(*tree.get_children())
    for i, r in enumerate(rows):
        tree.insert('', 'end', values=r, tags=(colours[i],) if i < len(colours) and colours[i] else ())
    if top > 0:
        tree.yview_moveto(top)


class TraderControlPanel:
    """osa_trader_flow's trader panel (trader_control.cpp): kill switches, actions, entry pauses, commands."""

    def __init__(self, parent, root: str, home: str, mode, api: str = 'webull', pal: dict | None = None):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self.root, self.home, self.api, self.mode, self.core = root, home, api, mode, ''
        self.pal = pal or LIGHT
        self.on_done = None
        self.sent: list = []
        self.human_ok = False
        self.process = None
        self.result = None
        self.cmd = None
        self.tries = 0
        self.frame = f = ttk.Frame(parent, padding=6)
        ttk.Label(f, text='Trader control (human bias)', font=('TkDefaultFont', 11, 'bold')).pack(anchor='w', pady=(0, 6))

        def label(t):
            ttk.Label(f, text=t, foreground=self.pal['muted'], wraplength=340).pack(anchor='w')
        label("This broker and mode's kill switch")
        self.mode_kill = ttk.Label(f, text='', wraplength=320)
        self.mode_kill.pack(anchor='w', fill='x', pady=(0, 6))
        label('Every-mode, every-broker kill switch (trading/KILL)')
        self.all_kill = ttk.Label(f, text='', wraplength=320)
        self.all_kill.pack(anchor='w', fill='x', pady=(0, 6))
        label('Reason (recorded with the action)')
        self.reason = tk.StringVar(value='')
        ttk.Entry(f, textvariable=self.reason).pack(fill='x', pady=(0, 6))
        self.buttons = []
        for i, a in enumerate(TRADER_ACTIONS):
            b = tk.Button(f, text=a[0], command=lambda a=a: self.ask(a),
                          fg=self.pal['down'] if i < 3 or i == 4 else self.pal['text'])
            b.pack(fill='x', pady=2)
            self.buttons.append(b)
            if i in (2, 3):
                ttk.Frame(f, height=6).pack()
        label('Pause new entries today (human bias)')
        row = ttk.Frame(f)
        row.pack(anchor='w', pady=(0, 6))
        self.pause = {}
        for n in ('all', 'pre', 'regular', 'post'):
            v = tk.BooleanVar(value=False)
            cb = ttk.Checkbutton(row, text=n, variable=v, command=lambda n=n: self.set_pause(n))
            cb.pack(side='left', padx=(0, 6))
            self.pause[n] = (v, cb)
        label('Ticker controls (right-click a lane)')
        self.human_state = ttk.Label(f, text='none', wraplength=320, foreground=self.pal['text2'])
        self.human_state.pack(anchor='w', fill='x', pady=(0, 6))
        label("Commands today (done only when the trader's ledger says so)")
        self.commands = ttk.Treeview(f, columns=('t', 'k', 'a', 's'), show='', height=4)
        for cid, w in (('t', 50), ('k', 60), ('a', 90), ('s', 240)):
            self.commands.column(cid, width=w, stretch=cid == 's')
        for key in ('up', 'down', 'warn'):
            self.commands.tag_configure(key, foreground=self.pal[key])
        self.commands.pack(fill='x')
        self.human_note = ttk.Label(f, text='', foreground=self.pal['warn'])
        self.human_note.pack(anchor='w')
        self.busy = ttk.Label(f, text='', foreground=self.pal['warn'])
        self.busy.pack(anchor='w', pady=4)
        self.log = tk.Text(f, height=8, wrap='word', borderwidth=1, relief='solid', font=('TkDefaultFont', 9))
        for key in ('up', 'down', 'text', 'text2'):
            self.log.tag_configure(key, foreground=self.pal[key])
        self.log.configure(state='disabled')
        self.log.pack(fill='both', expand=True)
        ttk.Label(f, text=f"Runs {home}/automate/osa_trader.sh", foreground=self.pal['muted'],
                  wraplength=320).pack(anchor='w', pady=(4, 0))
        self.update_state()

    def set_core(self, name: str, root: str, production: bool) -> None:
        self.core = '' if production else name
        self.root = root
        self.sent = []
        self.update_state()

    def set_api(self, api: str) -> None:
        self.api = api
        self.sent = []
        self.update_state()

    def human_path(self) -> str:
        return human_dir(self.root, self.api, self.mode())

    def update_state(self) -> None:
        mode = self.mode()
        m = read_kill_file(f"{broker_own_dir(self.root, self.api)}/KILL_{mode}")
        a = read_kill_file(f"{self.root}/trading/KILL")
        b = find_broker(self.api)
        who = f"{b[1] if b else self.api} {mode}"
        framework = b is not None and not b[2] and mode != 'dry_run'
        self.mode_kill.configure(text=who + ': ' + ('framework only (not built yet)' if framework else kill_text(m)),
                                 foreground=self.pal['down'] if m['present'] else self.pal['up'])
        self.all_kill.configure(text=kill_text(a), foreground=self.pal['down'] if a['present'] else self.pal['up'])
        self.human_ok = trader_has_human_controls(self.home)
        doc = load_human_controls(self.human_path(), today())
        for n, (v, cb) in self.pause.items():
            on = doc['pause_entries'].get(n) is True
            if v.get() != on:
                v.set(on)
            cb.state(['!disabled'] if self.human_ok else ['disabled'])
        self.human_state.configure(text=human_summary(doc))
        self.human_note.configure(text='' if self.human_ok else
                                  'Not read by the installed trader yet:\nneeds broker/human.py.')

    def log_line(self, line: str, tag: str = 'text2') -> None:
        self.log.configure(state='normal')
        self.log.insert('end', line + '\n', tag)
        self.log.see('end')
        self.log.configure(state='disabled')

    def confirm(self, title: str, what: str) -> bool:
        from tkinter import messagebox
        mode = self.mode()
        text = (f"{title}\n\nAccount: {'LIVE (real money)' if mode == 'live' else mode}\n\n{what}\n\nThe trader reads it "
                f"in its next pass (about 30 s while something is held or working, else the next 5 minute cycle).\n"
                f"File: {self.human_path()}")
        return messagebox.askyesno('Confirm human control', text, default='no',
                                   icon='warning' if mode == 'live' else 'question', parent=self.frame)

    def record_human(self, action: str, ticker: str, detail: str, ok: bool) -> None:
        append_human_action(self.root, {'time': now_iso(), 'action': action, 'mode': self.mode(), 'ticker': ticker,
                                        'detail': detail, 'reason': self.reason.get(), 'rc': 0 if ok else 1,
                                        'file': self.human_path(), 'user': os.environ.get('USER', '')})

    def set_pause(self, session: str) -> None:
        on = self.pause[session][0].get()
        which = 'all sessions' if session == 'all' else f"the {session} session"
        what = (f"No new entries in {which} today. Working buys, held positions and exits are left alone." if on
                else f"New entries in {which} allowed again (within the trader's own limits).")
        if not self.human_ok or not self.confirm('Pause new entries' if on else 'Resume new entries', what):
            self.update_state()
            return
        doc = load_human_controls(self.human_path(), today())
        doc['pause_entries'][session] = on
        if on and self.reason.get():
            doc['pause_entries']['reason'] = self.reason.get()
        error = save_human_controls(self.human_path(), doc)
        self.record_human('pause_entries' if on else 'resume_entries', '', session, not error)
        self.log_line(now_iso()[11:] + '  ' + ('pause ' if on else 'resume ') + which + (': ' + error if error else ''),
                      'down' if error else 'up')
        self.update_state()

    def set_ticker(self, ticker: str, key: str, value, what: str) -> None:
        if not self.human_ok or not self.confirm(f"{ticker}: {what}", what + ' (today only; never more size or a looser limit).'):
            return
        doc = load_human_controls(self.human_path(), today())
        t = doc['tickers'].get(ticker)
        if not isinstance(t, dict):
            t = doc['tickers'][ticker] = {}
        t[key] = value
        if self.reason.get():
            t['reason'] = self.reason.get()
        if t.get('block') is not True and jnum(t, 'size_factor', 1.0) >= 1 and jnum(t, 'buy_offset_pct', 0.0) == 0:
            doc['tickers'].pop(ticker, None)      # a ticker back at its defaults leaves the file
        error = save_human_controls(self.human_path(), doc)
        self.record_human('set_' + key, ticker, json.dumps(value), not error)
        self.log_line(f"{now_iso()[11:]}  {ticker}: {what}" + (': ' + error if error else ''), 'down' if error else 'up')
        self.update_state()

    def command(self, ticker: str, action: str, what: str, extra: dict | None = None) -> None:
        if not self.human_ok or not self.confirm(f"{ticker}: {action.replace('_', ' ')}", what):
            return
        cid, error = write_human_command(self.human_path(), ticker, action, self.reason.get(), extra)
        self.record_human(action, ticker, cid, not error)
        if not error:
            self.sent.append((cid, ticker, action, now_iso()))
        self.log_line(f"{now_iso()[11:]}  {ticker}: {action}" +
                      (f" sent, waiting for the trader ({cid})" if not error else ': ' + error), 'down' if error else 'text2')

    def ticker_menu(self, widget, x_root: int, y_root: int, lane: Lane) -> None:
        from tkinter import messagebox, simpledialog
        tk = self.tk
        ticker = lane.ticker
        held, working_buys = lane.held() > 0, lane.working_buys() > 0
        doc = load_human_controls(self.human_path(), today())
        t = doc['tickers'].get(ticker) if isinstance(doc['tickers'].get(ticker), dict) else {}
        blocked = t.get('block') is True
        size, offset = jnum(t, 'size_factor', 1.0), jnum(t, 'buy_offset_pct', 0.0)
        menu = tk.Menu(widget, tearoff=False)
        menu.add_command(label=ticker + ('' if self.human_ok else ' (trader update needed)'), state='disabled')
        menu.add_separator()
        chart = chart_trade_argv(self.home, ticker, self.mode(), self.core)
        if chart:
            menu.add_command(label=f"Chart trade {ticker} (manual order window, chart only)",
                             command=lambda: subprocess.Popen(chart, start_new_session=True, stdout=subprocess.DEVNULL,
                                                              stderr=subprocess.DEVNULL))
            menu.add_separator()

        def add(m, label, enable, f):
            m.add_command(label=label, command=f, state='normal' if enable and self.human_ok else 'disabled')
        add(menu, 'Unblock new entries' if blocked else 'Block new entries today', True,
            lambda: self.set_ticker(ticker, 'block', not blocked,
                                    'allow new entries again' if blocked else 'no new entry today'))
        sizes, offsets = tk.Menu(menu, tearoff=False), tk.Menu(menu, tearoff=False)
        for f in (0.75, 0.5, 0.25):
            add(sizes, 'x%.2g' % f + ('  (now)' if size == f else ''), size != f,
                lambda f=f: self.set_ticker(ticker, 'size_factor', f, 'new entries sized x%.2g' % f))
        add(sizes, 'back to full size', size < 1, lambda: self.set_ticker(ticker, 'size_factor', 1.0, 'new entries at full size'))
        for o in (-0.5, -1.0, -2.0):
            add(offsets, '%.1f%%' % o + ('  (now)' if offset == o else ''), offset != o,
                lambda o=o: self.set_ticker(ticker, 'buy_offset_pct', o, 'new entry buys priced %.1f%% lower' % o))
        add(offsets, "back to the trader's price", offset != 0,
            lambda: self.set_ticker(ticker, 'buy_offset_pct', 0.0, "new entry buys at the trader's price"))
        menu.add_cascade(label='Size new entries down', menu=sizes)
        menu.add_cascade(label='Buy lower', menu=offsets)
        menu.add_separator()
        for o in lane.orders:
            if o.side != 'BUY' or o.purpose != 'entry' or not o.working():
                continue
            om = tk.Menu(menu, tearoff=False)
            cid, leg, limit, qty = o.client_order_id, o.leg, o.limit_price, o.quantity
            add(om, 'Cancel this buy', True, lambda cid=cid, leg=leg, limit=limit, qty=qty: self.command(
                ticker, 'cancel_order', 'Cancels the pending buy %s (%.0f @ %.2f). The other orders stay.' % (leg, qty, limit),
                {'order': cid}))

            def reprice(cid=cid, leg=leg, limit=limit):
                v = simpledialog.askstring('Reprice buy', 'New limit for %s (under %.2f):' % (leg, limit),
                                           initialvalue='%.2f' % (limit * 0.99), parent=self.frame)
                try:
                    px = float(v) if v else 0.0
                except ValueError:
                    return
                if not v:
                    return
                if px <= 0 or px >= limit:
                    messagebox.showinfo('Reprice buy', 'A buy only moves lower.', parent=self.frame)
                    return
                self.command(ticker, 'reprice_buy', 'Moves the pending buy %s from %.2f to %.2f.' % (leg, limit, px),
                             {'order': cid, 'price': px})
            add(om, 'Reprice lower...', o.order_type == 'LIMIT', reprice)
            menu.add_cascade(label='Pending %s: buy %.0f @ %.2f' % (leg, qty, limit), menu=om)
        if held:
            stop = 0.0
            for o in lane.orders:
                if o.order_type == 'STOP_LOSS' and o.working():
                    stop = max(stop, o.stop_price)
            if stop <= 0 and 'Stop_Exit' in lane.levels:
                stop = lane.levels['Stop_Exit']
            last = lane.last_price

            def raise_stop(stop=stop, last=last):
                v = simpledialog.askstring(
                    'Raise stop', 'New stop for %s (above %.2f%s):'
                    % (ticker, stop, ', under the last %.2f' % last if last > 0 else ''),
                    initialvalue='%.2f' % ((stop + last) / 2 if last > 0 else stop * 1.01), parent=self.frame)
                try:
                    px = float(v) if v else 0.0
                except ValueError:
                    return
                if not v:
                    return
                if px <= stop or (last > 0 and px >= last):
                    messagebox.showinfo('Raise stop', 'A stop only moves up, and stays under the last price.', parent=self.frame)
                    return
                self.command(ticker, 'raise_stop', 'Raises the stop from %.2f to %.2f (the resting stop orders are '
                             'replaced; the watched stop moves too).' % (stop, px), {'price': px})
            add(menu, 'Raise the stop... (now %.2f%s)' % (stop, ', last %.2f' % last if last > 0 else ''), True, raise_stop)
        menu.add_separator()
        add(menu, 'Cancel working buys', working_buys, lambda: self.command(
            ticker, 'cancel_buys', "Cancels the ticker's working entry buys now. It is not entered again today."))
        add(menu, 'Sell now', held, lambda: self.command(
            ticker, 'sell_now', "Cancels the ticker's orders and sells what the trader holds with a marketable limit "
                                'order, kept marketable until it fills. Shares the trader did not buy are never sold.'))
        try:
            menu.tk_popup(x_root, y_root)
        finally:
            menu.grab_release()

    def update_commands(self, events: list) -> None:
        rows = command_rows(self.sent, events)
        self.commands.delete(*self.commands.get_children())
        for r in rows:
            tag = 'up' if r[3].startswith('done') else ('down' if r[3].startswith('expired') else 'warn')
            self.commands.insert('', 'end', values=r, tags=(tag,))
        if not rows:
            self.commands.insert('', 'end', values=('none', '', '', ''))

    # ---- the osa_trader.sh actions ----
    def ask(self, action: tuple, confirmed: bool = False) -> None:
        from tkinter import messagebox
        if self.process is not None:
            return
        cmd = trader_command(self.home, action, self.mode(), self.reason.get(), self.api, self.core)
        if not os.path.exists(cmd['argv'][0]):
            messagebox.showerror('OSA trader control', 'The trader script is not there:\n' + cmd['argv'][0], parent=self.frame)
            return
        if not confirmed and not messagebox.askyesno(
                'Confirm trader action', cmd['text'], default='no',
                icon='warning' if self.mode() == 'live' and cmd['uses_mode'] else 'question', parent=self.frame):
            return
        self.cmd, self.tries = cmd, 0
        self.log_line(f"{now_iso()[11:]}  {cmd['label']} ({cmd['target']})", 'text')
        self.run()

    def run(self) -> None:
        self.tries += 1
        for b in self.buttons:
            b.configure(state='disabled')
        self.busy.configure(text='running...' if self.tries == 1 else f"a trader run holds the lock: try {self.tries}")
        try:
            self.process = subprocess.Popen(self.cmd['argv'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                            stdin=subprocess.DEVNULL)
        except OSError:
            self.process = None
            self.log_line('ERROR - could not start ' + self.cmd['argv'][0], 'down')
            self.busy.configure(text='')
            for b in self.buttons:
                b.configure(state='normal')
            return
        self.result = None
        proc = self.process

        def wait():
            out, err = proc.communicate()
            self.result = (proc.returncode, out or '', err or '')
        threading.Thread(target=wait, daemon=True).start()
        self.frame.after(200, self._poll)

    def _poll(self) -> None:
        if self.result is None:
            self.frame.after(200, self._poll)
            return
        rc, out, err = self.result
        self.process = None
        if LOCK_BUSY in out and self.tries < MAX_TRIES:
            self.frame.after(RETRY_MS, self.run)
            return
        self.busy.configure(text='')
        for b in self.buttons:
            b.configure(state='normal')
        text = out + ''.join(line + '\n' for line in err.splitlines() if 'WARNING' in line or 'ERROR' in line)
        text = text.rstrip('\n ')
        if LOCK_BUSY in out:
            text = f"gave up: the lock was busy for {MAX_TRIES * RETRY_MS // 1000} s"
        self.log_line(('done: ' if rc == 0 else f"rc {rc}: ") + (text or '(no output)'), 'up' if rc == 0 else 'down')
        append_human_action(self.root, {'time': now_iso(), 'action': self.cmd['label'], 'mode': self.cmd['mode'],
                                        'reason': self.cmd['reason'], 'command': self.cmd['argv'], 'rc': rc,
                                        'output': text[:2000], 'tries': self.tries, 'user': os.environ.get('USER', '')})
        self.update_state()
        if self.on_done:
            self.on_done()


class App:
    def __init__(self, opt: dict, master=None):
        import tkinter as tk
        from tkinter import ttk
        from .window_icon import set_window_icon
        self.tk, self.ttk = tk, ttk
        self.opt = dict(opt)
        self.win = master or tk.Tk(className=WM_CLASS)
        set_window_icon(self.win)
        from .legal_notices import add_legal_menu
        add_legal_menu(self.win)   # Help > About / Legal Notices
        self.pal = palette()
        self.win.title(TITLE)
        self.win.geometry('1500x940')
        self.win.configure(background=self.pal['bg'])
        style = ttk.Style(self.win)
        if 'clam' in style.theme_names():
            style.theme_use('clam')
        import tkinter.font as tkfont
        style.configure('Treeview', rowheight=max(22, tkfont.nametofont('TkDefaultFont').metrics('linespace') + 6))
        self.ts = TradesState()
        self.idle = 0
        self.control = None
        self.cores = load_cores(self.opt['main_root'])
        self._build()
        self.load_days()
        self.ts.following_today = not self.opt.get('day')
        self.open_day(self.opt.get('day') or today())
        self._timer = self.win.after(1000, self.on_timer)

    def _build(self):
        tk, ttk = self.tk, self.ttk
        self.status = ttk.Label(self.win, text='', anchor='w', padding=(6, 2))
        self.status.pack(fill='x', side='bottom')
        outer = ttk.Frame(self.win)
        outer.pack(fill='both', expand=True)
        side = None
        if self.opt.get('control', True):     # the control panel runs the window's full height, on the right
            side = ttk.Notebook(outer, width=380)
            side.pack(side='right', fill='y', padx=(0, 6), pady=6)
        main = ttk.Frame(outer)
        main.pack(side='left', fill='both', expand=True)
        self.header = tk.Canvas(main, height=HEADER_HEIGHT, highlightthickness=0, background=self.pal['bg'])
        self.header.pack(fill='x')
        bar = ttk.Frame(main, padding=(10, 4))
        bar.pack(fill='x')
        ttk.Label(bar, text='Core').pack(side='left')
        self.core_var = tk.StringVar()
        labels = [c.label() for c in self.cores]
        cur = next((c.label() for c in self.cores if c.name == self.opt.get('core')), labels[0])
        self.core_var.set(cur)
        cb = ttk.Combobox(bar, textvariable=self.core_var, values=labels, state='readonly', width=22)
        cb.pack(side='left', padx=(4, 12))
        cb.bind('<<ComboboxSelected>>', lambda _e: self.on_core())
        ttk.Label(bar, text='Broker').pack(side='left')
        self.broker_var = tk.StringVar(value=next(b[1] + ('' if b[2] else ' (framework)') for b in BROKERS
                                                  if b[0] == self.opt['api']) if find_broker(self.opt['api']) else 'WeBull')
        cb = ttk.Combobox(bar, textvariable=self.broker_var, state='readonly', width=14,
                          values=[b[1] + ('' if b[2] else ' (framework)') for b in BROKERS])
        cb.pack(side='left', padx=(4, 6))
        cb.bind('<<ComboboxSelected>>', lambda _e: self.on_broker())
        self.side_var = tk.StringVar(value={'short': 'Short', 'night': 'Overnight'}.get(self.opt['side'], 'Long'))
        cb = ttk.Combobox(bar, textvariable=self.side_var, values=['Long', 'Short', 'Overnight'], state='readonly', width=8)
        cb.pack(side='left', padx=(0, 12))
        cb.bind('<<ComboboxSelected>>', lambda _e: self.on_side())
        ttk.Label(bar, text='Mode').pack(side='left')
        self.mode_var = tk.StringVar(value=self.opt['mode'])
        cb = ttk.Combobox(bar, textvariable=self.mode_var, values=list(MODES), state='readonly', width=10)
        cb.pack(side='left', padx=(4, 12))
        cb.bind('<<ComboboxSelected>>', lambda _e: self.on_mode())
        ttk.Label(bar, text='Day').pack(side='left')
        self.day_var = tk.StringVar()
        self.day_box = ttk.Combobox(bar, textvariable=self.day_var, state='readonly', width=11)
        self.day_box.pack(side='left', padx=(4, 16))
        self.day_box.bind('<<ComboboxSelected>>', lambda _e: self.on_day())
        self.info = ttk.Label(bar, text='', foreground=self.pal['muted'])
        self.info.pack(side='left', fill='x', expand=True)
        self.charts = tk.Canvas(main, height=CHART_HEIGHT, highlightthickness=0, background=self.pal['bg'])
        self.charts.pack(fill='x')
        self.header.bind('<Configure>', lambda _e: self.paint())
        self.charts.bind('<Configure>', lambda _e: self.paint())
        self.book = ttk.Notebook(main)
        self.book.pack(fill='both', expand=True, padx=6, pady=6)
        self.trees = {}
        for key, name, cols in TABS:
            frame, tree = make_table(self.book, cols, self.pal)
            self.book.add(frame, text=name)
            self.trees[key] = tree
        if side is not None:
            self.control = TraderControlPanel(side, self.opt['root'], self.opt['osa_home'], lambda: self.opt['mode'],
                                              self.opt['api'], self.pal)
            c = find_core(self.opt['main_root'], self.opt.get('core', ''))
            self.control.set_core(c.name, c.root, c.production)
            side.add(self.control.frame, text='Trader')
            self.control.on_done = lambda: self.ts.src.poll() and self.redraw()
            for key in ('open', 'trips', 'working'):
                self.trees[key].bind('<Button-3>', lambda e, k=key: self.ticker_menu(k, e))

    # ---- pickers ----
    def load_days(self):
        days = trader_days(self.opt['root'], self.opt['api'], self.opt['mode'], self.opt['side'])
        if today() not in days:
            days.insert(0, today())
        self.day_box.configure(values=days)

    def open_day(self, day: str):
        self.ts.src.open(self.opt['root'], self.opt['api'], self.opt['mode'], day, self.opt['side'], self.opt['main_root'])
        self.ts.history = {}
        values = list(self.day_box.cget('values'))
        if day not in values:
            self.day_box.configure(values=[day] + values)
        self.day_var.set(day)
        self.redraw()

    def on_mode(self):
        self.opt['mode'] = self.mode_var.get()
        self.load_days()
        self.open_day(today())

    def on_core(self):
        c = next(c for c in self.cores if c.label() == self.core_var.get())
        self.opt['core'], self.opt['root'] = c.name, c.root
        self.opt['mode'] = 'paper' if c.production else c.run_mode
        self.mode_var.set(self.opt['mode'])
        if self.control:
            self.control.set_core(c.name, c.root, c.production)
        self.ts.history = {}
        self.load_days()
        self.open_day(today())

    def on_side(self):
        self.opt['side'] = {'Short': 'short', 'Overnight': 'night'}.get(self.side_var.get(), 'long')
        self.ts.history = {}
        self.load_days()
        self.open_day(today())

    def on_broker(self):
        title = self.broker_var.get().replace(' (framework)', '')
        self.opt['api'] = next((b[0] for b in BROKERS if b[1] == title), 'webull')
        if self.control:
            self.control.set_api(self.opt['api'])
        self.ts.history = {}
        self.load_days()
        self.open_day(today())

    def on_day(self):
        d = self.day_var.get()
        self.ts.following_today = d == today()
        self.open_day(d)

    # ---- drawing ----
    def paint(self):
        for cv in (self.header, self.charts):
            cv.delete('all')
        w = max(self.header.winfo_width(), 200)
        draw_header(Painter(self.header, self.pal), w, self.ts)
        cw, ch = max(self.charts.winfo_width(), 200), max(self.charts.winfo_height(), CHART_HEIGHT)
        draw_charts(Painter(self.charts, self.pal), cw, ch, self.ts)

    def redraw(self):
        ts = self.ts
        ts.rebuild()
        live = ts.src.mode == 'live'
        self.win.title(f"{TITLE} - {'LIVE' if live else ts.src.mode} - {ts.src.day}")
        tables = table_rows(ts)
        for i, (key, name, _cols) in enumerate(TABS):
            rows, colours = tables[key]
            set_rows(self.trees[key], rows, colours)
            self.book.tab(i, text=f"{name} ({len(rows)})")
        self.info.configure(text=f"{len(ts.src.events)} events, {len(ts.src.quotes.series)} quoted tickers, last event "
                                 f"{clock_text(ts.day.last_event_secs)}" if ts.src.file_exists()
                            else 'no trader file for this day')
        self.status.configure(text=ts.src.tail.path + '   (read only)')
        self.paint()
        return True

    def ticker_menu(self, key: str, event):
        tree = self.trees[key]
        item = tree.identify_row(event.y)
        if not item or not self.control:
            return
        tree.selection_set(item)
        if self.ts.src.day != today():
            from tkinter import messagebox
            messagebox.showinfo('OSA trader control', "Controls act on today's trading: pick today's day first.",
                                parent=self.win)
            return
        ticker = str(tree.item(item, 'values')[0])
        lane = next((ln for ln in self.ts.day.lanes if ln.ticker == ticker), None) or Lane(ticker=ticker)
        self.control.ticker_menu(tree, event.x_root, event.y_root, lane)

    def on_timer(self):
        try:
            if self.ts.following_today and self.ts.src.day != today():
                self.load_days()
                self.open_day(today())
            else:
                if self.control:
                    self.control.update_state()
                    self.control.update_commands(self.ts.src.events if self.ts.src.day == today() else [])
                if self.ts.src.poll():
                    self.redraw()
                else:
                    self.idle += 1
                    if self.idle % 30 == 0 and self.ts.src.day == today():
                        self.redraw()
        finally:
            self._timer = self.win.after(1000, self.on_timer)

    def close(self):
        try:
            self.win.after_cancel(self._timer)
        except Exception:
            pass
        self.win.destroy()


def resolve_options(data=None, core='', mode=None, api='webull', side='long', day=None, osa_home=None,
                    control=True) -> dict:
    """The C++ main's options: the core's own data root, a dev core on its run mode unless --mode is given."""
    main_root = data or default_data_root()
    c = find_core(main_root, core or '')
    m = mode or ('paper' if c.production else c.run_mode)
    return {'main_root': main_root, 'core': c.name, 'root': c.root, 'mode': m, 'api': api or 'webull',
            'side': side or 'long', 'day': day or '', 'osa_home': osa_home or default_osa_home(), 'control': control}


def run(opt: dict) -> int:
    app = App(opt)
    app.win.protocol('WM_DELETE_WINDOW', app.close)
    app.win.mainloop()
    return 0


def smoke(opt: dict) -> int:
    """Opens the window, draws it once and closes (the start test)."""
    app = App(opt)
    app.win.update()
    app.paint()
    app.win.update()
    app.close()
    return 0

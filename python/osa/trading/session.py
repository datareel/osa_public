# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""One core's trading session: its virtual account, the broker, the risk gate every entry goes through, and its
journal. The books (cash, positions, the day's counts, open orders) are rebuilt from journal.jsonl on start, so a
restart continues the same day (recover()).

Files (folder = <data>/cores/<name>/<day>/, inside the twin's data folder):
  journal.jsonl     every order, fill, cancel and refusal, and the end-of-day snapshot (the books' source)
  decisions.jsonl   what the core's model decided and why
"""
import enum
import json
import os
from dataclasses import dataclass, field

import math

from osa.broker import Fill, Order, OrderIntent, OrderType, Purpose, VirtualBroker, order_type_name, purpose_name
from osa.broker.fill_rules import fill_rules_at
from osa.calendar import market as cal
from osa.calendar.macro import macro_pause_at
from osa.core.cnum import cdiv, is_int
from osa.core.json_io import append_jsonl, read_jsonl
from osa.core.types import PX_SCALE, Dir, Side, _llround, dollars, px, side_name, side_of
from osa.settings.settings import is_ai_model
from osa.store.options_lean import OptionsLean

from . import audit_hooks as audit
from .borrow import borrow_check, borrow_check_since
from .level2_book import book_read_json
from .owner_controls import OwnerControls
from .ticker_cap import TickerCapMode, ticker_cap_json, ticker_cap_mode_name, ticker_cap_over


@dataclass
class Position:
    """A long position, or a short one (qty = shares sold short, cost = what the sales took in, held = the cash held
    for it: short_margin_pct of the sale value, its proceeds included)."""
    qty: int = 0
    cost: int = 0
    realized: int = 0
    held: int = 0

    def avg(self):
        return cdiv(self.cost, self.qty) if self.qty > 0 else 0


@dataclass
class ClosedTrade:
    symbol: str = ""
    pnl: int = 0
    closed: int = 0
    side: Dir = Dir.Long


@dataclass
class DayState:
    cash: int = 0
    realized: int = 0
    sold: int = 0                                   # the proceeds of the longs sold today (A456)
    entries: int = 0
    losses: int = 0
    positions: dict = field(default_factory=dict)   # symbol -> Position
    shorts: dict = field(default_factory=dict)      # symbol -> Position (the short book)
    closed: list = field(default_factory=list)
    entered: set = field(default_factory=set)       # symbols with any entry fill today (either side)
    lost: set = field(default_factory=set)          # symbols with a losing round trip today
    # A222: the longs carried in for their next-bar exit (A201): the days each has been carried so far
    carried: dict = field(default_factory=dict)
    carried_short: dict = field(default_factory=dict)   # the same for the shorts carried in for their next-bar cover


def _pos(book, sym):
    p = book.get(sym)
    if p is None:
        p = book[sym] = Position()
    return p


@dataclass
class EntryGuard:
    """An outer check on new entries set by the manager. enforce: an entry is refused "<kind>: <why>"; shadow: it
    goes ahead. Either way one "entry_guard" decision per symbol and kind. Exits are never held back."""
    kind: str = ""
    enforce: bool = False
    why: str = ""
    from_t: int = 0
    until: int = 0            # A156: entries at or after this time are not held (a logged readiness release); 0: no end
    cancel_working: bool = False

    def applies(self, now):
        return now >= self.from_t and not (self.until and now >= self.until)


@dataclass
class Carry:
    """A position held across the day's end into the next session: a long an AI core in virtual holds, or what the
    day-end flatten could not close (next bar). side Short: cost = what it was sold for, held = the cash held against
    it; always carried for its next-bar cover. Only a short's record has "side" and "held"."""
    symbol: str = ""
    qty: int = 0
    cost: int = 0
    realized: int = 0
    last: int = 0
    from_day: str = ""
    plan: object = None
    side: Dir = Dir.Long
    held: int = 0

    def to_json(self):
        j = {"symbol": self.symbol, "qty": self.qty, "cost": self.cost, "realized": self.realized, "last": self.last,
             "from_day": self.from_day}
        if self.plan is not None:
            j["plan"] = self.plan
        if self.side == Dir.Short:
            j["side"] = "short"
            j["held"] = self.held
        return j

    @staticmethod
    def from_json(j):
        """The carry, or None."""
        if (not isinstance(j, dict) or not isinstance(j.get("symbol"), str) or not is_int(j.get("qty"))
                or not is_int(j.get("cost"))):
            return None
        c = Carry(j["symbol"], j["qty"], j["cost"])
        c.realized = j["realized"] if is_int(j.get("realized")) else 0
        c.last = j["last"] if is_int(j.get("last")) else 0
        c.from_day = j["from_day"] if isinstance(j.get("from_day"), str) else ""
        c.plan = j.get("plan")
        if j.get("side", "long") not in ("long", "short"):
            return None   # never a guess on which side it is
        if j.get("side") == "short":
            c.side = Dir.Short
            c.held = j["held"] if is_int(j.get("held")) else 0
        return c if c.qty > 0 and c.cost > 0 else None


def carried_for_next_bar(c):
    """A201: a long carried out because the day-end flatten found no bar (plan exit "next_bar"), or (12/25) a short
    still held at the day's end in virtual."""
    return isinstance(c.plan, dict) and c.plan.get("exit", "") == "next_bar"


def carried_days(c):
    """A222: the days it has been carried (plan "carried", 1 when absent)."""
    if not isinstance(c.plan, dict) or not is_int(c.plan.get("carried")):
        return 1
    return max(1, c.plan["carried"])


def carried_out(day_folder):
    """The positions a day carries out: its journal's carry_out records, when the day finished (its snapshot is
    there)."""
    out, finished = [], False
    for r in read_jsonl(os.path.join(day_folder, "journal.jsonl"))[0]:
        if not isinstance(r, dict):
            continue
        t = r.get("type", "")
        # only the first day end's: a restart after the close wrote them again before (the next day multiplied them)
        if t == "carry_out" and not finished:
            c = Carry.from_json(r)
            if c is not None:
                out.append(c)
        if t == "snapshot":
            finished = True
    return out if finished else []


@dataclass
class Recovered:
    """recover()'s answer: true when the books were rebuilt (or there was nothing to rebuild); why says what failed."""
    ok: bool = True
    why: str = ""

    def __bool__(self):
        return self.ok


@dataclass
class SubmitResult:
    ok: bool = False
    id: int = 0
    reason: str = ""


class GateMode(enum.Enum):
    Rules = "rules"
    AiVirtualFree = "ai_virtual_free"


def gate_mode(c):
    """An AI core in virtual (not the production core) sets its own risk; every other core is on the rules gate."""
    if c.model == "ai_trader" and c.run_mode == "virtual" and not c.production:
        return GateMode.AiVirtualFree
    return GateMode.Rules


def gate_mode_name(m):
    return m.value


def short_reserve(value, margin_pct):
    """The cash a short holds beyond its own proceeds: (short_margin_pct - 100)% of the sale value."""
    return _llround(float(value) * (margin_pct - 100.0) / 100.0)


def _fmt_money(m):
    return json.dumps(dollars(m))


def _order_price(o):
    return o.limit if o.type == OrderType.Limit else o.stop


def _cash_needed(t, o, cost, open_orders):
    working = short_working = 0
    for w in open_orders:
        if w.in_.purpose != Purpose.Entry:
            continue
        v = _order_price(w.in_) * w.in_.qty
        if w.in_.side == Side.Buy:
            working += v
        elif w.in_.side == Side.Short:
            short_working += v
    is_short = o.side == Side.Short
    return (working + short_reserve(short_working, t.short_margin_pct)
            + (short_reserve(cost, t.short_margin_pct) if is_short else cost))


def regular_flatten_minute(t, day):
    """Every core, extended hours or not, is flattened before the bell (A152): min(flatten_at, the close - 5)."""
    return min(t.flatten_at, cal.close_minute(day) - 5)


def post_flatten_minute(t, day):
    """extended_hours on: post_flatten_at, kept at the same distance before the post session's end; off: -1."""
    if not t.extended_hours:
        return -1
    end = cal.session_end_minute(day, cal.Session.Post)
    lead = max(1, 1200 - t.post_flatten_at)
    return max(cal.close_minute(day) + 1, end - lead)


def _clamp(v, lo, hi):
    return max(lo, min(v, hi))


def regular_entry_end_minute(t, day):
    """A492: on an early close day the entry end keeps its distance to that day's flatten, 30 minutes at most."""
    flat = regular_flatten_minute(t, day)
    if not cal.is_early_close(day):
        return min(t.entry_end, t.flatten_at, flat)
    return min(t.entry_end, flat - _clamp(t.flatten_at - t.entry_end, 0, 30))


def post_entry_end_minute(t, day):
    if not t.extended_hours:
        return -1
    flat = post_flatten_minute(t, day)
    if not cal.is_early_close(day):
        return min(t.post_entry_end, flat)
    return min(t.post_entry_end, flat - _clamp(t.post_flatten_at - t.post_entry_end, 0, 30))


def risk_check(t, o, day, open_orders, now, mode=GateMode.Rules):
    """The risk gate: "" when the entry may go, else the reason. Pure."""
    is_short = o.side == Side.Short
    if (o.side != Side.Buy and not is_short) or o.purpose != Purpose.Entry:
        return "the risk gate checks entry buys and short sales only"
    if is_short:
        if not t.allow_short:
            return "allow_short is off"
        if o.symbol in t.hard_to_borrow:
            return "hard to borrow"
        lp = day.positions.get(o.symbol)
        if lp is not None and lp.qty > 0:
            return "held long: a short sale would sell those shares"
    else:
        sp = day.shorts.get(o.symbol)
        if sp is not None and sp.qty > 0:
            return "held short: a buy would cover it"
    if o.qty <= 0:
        return "no shares (the risk or the position limit sizes it to 0)"
    price = _order_price(o)
    if mode == GateMode.AiVirtualFree:
        if price <= 0:
            return "no price"
        if cal.session_at(now) == cal.Session.Closed:
            return "the market is closed"
        if _cash_needed(t, o, price * o.qty, open_orders) > day.cash:
            return "not enough cash"
        return ""
    # one entry per position: no second opening order on the same side while held or an entry is working
    book = day.shorts if is_short else day.positions
    held = book.get(o.symbol)
    if held is not None and held.qty > 0:
        return "one entry per position: " + o.symbol + " is already held (no add, no averaging down)"
    for w in open_orders:
        if w.in_.purpose == Purpose.Entry and w.in_.symbol == o.symbol and w.in_.side == o.side:
            return "one entry per position: " + o.symbol + " already has a working entry (no add, no scaling in)"
    if o.qty > t.max_shares:
        return "over max_shares"
    if price <= 0:
        return "no price"
    if t.min_price > 0 and price < px(t.min_price):
        return "price under min_price"
    if t.max_price > 0 and price > px(t.max_price):
        return "price over max_price"
    et = cal.to_et(now)
    ses = cal.session_at(now)
    m = et.minute
    window = False
    # no entry at or after the day's flatten (A125, A492)
    if ses == cal.Session.Regular:
        window = t.regular_entry_not_before <= m < regular_entry_end_minute(t, et.date)
    elif ses == cal.Session.Pre:
        window = t.extended_hours and t.pre_entry_not_before <= m < t.pre_entry_end
    elif ses == cal.Session.Post:
        window = t.extended_hours and m < post_entry_end_minute(t, et.date)
    if not window:
        return "outside the entry window (" + cal.session_name(ses) + ")"
    if day.realized <= -px(t.max_daily_loss):
        return "max_daily_loss reached (" + _fmt_money(day.realized) + ")"
    if t.max_losses_per_day > 0 and day.losses >= t.max_losses_per_day:
        return "max_losses_per_day reached"
    if t.max_trades_per_day > 0 and day.entries >= t.max_trades_per_day:
        return "max_trades_per_day reached"
    cost = price * o.qty
    if cost > px(t.max_position_dollars) + PX_SCALE:
        return "over max_position_dollars"
    if o.risk_stop > 0:
        if not is_short and o.risk_stop >= price:
            return "the stop is not under the buy"
        if is_short and o.risk_stop <= price:
            return "the stop is not over the sale"
        risk = ((o.risk_stop - price) if is_short else (price - o.risk_stop)) * o.qty
        if risk > px(t.max_risk_per_trade) + PX_SCALE:
            return "over max_risk_per_trade"
    names, short_names = set(), set()
    held_cost = working = short_value = short_working = 0
    for s, p in day.positions.items():
        if p.qty > 0:
            names.add(s)
            held_cost += p.cost
    for s, p in day.shorts.items():
        if p.qty > 0:
            short_names.add(s)
            short_value += p.cost
    for w in open_orders:
        if w.in_.purpose != Purpose.Entry:
            continue
        v = _order_price(w.in_) * w.in_.qty
        if w.in_.side == Side.Buy:
            names.add(w.in_.symbol)
            working += v
        elif w.in_.side == Side.Short:
            short_names.add(w.in_.symbol)
            short_working += v
    if not is_short and o.symbol not in names and len(names) >= t.max_open_positions:
        return "max_open_positions reached"
    if is_short and o.symbol not in short_names and len(short_names) >= t.short_max_positions:
        return "short_max_positions reached"
    if held_cost + working + short_value + short_working + cost > px(t.max_total_exposure) + PX_SCALE:
        return "over max_total_exposure"
    if _cash_needed(t, o, cost, open_orders) > day.cash:
        return "not enough cash"
    return ""


def order_json(o):
    i = o.in_
    return {"type": "order", "id": o.id, "symbol": i.symbol, "side": side_name(i.side), "otype": order_type_name(i.type),
            "qty": i.qty, "limit": i.limit, "stop": i.stop, "purpose": purpose_name(i.purpose), "tag": i.tag,
            "risk_stop": i.risk_stop, "placed": o.placed}


def fill_json(f):
    return {"type": "fill", "id": f.order_id, "symbol": f.symbol, "side": side_name(f.side), "qty": f.qty,
            "price": f.price, "t": f.t, "purpose": purpose_name(f.purpose), "tag": f.tag}


@dataclass
class Liquidity:
    """A214: what the 1 minute bar cache holds for one symbol in [from, to): bars and their dollar volume.
    known False: no bar file was ever read for it (the floor then does not apply)."""
    known: bool = False
    bars: int = 0
    dollars: int = 0


@dataclass
class NewsAnswer:
    """H18: the news veto's answer for a long entry."""
    refuse: bool = False
    why: str = ""


def liquidity_window(t, now):
    """The window (from, to, minutes) of an entry at `now`: the last liquidity_window_min minutes, cut at the start of
    now's session (04:00, 09:30, the close)."""
    to = now
    frm = now - t.liquidity_window_min * 60
    et = cal.to_et(now - 60)
    ses = cal.session_at(now - 60)
    open_ = 570 if ses == cal.Session.Regular else cal.close_minute(et.date) if ses == cal.Session.Post else 240
    start = cal.from_et(et.date, open_)
    if frm < start:
        frm = start
    if frm > to:
        frm = to
    return frm, to, int((to - frm) // 60)


def level2_check(t, side, b):
    """Level 2 (docs/level2.md): "" when the book lets the entry through, else why. mode require_buyers_strong needs a
    fresh book with a bid / ask ratio of level2_min_bid_ask_ratio or more (a short: 1 / it or less); shadow / enforce
    refuse a long when sellers lead the book, a short when buyers do (no fresh book trades as before)."""
    mode = t.level2_mode
    if mode == "off":
        return ""
    buy = side == Side.Buy
    ratio = "%.2f" % b.ratio
    if mode == "require_buyers_strong":
        mn = t.level2_min_bid_ask_ratio
        if not b.known:
            return "no fresh book (" + b.why + ")"
        if b.ratio <= 0:
            return "the book has no bid / ask ratio (" + b.full_book + ")"
        if buy and b.ratio < mn:
            return "bid / ask ratio %s under %.2f" % (ratio, mn)
        if not buy and b.ratio > 1 / mn:
            return "bid / ask ratio %s over %.2f for a short" % (ratio, 1 / mn)
        return ""
    if not b.known:
        return ""   # shadow / enforce: no fresh book trades as before (no_level2)
    if buy and b.full_book in ("sellers_lead", "sellers_strong"):
        return "sellers lead the book (%s, bid / ask ratio %s)" % (b.full_book, ratio)
    if not buy and b.full_book in ("buyers_lead", "buyers_strong"):
        return "buyers lead the book (%s, bid / ask ratio %s)" % (b.full_book, ratio)
    return ""


def liquidity_floor_check(t, l, window_min):
    """A214: "" when the entry may go (or the floor does not apply), else why. The floor is scaled to the part of
    the window inside the session (rounded up for bars)."""
    if not l.known or t.liquidity_window_min <= 0 or window_min <= 0:
        return ""
    part = min(1.0, float(window_min) / t.liquidity_window_min)
    need_bars = int(math.ceil(t.liquidity_min_bars * part - 1e-9))
    need_dollars = t.liquidity_min_dollars * part
    few = t.liquidity_min_bars > 0 and l.bars < need_bars
    thin = t.liquidity_min_dollars > 0 and dollars(l.dollars) < need_dollars
    if not few and not thin:
        return ""
    return "%d bars and $%.0f in the last %d min (floor %d bars, $%.0f)" % (l.bars, dollars(l.dollars), window_min,
                                                                         need_bars, need_dollars)


@dataclass
class _MustClose:
    o: object = None
    tries: int = 0


_PURPOSES = {"target": Purpose.Target, "stop": Purpose.Stop, "exit": Purpose.Exit, "flatten": Purpose.Flatten}
_OTYPES = {"MARKET": OrderType.Market, "STOP": OrderType.Stop}


class Session:
    def __init__(self, cfg, folder, day):
        """folder: where the journal and decisions go ("" = keep nothing on disk, for tests)."""
        self.cfg = cfg
        self._folder = folder
        self._day = day
        self.broker = VirtualBroker()
        self.st = DayState(cash=px(cfg.trade.virtual_cash))
        self._refusals = 0
        self.origin = ""
        self._last_refusal = {}
        self.venue = None
        self.guards = []
        self._guard_noted = set()
        self.macro = []
        self.borrow = None                # the day's borrow facts (trading/borrow.py; None: no check)
        self._borrow_noted = set()        # symbol|status pairs with their "borrow" decision written today
        self.lean = None
        self.cap = None
        self._cap_noted = set()
        self._cap_shadow = self._cap_refused = 0
        self.owner_ = OwnerControls()     # A485: kept through recover()
        self.day_ended = False            # the day end (snapshot) is written, or recovered from the journal
        self.liq = None                   # A214: the liquidity floor's source (None: the floor does not apply)
        self.l2 = None                    # Level 2 (docs/level2.md): the book source (None: no book, no check)
        self._l2_noted = set()
        self._liq_noted = set()
        self.news = None                  # H18: the news veto's source
        self._news_noted = set()
        self.halts = None                 # A493: the halts source
        self._marks = {}                  # each symbol's last bar close
        self.open_loss_ = None            # the virtual daily loss with open P/L, once a day
        self._flags = []                  # (key, text) to alert (take_flags)
        self._must_close = {}             # A458: symbol -> _MustClose

    # --- accessors -------------------------------------------------------------------------------------------------
    def day_state(self):
        return self.st

    def config(self):
        return self.cfg

    def set_config(self, c):
        prod = self.cfg.production
        self.cfg = c
        self.cfg.production = prod

    def set_production(self, p):
        self.cfg.production = p

    def set_origin(self, o):
        """"" (a live day) or e.g. "replay": every journal and decision record then carries "origin"."""
        self.origin = o

    def held(self, s):
        p = self.st.positions.get(s)
        return p.qty if p else 0

    def held_short(self, s):
        p = self.st.shorts.get(s)
        return p.qty if p else 0

    def open_orders(self, s=""):
        return self.broker.open_orders(s)

    def day(self):
        return self._day

    def journal_path(self):
        return os.path.join(self._folder, "journal.jsonl") if self._folder else ""

    def folder(self):
        return self._folder

    def refusals(self):
        return self._refusals

    def set_entry_guards(self, g):
        self.guards = list(g)

    def set_macro_events(self, major):
        self.macro = list(major)

    def set_borrow(self, facts):
        """The day's borrow facts (trading/borrow.py BorrowFacts; None until the manager sets them = no check, as on
        the days before them). From settings.shortable_check_since a rules core's short sale is refused "not
        shortable at the broker" (unless settings.allow_locate_shorts); "unknown" (no list of the day) refuses
        nothing; every short entry's status is written once a symbol a day."""
        self.borrow = facts

    def set_options_lean(self, src):
        self.lean = src

    def set_ticker_cap(self, src):
        self.cap = src

    def set_venue(self, v):
        self.venue = v

    def owner(self):
        """A485: what the owner set by hand today (OwnerControls)."""
        return self.owner_

    def set_liquidity(self, src):
        self.liq = src

    def set_level2(self, src):
        """Level 2 (docs/level2.md): a FileLevel2Source / FixedLevel2Source (trading/level2_book.py)."""
        self.l2 = src

    def set_news_veto(self, src):
        self.news = src

    def set_halts(self, src):
        self.halts = src

    def halt(self, symbol, now):
        return self.halts.get(symbol, now) if self.halts is not None else None

    def set_fill_rules(self, r):
        self.broker.set_fill_rules(r)

    def open_loss(self):
        """A virtual core's max_daily_loss reached with its open positions' P/L (logged, not refused); None: not."""
        return self.open_loss_

    def flag(self, key, text):
        """Things the owner is told once (key, text): the manager raises each as an alert."""
        self._flags.append((key, text))

    def take_flags(self):
        f, self._flags = self._flags, []
        return f

    # --- records ---------------------------------------------------------------------------------------------------
    def _journal(self, rec, now):
        rec = dict(rec)
        rec["time"] = cal.et_iso(now)
        if self.origin:
            rec["origin"] = self.origin
        if self._folder:
            append_jsonl(self.journal_path(), rec)
        audit.journal_event(self.cfg.name, self.cfg.model == "ai_trader", rec, now)

    def note(self, record, now):
        self._journal(record, now)

    def decision(self, record, now):
        if not self._folder:
            return
        r = dict(record)
        r["time"] = cal.et_iso(now)
        if self.origin:
            r["origin"] = self.origin
        append_jsonl(os.path.join(self._folder, "decisions.jsonl"), r)

    def _refuse(self, o, reason, now):
        """A retried order refused for the same reason again is journaled once."""
        key = o.symbol + "|" + purpose_name(o.purpose)
        if self._last_refusal.get(key) == reason:
            return False
        self._last_refusal[key] = reason
        self._refusals += 1
        self._journal({"type": "refused", "symbol": o.symbol, "side": side_name(o.side), "purpose": purpose_name(o.purpose),
                       "qty": o.qty, "reason": reason}, now)
        return True

    # --- orders ----------------------------------------------------------------------------------------------------
    def submit(self, o, now):
        """Entry buys and short sales go through the guards and risk_check; exits are checked against the shares."""
        r = SubmitResult()
        t = self.cfg.trade
        if o.side in (Side.Buy, Side.Short):
            if o.purpose == Purpose.Entry:
                for g in self.guards:
                    if not g.applies(now):
                        continue
                    k = g.kind + "|" + o.symbol
                    if k not in self._guard_noted:
                        self._guard_noted.add(k)
                        self.decision({"type": "entry_guard", "kind": g.kind, "symbol": o.symbol,
                                       "side": side_name(o.side), "mode": "enforce" if g.enforce else "shadow",
                                       "filter": "refuse" if g.enforce else "shadow_would_refuse", "why": g.why}, now)
                    if g.enforce and not r.reason:
                        r.reason = g.kind + ": " + g.why
            if o.purpose == Purpose.Entry and not r.reason and o.tag != "manual":
                r.reason = self.owner_.holds(o.symbol, now)   # A485
            if o.purpose == Purpose.Entry and not r.reason and t.pause_on_major_event:
                e = macro_pause_at(self.macro, now, t.pause_window_min)
                if e is not None:
                    r.reason = ("macro_pause: %s at %s ET (no new entry %d min before to %d min after)"
                                % (e.name, e.time, t.pause_window_min, t.pause_window_min))
            # the broker's borrow facts (trading/borrow.py): written for every core from shortable_check_since (nothing
            # before that time, so earlier days replay as they ran); a rules core's short is refused only when the
            # day's list says not shortable (a missing or stale list is "unknown" and passes)
            if o.side == Side.Short and o.purpose == Purpose.Entry and not r.reason and self.borrow is not None:
                since = borrow_check_since(t)
                if since > 0 and now >= since:
                    st, asof, why = borrow_check(self.cfg, self.borrow, o.symbol, now)
                    k = o.symbol + "|" + st
                    if k not in self._borrow_noted:
                        self._borrow_noted.add(k)
                        self.decision({"type": "borrow", "symbol": o.symbol, "status": st, "asof": asof,
                                       "filter": "refuse" if why else "pass", "why": why}, now)
                    if why:
                        r.reason = why
            if o.purpose == Purpose.Entry and not r.reason and t.options_lean_filter and self.lean is not None:
                l = self.lean.get(o.symbol, now)
                if (o.side == Side.Buy and l.lean == "bearish") or (o.side == Side.Short and l.lean == "bullish"):
                    r.reason = "options_lean: " + l.lean + " (" + l.why + ")"
            if not r.reason:
                r.reason = risk_check(t, o, self.st, self.broker.open_orders(), now, gate_mode(self.cfg))
            # max_daily_loss counts closed trades only. A virtual core also checks the open positions' P/L at their
            # last bar, log only (virtual is not real: it trades and is logged)
            if (o.purpose == Purpose.Entry and not r.reason and self.cfg.run_mode == "virtual" and t.max_daily_loss > 0
                    and self.open_loss_ is None):
                open_ = 0
                for sym in sorted(self.st.positions):
                    p = self.st.positions[sym]
                    if p.qty > 0 and sym in self._marks:
                        open_ += self._marks[sym] * p.qty - p.cost
                for sym in sorted(self.st.shorts):
                    p = self.st.shorts[sym]
                    if p.qty > 0 and sym in self._marks:
                        open_ += p.cost - self._marks[sym] * p.qty
                total = self.st.realized + open_
                if open_ < 0 and total <= -px(t.max_daily_loss):
                    self.open_loss_ = {"symbol": o.symbol, "realized": dollars(self.st.realized), "open": dollars(open_),
                                       "total": dollars(total), "limit": t.max_daily_loss, "at": cal.et_iso(now)}
                    d = dict(self.open_loss_)
                    d.update({"type": "daily_loss_open", "mode": "shadow", "filter": "shadow_would_refuse",
                              "why": "max_daily_loss reached with the open positions' P/L (virtual: logged, not refused)"})
                    self.decision(d, now)
            if (o.purpose == Purpose.Entry and not r.reason and self.cap is not None and not is_ai_model(self.cfg.model)
                    and self.cap.settings().mode != TickerCapMode.Off):
                cs = self.cap.settings()
                add = _order_price(o) * o.qty
                own = self.exposure(o.symbol)
                others = self.cap.others(o.symbol, now)
                over = ticker_cap_over(cs, others, own, add)
                if over:
                    enforce = cs.mode == TickerCapMode.Enforce
                    if o.symbol not in self._cap_noted:
                        self._cap_noted.add(o.symbol)
                        self.decision({"type": "ticker_cap", "symbol": o.symbol, "side": side_name(o.side),
                                       "mode": ticker_cap_mode_name(cs.mode),
                                       "filter": "refuse" if enforce else "shadow_would_refuse", "why": over,
                                       "order_dollars": dollars(add), "own_dollars": dollars(own),
                                       "others_dollars": dollars(others.dollars), "others": list(others.cores),
                                       "settings": ticker_cap_json(cs)}, now)
                        if enforce:
                            self._cap_refused += 1
                        else:
                            self._cap_shadow += 1
                    if enforce:
                        r.reason = "ticker_cap: " + over
            # A214: the liquidity floor (rules cores only): a symbol the 1 minute cache shows trading too thinly
            if (o.purpose == Purpose.Entry and not r.reason and self.liq is not None and t.liquidity_floor
                    and not is_ai_model(self.cfg.model)):
                frm, to, win = liquidity_window(t, now)
                l = self.liq.get(o.symbol, frm, to)
                why = liquidity_floor_check(t, l, win)
                if why:
                    refuse = t.liquidity_floor_refuse   # A285: logged only unless liquidity_floor_refuse
                    if o.symbol not in self._liq_noted:
                        self._liq_noted.add(o.symbol)
                        self.decision({"type": "liquidity_floor", "symbol": o.symbol, "side": side_name(o.side),
                                       "filter": "refuse" if refuse else "shadow_would_refuse", "why": why,
                                       "bars": l.bars, "dollars": dollars(l.dollars), "window_min": win,
                                       "settings": {"liquidity_window_min": t.liquidity_window_min,
                                                    "liquidity_min_bars": t.liquidity_min_bars,
                                                    "liquidity_min_dollars": t.liquidity_min_dollars}}, now)
                    if refuse:
                        r.reason = "liquidity_floor: " + why
            # Level 2 (docs/level2.md): the rules cores' book check; the AI cores get the book as data only
            if (o.purpose == Purpose.Entry and not r.reason and self.l2 is not None and not is_ai_model(self.cfg.model)
                    and t.level2_mode != "off"):
                b = self.l2.get(o.symbol, now, t.level2_max_age_sec)
                why = level2_check(t, o.side, b)
                mode = t.level2_mode
                refuse = bool(why) and mode in ("enforce", "require_buyers_strong")
                verdict = ("refuse" if refuse else "shadow_would_refuse") if why else "pass" if b.known else "no_level2"
                k = o.symbol + "|" + verdict
                if k not in self._l2_noted:
                    self._l2_noted.add(k)
                    self.decision({"type": "level2", "symbol": o.symbol, "side": side_name(o.side), "mode": mode,
                                   "filter": verdict, "why": why or b.why, "book": book_read_json(b),
                                   "settings": {"level2_max_age_sec": t.level2_max_age_sec,
                                                "level2_min_bid_ask_ratio": t.level2_min_bid_ask_ratio}}, now)
                if refuse:
                    r.reason = "level2: " + why
                if refuse and not b.known and hasattr(self.l2, "want"):
                    self.l2.want(o.symbol, now)   # the wanted list (off unless the depth job's wanted_list is on)
            # H18: the news veto (off by default)
            if (o.purpose == Purpose.Entry and o.side == Side.Buy and not r.reason and self.news is not None
                    and t.news_veto):
                a = self.news.check(o.symbol, now, t)
                k = o.symbol + ("|r" if a.refuse else "|a")
                if a.why and k not in self._news_noted:
                    self._news_noted.add(k)
                    self.decision({"type": "news_veto", "symbol": o.symbol, "filter": "refuse" if a.refuse else "allow",
                                   "why": a.why, "settings": {"news_veto_hours": t.news_veto_hours}}, now)
                if a.refuse:
                    r.reason = "news_veto: " + a.why
        elif o.side == Side.Cover:
            covering = sum(w.in_.qty for w in self.broker.open_orders(o.symbol)
                           if w.in_.side == Side.Cover and w.in_.type == o.type)
            if o.qty <= 0:
                r.reason = "no shares to cover"
            elif o.qty > self.held_short(o.symbol):
                r.reason = "covering more than sold short"
            elif o.type != OrderType.Market and covering + o.qty > self.held_short(o.symbol):
                r.reason = "the same kind of cover already covers the shares"
        else:
            selling = sum(w.in_.qty for w in self.broker.open_orders(o.symbol)
                          if w.in_.side == Side.Sell and w.in_.type == o.type)
            if o.qty <= 0:
                r.reason = "no shares to sell"
            elif o.qty > self.held(o.symbol):
                r.reason = "selling more than held"
            elif o.type != OrderType.Market and selling + o.qty > self.held(o.symbol):
                r.reason = "the same kind of sell already covers the shares"
        if not r.reason and self.venue is not None:
            r.reason = self.venue.pre_submit(o, self, now)
        if r.reason:
            self._refuse(o, r.reason, now)
            return r
        r.ok = True
        r.id = self.broker.submit(o, now)
        self._journal(order_json(self.broker.order(r.id)), now)
        # Level 2: the book as it was at each entry placed (every core with a source; a decision, the journal as is)
        if self.l2 is not None and o.purpose == Purpose.Entry and t.level2_mode != "off":
            self.decision({"type": "level2_at_entry", "symbol": o.symbol, "side": side_name(o.side), "id": r.id,
                           "book": book_read_json(self.l2.get(o.symbol, now, t.level2_max_age_sec))}, now)
        if self.venue is not None:
            why = self.venue.send(self.broker.order(r.id), self, now)
            if why:
                self.broker.cancel(r.id)
                self._journal({"type": "cancel", "id": r.id, "why": "not sent: " + why, "broker": True}, now)
                self._refuse(o, why, now)
                self._must_close_(o, why, now)
                r.ok = False
                r.reason = why
        return r

    def cancel_guarded_entries(self, now):
        for g in self.guards:
            if not g.enforce or not g.cancel_working or not g.applies(now):
                continue
            for o in self.broker.open_orders():
                if o.in_.purpose == Purpose.Entry:
                    self.cancel(o.id, now, g.kind + ": " + g.why)
            return

    def exposure(self, symbol):
        """This core's exposure in a ticker: the cost held (long and short) and its working entry orders."""
        m = 0
        lp = self.st.positions.get(symbol)
        if lp is not None and lp.qty > 0:
            m += lp.cost
        sp = self.st.shorts.get(symbol)
        if sp is not None and sp.qty > 0:
            m += sp.cost
        for w in self.broker.open_orders(symbol):
            if w.in_.purpose == Purpose.Entry:
                m += _order_price(w.in_) * w.in_.qty
        return m

    def ticker_cap_status(self):
        return {"mode": ticker_cap_mode_name(self.cap.settings().mode) if self.cap is not None else "none",
                "shadow_would_refuse": self._cap_shadow, "refused": self._cap_refused,
                "checked": self.cap is not None and not is_ai_model(self.cfg.model)}

    def options_lean(self, symbol, now):
        if self.lean is None:
            return OptionsLean(why="no options lean source")
        return self.lean.get(symbol, now)

    def cycle(self, now, last):
        if self.venue is None:
            return []
        fills = self.venue.poll(self, now, last)
        self._retry_closes(now)
        return fills

    def _must_close_(self, o, why, now):
        """A458: a sale at the market refused while the broker still holds the shares for a stop or target whose
        cancel is pending: tried again each cycle until the shares are gone (the owner's manual sale is not)."""
        if self.venue is None or o.type != OrderType.Market or o.tag == "manual":
            return
        if o.purpose not in (Purpose.Exit, Purpose.Flatten):
            return
        m = self._must_close.setdefault(o.symbol, _MustClose())
        m.o = o
        m.tries += 1
        self._journal({"type": "close_retry", "symbol": o.symbol, "tries": m.tries, "why": why}, now)
        if m.tries == 3:
            audit.stop_failed(self.cfg.name, is_ai_model(self.cfg.model), o.symbol, side_name(o.side), 0, o.qty, why, now,
                              "the broker refused to close it %d times: still tried every minute, check it by hand"
                              % m.tries)

    def _retry_closes(self, now):
        for sym in sorted(dict(self._must_close)):
            mc = self._must_close.get(sym)
            if mc is None:
                continue
            o = OrderIntent(**vars(mc.o))
            have = self.held_short(o.symbol) if o.side == Side.Cover else self.held(o.symbol)
            working = any(w.in_.side == o.side and w.in_.type == OrderType.Market
                          for w in self.broker.open_orders(o.symbol))
            if have <= 0:
                self._must_close.pop(sym, None)
            if have <= 0 or working:
                continue
            for w in self.broker.open_orders(o.symbol):
                if w.in_.side == o.side:
                    self.cancel(w.id, now, "closing the position (tried again)")
            o.qty = min(o.qty, have)
            if self.submit(o, now).ok:
                self._must_close.pop(sym, None)

    def external_fill(self, oid, qty, price, t, final):
        """A fill the venue reported for a booked order. (fill, ok)."""
        o = self.broker.order(oid)
        if o is None or qty <= 0:
            return Fill(), False
        f = Fill(oid, o.in_.symbol, o.in_.side, qty, price, t, o.in_.purpose, o.in_.tag)
        if f.side == Side.Sell:
            f.qty = min(f.qty, self.held(f.symbol))
        if final:
            self.broker.cancel(oid)
        if f.qty <= 0:
            return Fill(), False
        self._apply_fill(f)
        rec = fill_json(f)
        rec["broker"] = True
        rec["final"] = final
        self._journal(rec, t)
        return f, True

    def external_end(self, oid, why, now):
        w = self.broker.order(oid)
        i = w.in_ if w is not None else OrderIntent()
        if not self.broker.cancel(oid):
            return
        self._journal({"type": "cancel", "id": oid, "why": why, "broker": True}, now)
        # A458: a closing sale the broker took and then ended (rejected, expired) with shares still held
        if (self.held_short(i.symbol) if i.side == Side.Cover else self.held(i.symbol)) > 0:
            self._must_close_(i, why, now)

    def apply_config(self, c, changes, now, detail=""):
        """A changed core.json picked up at the start of a cycle (a virtual_cash change moves the cash)."""
        self.st.cash += px(c.trade.virtual_cash) - px(self.cfg.trade.virtual_cash)
        prod = self.cfg.production
        self.cfg = c
        self.cfg.production = prod
        rec = {"type": "config", "changes": changes, "enabled": c.enabled}
        if detail:
            rec["detail"] = detail
        self._journal(rec, now)

    def cancel(self, oid, now, why=""):
        if self.venue is not None:
            o = self.broker.order(oid)
            if o is None or not o.open:
                return False
            if not self.venue.cancel(o, self, now):
                self._journal({"type": "cancel_failed", "id": oid, "why": why}, now)
                return False
        if not self.broker.cancel(oid):
            return False
        self._journal({"type": "cancel", "id": oid, "why": why}, now)
        return True

    # --- the books -------------------------------------------------------------------------------------------------
    def _apply_fill(self, f):
        if f.side in (Side.Short, Side.Cover):
            self._apply_short_fill(f)
            return
        st = self.st
        p = _pos(st.positions, f.symbol)
        if f.side == Side.Buy:
            if p.qty == 0:
                p.realized = 0
                if f.purpose == Purpose.Entry:
                    st.entries += 1
            p.qty += f.qty
            p.cost += f.price * f.qty
            st.cash -= f.price * f.qty
            st.entered.add(f.symbol)
            return
        q = min(f.qty, p.qty)
        if q <= 0:
            return
        basis = cdiv(p.cost * q, p.qty)
        pnl = f.price * q - basis
        p.qty -= q
        p.cost -= basis
        p.realized += pnl
        st.cash += f.price * q
        st.sold += f.price * q
        st.realized += pnl
        if p.qty == 0:
            st.carried.pop(f.symbol, None)   # A222: a carried long sold: no longer carried
            st.closed.append(ClosedTrade(f.symbol, p.realized, f.t))
            if p.realized < 0:
                st.losses += 1
                st.lost.add(f.symbol)
            p.cost = 0

    def _apply_short_fill(self, f):
        """A short sale takes (margin - 1) x its value from the cash and holds margin x its value; a cover gives back
        its part of what is held less what the cover pays. Net: sold at S, covered at C makes (S - C) a share."""
        st = self.st
        p = _pos(st.shorts, f.symbol)
        value = f.price * f.qty
        if f.side == Side.Short:
            if p.qty == 0:
                p.realized = 0
                if f.purpose == Purpose.Entry:
                    st.entries += 1
            reserve = short_reserve(value, self.cfg.trade.short_margin_pct)
            p.qty += f.qty
            p.cost += value
            p.held += value + reserve
            st.cash -= reserve
            st.entered.add(f.symbol)
            return
        q = min(f.qty, p.qty)
        if q <= 0:
            return
        basis = cdiv(p.cost * q, p.qty)
        release = cdiv(p.held * q, p.qty)
        pnl = basis - f.price * q
        p.qty -= q
        p.cost -= basis
        p.held -= release
        p.realized += pnl
        st.cash += release - f.price * q
        st.realized += pnl
        if p.qty == 0:
            st.carried_short.pop(f.symbol, None)   # a carried short covered: no longer carried
            st.closed.append(ClosedTrade(f.symbol, p.realized, f.t, Dir.Short))
            if p.realized < 0:
                st.losses += 1
                st.lost.add(f.symbol)
            p.cost = 0
            p.held = 0

    def on_bar(self, symbol, bar):
        """One finished bar: the broker's fills applied to the books (returned for the strategy)."""
        if bar.c > 0:
            self._marks[symbol] = bar.c   # the open positions' P/L (the virtual daily loss log)
        if self.venue is not None:
            return []
        return self._take_fills(symbol, bar, self.broker.on_bar(symbol, bar), None)

    def stops_on_fill_bar(self, symbol, bar):
        """A191: after an entry filled in `bar`, its just placed exit stops checked on the same bar (virtual only)."""
        if self.venue is not None:
            return []
        return self._take_fills(symbol, bar, self.broker.stops_on_fill_bar(symbol, bar),
                                "the stop placed for an entry that filled in this bar: the bar traded through it (A191)")

    def exits_on_late_bar(self, symbol, bar):
        """A199: a bar that landed after its minute was traded: its exits only (virtual only)."""
        if self.venue is not None:
            return []
        return self._take_fills(symbol, bar, self.broker.exits_on_late_bar(symbol, bar),
                                "a bar that landed after its minute was traded: an exit it reached (A199)")

    def exits_on_quote(self, q, start, would=None):
        """A214: a held symbol with no 1 minute bar in the minute starting at `start`: its exits checked against the
        quote (fills journaled with "exit_via" and the quote), one "quote_check" decision. With a venue nothing is
        filled: the fills the quote would make go to `would` (a list) and are journaled "quote_exit_alert"."""
        now = start + 60
        quote = {"bid": q.bid, "ask": q.ask, "t": q.t, "seen": q.seen}

        def via(f):
            o = self.broker.order(f.order_id)
            if o is not None and o.in_.type == OrderType.Market:
                return "quote_carried"   # A222: a carried position's next-bar exit
            return "quote_stop" if o is not None and o.in_.type == OrderType.Stop else "quote_target"
        if self.venue is not None:
            hits = self.broker.exits_on_quote(q, start, False)
            for f in hits:
                self._journal({"type": "quote_exit_alert", "id": f.order_id, "symbol": q.symbol, "exit_via": via(f),
                               "price": f.price, "quote": quote,
                               "why": "no 1 minute bar: the quote reached this exit; a PROD core's exits are its "
                                      "broker's (alert only, A214)"}, now)
            self.decision({"type": "quote_check", "symbol": q.symbol, "quote": quote,
                           "result": "alert_only" if hits else "none"}, now)
            if would is not None:
                would[:] = hits
            return []
        out = []
        result = "none"
        for f in self.broker.exits_on_quote(q, start, True):
            h = self.held(q.symbol) if f.side == Side.Sell else self.held_short(q.symbol)
            if h <= 0:
                self._journal({"type": "cancel", "id": f.order_id,
                               "why": "nothing held when it filled" if f.side == Side.Sell else "nothing short when it filled"},
                              now)
                continue
            f.qty = min(f.qty, h)
            v = via(f)
            self._apply_fill(f)
            fj = fill_json(f)
            fj["exit_via"] = v
            fj["quote"] = quote
            fj["why"] = ("a short carried past its day end with no 1 minute bar: covered at the first usable ask"
                         if v == "quote_carried" and f.side == Side.Cover else
                         "a long carried past its day end (A201) with no 1 minute bar: sold at the first usable bid (A222)"
                         if v == "quote_carried" else
                         "no 1 minute bar this minute: the exit checked against the bid / ask quote (A214)")
            self._journal(fj, now)
            if result == "none":
                result = v
            out.append(f)
        self.decision({"type": "quote_check", "symbol": q.symbol, "quote": quote, "result": result}, now)
        return out

    def _take_fills(self, symbol, bar, raw, note):
        out = []
        for oid in self.broker.take_triggered():
            o = self.broker.order(oid)
            self._journal({"type": "stop_watch", "id": oid, "symbol": symbol, "stop": o.in_.stop if o else 0,
                           "bar_t": bar.t,
                           "why": "the stop traded through outside the regular session: a marketable exit at the next "
                                  "bar's open (no broker rests a stop there)"}, bar.t + 60)
        for f in raw:
            if f.side == Side.Sell:
                h = self.held(symbol)
                if h <= 0:
                    self._journal({"type": "cancel", "id": f.order_id, "why": "nothing held when it filled"}, bar.t + 60)
                    continue
                f.qty = min(f.qty, h)
            elif f.side == Side.Cover:
                h = self.held_short(symbol)
                if h <= 0:
                    self._journal({"type": "cancel", "id": f.order_id, "why": "nothing short when it filled"},
                                  bar.t + 60)
                    continue
                f.qty = min(f.qty, h)
            self._apply_fill(f)
            fj = fill_json(f)
            if note:
                fj["why"] = note
            self._journal(fj, bar.t + 60)
            out.append(f)
        return out

    def flatten(self, now, why):
        """Cancel every open order, sell every position and cover every short at the market."""
        for o in self.broker.open_orders():
            self.cancel(o.id, now, why)
        for sym in sorted(self.st.positions):
            p = self.st.positions[sym]
            if p.qty > 0:
                self.submit(OrderIntent(symbol=sym, side=Side.Sell, type=OrderType.Market, qty=p.qty,
                                        purpose=Purpose.Flatten, tag="flat"), now)
        for sym in sorted(self.st.shorts):
            p = self.st.shorts[sym]
            if p.qty > 0:
                self.submit(OrderIntent(symbol=sym, side=Side.Cover, type=OrderType.Market, qty=p.qty,
                                        purpose=Purpose.Flatten, tag="flat"), now)

    def _book_carry(self, c):
        """The day starts with its own virtual_cash: a long's cost is paid again; a short takes what is held against it
        beyond its own proceeds, as the sale did, so its cover gives the same cash as on the day it was sold."""
        sh = c.side == Dir.Short
        p = _pos(self.st.shorts if sh else self.st.positions, c.symbol)
        if p.qty == 0:
            p.realized = c.realized
        p.qty += c.qty
        p.cost += c.cost
        if sh:
            held = c.held if c.held > 0 else c.cost + short_reserve(c.cost, self.cfg.trade.short_margin_pct)
            p.held += held
            self.st.cash -= held - c.cost
        else:
            self.st.cash -= c.cost
        if carried_for_next_bar(c):
            (self.st.carried_short if sh else self.st.carried)[c.symbol] = carried_days(c)

    def carry_in(self, carries, now):
        for c in carries:
            self._book_carry(c)
            rec = c.to_json()
            rec["type"] = "carry_in"
            self._journal(rec, now)

    def end_of_day(self, now, last, plans=None):
        """The day's end: working orders are cancelled and a snapshot is written. In virtual, an AI core keeps its
        longs (carry_out); a rules core's long that the day-end flatten could not sell (no bar) is carried to the next
        session and sold there (A201, A222), and a short still held is carried and covered there. With a venue the
        shares stay at the broker (held_at_day_end)."""
        plans = plans or {}
        for o in self.broker.open_orders():
            self.cancel(o.id, now, "day end")
        # a restart after the day's end (the journal it recovered holds the snapshot): the day end is written once;
        # again, its carry_out records were read twice into the next session (each restart multiplied the carries)
        if self.day_ended:
            return
        self.day_ended = True
        st = self.st
        held_syms = [s for s in sorted(st.positions) if st.positions[s].qty > 0]
        carry = self.venue is None and gate_mode(self.cfg) == GateMode.AiVirtualFree
        for s in held_syms:
            p = st.positions[s]
            if self.venue is not None:
                self._journal({"type": "held_at_day_end", "symbol": s, "qty": p.qty}, now)
                continue
            if carry:
                c = Carry(s, p.qty, p.cost, p.realized, last.get(s, p.avg()), cal.iso(self._day), plans.get(s))
                rec = c.to_json()
                rec["type"] = "carry_out"
                self._journal(rec, now)
                continue
            # A201: a rules core in virtual whose day-end flatten found no bar keeps the shares: held_at_day_end,
            # carried out to the next session and sold there at the next real bar's open. A222: carried again, its
            # days counted in the plan ("carried": 2 on the second day; the first carry has no count)
            days = st.carried.get(s, 0) + 1
            plan = {"exit": "next_bar"}
            if days > 1:
                plan["carried"] = days
            self._journal({"type": "held_at_day_end", "symbol": s, "qty": p.qty,
                           "why": ("the day-end flatten found no bar again: carried for day %d, sold at the next "
                                   "session's first bar or usable quote (A222)" % days) if days > 1 else
                                  "the day-end flatten found no bar: held overnight and sold at the next real bar's "
                                  "open (A201)"}, now)
            c = Carry(s, p.qty, p.cost, p.realized, last.get(s, p.avg()), cal.iso(self._day), plan)
            rec = c.to_json()
            rec["type"] = "carry_out"
            self._journal(rec, now)
        short_syms = [s for s in sorted(st.shorts) if st.shorts[s].qty > 0]
        for s in short_syms:
            p = st.shorts[s]
            if self.venue is not None:
                self._journal({"type": "held_at_day_end", "symbol": s, "qty": p.qty, "side": "short"}, now)
                continue
            # owner 12/25: carried and covered at the next session's first real price, as a long is (A201, A222).
            # Before, a cover at the last price was booked at 20:00, at a price that could be hours old
            days = st.carried_short.get(s, 0) + 1
            plan = {"exit": "next_bar"}
            if days > 1:
                plan["carried"] = days
            mem = plans.get(s)   # the entry facts of an AI core's trade record, for the day the cover closes it
            if isinstance(mem, dict) and "memory" in mem:
                plan["memory"] = mem["memory"]
            self._journal({"type": "held_at_day_end", "symbol": s, "qty": p.qty, "side": "short",
                           "why": ("no bar and no usable quote all day: carried for day %d, covered at the next "
                                   "session's first bar or usable quote" % days) if days > 1 else
                                  "a short still held at the day's end: held overnight and covered at the next "
                                  "session's first bar or usable quote"}, now)
            c = Carry(s, p.qty, p.cost, p.realized, last.get(s, p.avg()), cal.iso(self._day), plan, Dir.Short, p.held)
            rec = c.to_json()
            rec["type"] = "carry_out"
            self._journal(rec, now)
        pos = {s: {"qty": p.qty, "cost": p.cost} for s, p in st.positions.items() if p.qty > 0}
        snap = {"type": "snapshot", "cash": st.cash, "realized": st.realized, "entries": st.entries,
                "losses": st.losses, "closed": len(st.closed), "positions": pos}
        any_short = any(c.side == Dir.Short for c in st.closed)
        sh = {s: {"qty": p.qty, "cost": p.cost} for s, p in st.shorts.items() if p.qty > 0}
        if self.venue is None and fill_rules_at(self.broker.fill_rules(), now - 1) is not None:
            snap["fills"] = "realistic"   # A435: marks the change in the results
        if any_short or sh:
            snap["shorts"] = sh
        self._journal(snap, now)

    def recover(self):
        """Rebuild the books and the open orders from journal.jsonl (a restart in the same day)."""
        path = self.journal_path()
        if not path or not os.path.exists(path):
            return Recovered()
        recs, bad = read_jsonl(path)
        if bad > 0:
            return Recovered(False, "%d bad line(s) in %s" % (bad, path))
        self.st = DayState(cash=px(self.cfg.trade.virtual_cash))
        rules = self.broker.fill_rules()
        self.broker = VirtualBroker()
        self.broker.set_fill_rules(rules)
        self._refusals = 0
        self._last_refusal = {}
        for r in recs:
            t = r.get("type", "") if isinstance(r, dict) else ""
            if t == "order":
                i = OrderIntent(symbol=r["symbol"], side=side_of(r["side"]),
                                type=_OTYPES.get(r["otype"], OrderType.Limit), qty=r["qty"], limit=r["limit"],
                                stop=r["stop"], purpose=_PURPOSES.get(r["purpose"], Purpose.Entry),
                                tag=r.get("tag", ""), risk_stop=r.get("risk_stop", 0))
                self.broker.restore(Order(r["id"], i, r["placed"], True))
            elif t == "stop_watch":
                self.broker.set_triggered(r["id"])
            elif t == "cancel":
                self.broker.cancel(r["id"])
            elif t == "fill":
                f = Fill(r["id"], r["symbol"], side_of(r["side"]), r["qty"], r["price"], r["t"],
                         _PURPOSES.get(r["purpose"], Purpose.Entry), r.get("tag", ""))
                if f.order_id and r.get("final", True):
                    self.broker.cancel(f.order_id)
                self._apply_fill(f)
            elif t == "carry_in":
                c = Carry.from_json(r)
                if c is not None:
                    self._book_carry(c)
            elif t == "snapshot":   # the day end is in the journal already
                self.day_ended = True
            elif t == "refused":
                self._refusals += 1
                self._last_refusal[r.get("symbol", "") + "|" + r.get("purpose", "")] = r.get("reason", "")
        return Recovered()

# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""A hold core's book: the account and the positions it carries from day to day (TAM swing holds, FAM long holds).
Unlike the SIP Session (one day, flat at the close) nothing is sold at the close: cash, shares, their cost and the stops
stay until a plan's own exit sells them.

Orders are DAY orders on the one VirtualBroker, filled on the day's bars: the morning step places them (before 09:30
on a daily bar, so they work on that day's bar), the evening step fills them and cancels the rest. The broker's
careful order in one bar applies: market, buys, sell stops, sell limits. A stop or market sell sells every share held;
a target sells at most what is left (a stop that sold everything leaves nothing for a target touched the same day).

Every buy goes through hold_check (the hold's money gate): max_exposure (cost held + working buys + this buy) and cash
(cash - working buys must pay for it). Equity = cash + every share at its last close (the mark).

Files (folder = <data>/cores/<name>/hold/, see manager.py for who writes them):
  book.json      the book after the last step (atomic replace); rebuilt from steps.jsonl when it is missing,
                 unreadable or behind
  journal.jsonl  what happened: adopt, skip, order, fill, cancel, refusal, stop_level, exit, retire, equity"""
import math
from dataclasses import dataclass, field

from osa.broker.broker import Order, OrderIntent, OrderType, Purpose, VirtualBroker, order_type_name, purpose_name
from osa.calendar import market as cal
from osa.core.cnum import cdiv, is_int, is_num
from osa.core.json_io import append_jsonl, dumps
from osa.core.splits import split_px, split_qty
from osa.core.types import PX_SCALE, Side, _llround, dollars, px, side_name, side_of
from osa.settings.settings import hold_settings_json, load_hold_settings
from osa.trading import audit_hooks as audit
from osa.trading.owner_controls import OwnerControls

from .plans import HoldTarget, hold_no_end, hold_plan_json, hold_stop_check, parse_hold_plan, split_hold_plan

NO_STOP = -1   # kNoStop: the hold AI took the stop away


def _opens(side):
    return side in (Side.Buy, Side.Short)


def _money(m):
    return dollars(m)


@dataclass
class HoldPosition:
    plan: object = None          # the plan's levels as adopted (targets, adds, stop, dates)
    open: bool = False           # False: waiting for its entry; True: shares were bought
    shares: int = 0
    cost: int = 0                # what the shares held cost
    invested: int = 0            # every buy
    proceeds: int = 0            # every sell
    realized: int = 0            # proceeds - the cost of the shares sold
    bought: int = 0              # every share bought (trade_memory: the entry price = invested / bought)
    stop: int = 0                # the stop now (raised to the cost after Sell 1 on TAM)
    # the hold AI's own stop in place of the plan's (A463; 0: none, NO_STOP: it took the stop away). The plan keeps its
    # own, so the risk taken is known
    ai_stop: int = 0
    adopted: str = ""
    entered: str = ""            # days
    filled: set = field(default_factory=set)   # legs filled: e a1 a2 ... t1 t2 t3
    exiting: str = ""            # why it sells everything at the next open ("" = not exiting)
    sold_by: str = ""            # the fill that sold its last share (for the close reason)
    splits: list = field(default_factory=list)   # the ex dates of the splits its shares already carry (A433)
    dividends: list = field(default_factory=list)   # the ex dates of the dividends it was paid (A439)
    exit_limit: int = 0          # the owner's sell limit: the exit is a DAY limit each day, the stop still works (0 = at the market)

    def selling_at_market(self):
        return bool(self.exiting) and self.exit_limit == 0

    def target_sold(self):
        return any(l and l[0] == "t" for l in self.filled)

    def is_short(self):
        """A short (A470): `shares` borrowed and sold, `cost` what they were sold for. That much of the cash is set
        aside against them (as a buy would spend it); covering gives it back with the gain or the loss."""
        return self.plan.is_short

    def value_at(self, price):
        return 2 * self.cost - price * self.shares if self.is_short() else price * self.shares

    def avg(self):
        return cdiv(self.cost, self.shares) if self.shares > 0 else 0


@dataclass
class ClosedHold:
    plan_id: str = ""
    symbol: str = ""
    adopted: str = ""
    closed: str = ""
    reason: str = ""
    invested: int = 0
    realized: int = 0
    entered: str = ""            # the day of the first buy ("" never bought)
    setup: str = ""              # the AI plan's setup
    ai: bool = False
    risk: int = 0                # what the stop risked: invested x (1 - stop / entry), 0 with no stop (the R multiple)
    rating: str = ""             # for trade_memory (a rules hold): the plan's rating and score, the shares bought
    score: float = 0.0
    bought: int = 0
    is_short: bool = False
    borrow: str = ""             # a short: HoldPlan.borrow


@dataclass
class HoldState:
    cash: int = 0
    positions: dict = field(default_factory=dict)   # by plan id
    closed: list = field(default_factory=list)      # oldest first
    skipped: dict = field(default_factory=dict)     # plan id -> why it was not adopted
    # manual buy tickets not adopted yet (by id): the next morning step offers them to the model with the plan book's
    # plans; adopted, skipped, expired or cancelled ones leave this list
    tickets: dict = field(default_factory=dict)
    marks: dict = field(default_factory=dict)       # symbol -> its last close
    last_open: str = ""
    last_close: str = ""                            # the days of the last morning / evening step
    # The day in steps (A467; all set by apply(), so a rebuild gives the same)
    last_start: str = ""                            # the day whose start step (09:30: the held shares' orders) ran
    last_bars: int = 0                              # the last step that fed 5-minute bars ...
    last_trade: int = 0                             # ... and the last trading pass
    fed: dict = field(default_factory=dict)         # symbol -> (its last 5-minute bar given today, its close)
    weekly_done: set = field(default_factory=set)   # the symbols whose FAM weekly close was checked today
    said: set = field(default_factory=set)          # what the journal says once a day (a refusal, a wait, a HALT)
    owner: OwnerControls = field(default_factory=OwnerControls)   # A485: what the owner set by hand, until lifted
    steps: int = 0                                  # step records applied
    ai_day: str = ""                                # hold_ai: the day of ai_cost ...
    ai_cost: float = 0.0                            # ... and what its AI calls cost that day (the cost cap)


@dataclass
class HoldFill:
    """A fill as the book applied it (qty = the shares that really changed hands)."""
    plan_id: str = ""
    fill: object = None


def hold_check(s, st, working_buys, cost, capped=True):
    """The money gate for a buy of `cost`: "" when it may go, else why not. capped False (hold_ai in virtual): the cash
    only, no max_exposure."""
    if cost <= 0:
        return "no shares"
    held = sum(p.cost for p in st.positions.values())
    if capped and held + working_buys + cost > px(s.max_exposure) + PX_SCALE // 100:
        return "max_exposure %s (held %s + working buys %s + this %s)" % (
            dumps(float(s.max_exposure)), dumps(_money(held)), dumps(_money(working_buys)), dumps(_money(cost)))
    if cost > st.cash - working_buys:
        return "cash %s (after working buys) under %s" % (dumps(_money(st.cash - working_buys)), dumps(_money(cost)))
    return ""


def hold_position_json(p):
    j = {"plan": hold_plan_json(p.plan), "open": p.open, "shares": p.shares, "cost": p.cost,
         "invested": p.invested, "proceeds": p.proceeds, "realized": p.realized, "stop": p.stop,
         "adopted": p.adopted, "entered": p.entered, "filled": sorted(p.filled), "exiting": p.exiting,
         "sold_by": p.sold_by, "bought": p.bought}
    if p.splits:
        j["splits"] = list(p.splits)
    if p.dividends:
        j["dividends"] = list(p.dividends)
    if p.exit_limit > 0:
        j["exit_limit"] = p.exit_limit
    if p.ai_stop != 0:
        j["ai_stop"] = p.ai_stop
    return j


def borrow_words(b):
    """What a record of a short says of its shares: "easy to borrow, no fee charged" ... "borrow not checked, ..."."""
    return ({"easy": "easy to borrow", "hard": "hard to borrow", "no": "not borrowable"}.get(b, "borrow not checked")
            + ", no fee charged")


def dividend_due(p, d, today):
    """The position is owed the dividend on `today` (held since before the ex date, not paid yet)."""
    return p.shares > 0 and bool(p.entered) and p.entered < d.ex_date and d.ex_date <= today and d.ex_date not in p.dividends


def _day_of(t):
    return cal.iso(cal.to_et(t).date)


class HoldBook:
    def __init__(self, s):
        self._s = s
        self._st = HoldState(cash=px(s.virtual_cash))
        self._broker = VirtualBroker()
        self._fills = []        # A435: the step's fill rules (from its record, never kept in book.json)
        self._order_plan = {}   # order id -> plan id
        self._journal = ""

    def set_journal(self, path):
        """Where journal records go ("" = nowhere)."""
        self._journal = path

    def journal(self, rec, now):
        if not self._journal:
            return
        rec["time"] = cal.et_iso(now)
        append_jsonl(self._journal, rec)
        audit.journal_event("", False, rec, now)

    def journal_once(self, key, rec, now):
        """The same, once a day for one key (the trading passes repeat what the first one found)."""
        if key not in self._st.said:
            self._st.said.add(key)
            self.journal(rec, now)

    def state(self):
        return self._st

    def settings(self):
        return self._s

    def apply_settings(self, s, now):
        """New settings from core.json: a virtual_cash change moves the cash by the difference."""
        a, b = hold_settings_json(self._s), hold_settings_json(s)
        if a == b:
            return
        changes = [{"key": "hold." + k, "old": a.get(k), "new": b[k]} for k in sorted(b) if a.get(k) != b[k]]
        diff = px(s.virtual_cash) - px(self._s.virtual_cash)
        self._st.cash += diff
        self._s = s
        self.journal({"type": "config", "changes": changes, "cash_moved": _money(diff)}, now)

    # ---- positions ----
    def mine(self, pid):
        """Held, waiting, closed or skipped."""
        if pid in self._st.positions or pid in self._st.skipped:
            return True
        return any(c.plan_id == pid for c in self._st.closed)

    def open_count(self):
        return len(self._st.positions)

    def adopt(self, p, now):
        self._st.positions[p.id] = HoldPosition(plan=p, stop=p.stop, adopted=_day_of(now))
        rec = {"type": "adopt", "plan_id": p.id, "symbol": p.symbol, "entry_high": dollars(p.entry_high),
               "stop": dollars(p.stop), "entry_by": cal.et_iso(p.entry_by), "score": float(p.score)}
        if p.is_short:
            rec["position"] = "short"
            rec["borrow"] = borrow_words(p.borrow)
        self.journal(rec, now)

    def skip(self, p, why, now):
        self._st.skipped[p.id] = why
        self.journal({"type": "skip", "plan_id": p.id, "symbol": p.symbol, "why": why}, now)

    def retire(self, pid, why, now):
        p = self._st.positions.get(pid)
        if p is None:
            return
        c = ClosedHold(pid, p.plan.symbol, p.adopted, _day_of(now), why, p.invested, p.realized)
        c.entered = p.entered
        c.setup = p.plan.setup
        c.ai = p.plan.ai
        c.rating = p.plan.rating
        c.score = p.plan.score
        c.bought = p.bought
        c.is_short = p.is_short()
        c.borrow = p.plan.borrow
        c.risk = (p.invested - cdiv(p.invested, p.plan.entry_high) * p.plan.stop
                  if p.plan.stop > 0 and p.plan.entry_high > 0 else 0)
        if c.is_short:
            c.risk = -c.risk   # its stop is over the entry
        rec = {"type": "retire", "plan_id": pid, "symbol": c.symbol, "why": why, "invested": _money(c.invested),
               "realized": _money(c.realized)}
        if c.is_short:
            rec["position"] = "short"
            rec["borrow"] = borrow_words(c.borrow)
        self.journal(rec, now)
        self._st.closed.append(c)
        self.cancel_plan_orders(pid, why, now)   # a plan that is over leaves no order working
        del self._st.positions[pid]
        if len(self._st.closed) > 1000:
            del self._st.closed[:len(self._st.closed) - 1000]

    def set_stop(self, pid, stop, why, now):
        p = self._st.positions.get(pid)
        if p is None:
            return
        self.journal({"type": "stop_level", "plan_id": pid, "symbol": p.plan.symbol, "old": dollars(p.stop),
                      "new": dollars(stop), "why": why}, now)
        p.stop = stop

    @staticmethod
    def _cents(v):
        """A price of the AI's (whole cents), or None."""
        if not is_num(v) or isinstance(v, bool):
            return None
        d = float(v)
        if not math.isfinite(d) or d <= 0 or d > 1e6:
            return None
        out = (px(d) + 50) // 100 * 100
        return out if out > 0 else None

    def adjust(self, pid, want, now):
        """The hold AI's change of a held position (A463, plan_adjust; rules before 4): one entry of the decision's
        "adjust" list. Only the careful way: the stop up (and under the last price), a target down (or a first one),
        the max hold earlier. Each part stands alone; what is not taken is journaled with why."""
        p = self._st.positions.get(pid)
        if p is None or not isinstance(want, dict):
            return
        done, left = {}, []

        def given(k):
            return k in want and want[k] is not None
        if given("stop"):
            v = self._cents(want["stop"])
            last = self.mark_of(p.plan.symbol)
            if v is None:
                left.append("stop: not a price")
            elif v <= p.stop:
                left.append("stop: not above the current one (a stop is never widened)")
            elif last > 0 and v >= last:
                left.append("stop: not under the last price")
            else:
                done["stop"] = {"old": dollars(p.stop), "new": dollars(v)}
                p.stop = p.ai_stop = v
        if given("targets"):
            w = want["targets"]
            if not isinstance(w, list):
                left.append("targets: not a list of prices")
            else:
                first = not p.plan.targets
                add = []
                for i, x in enumerate(w):
                    name = "target %d" % (i + 1)
                    if x is None:
                        continue   # this one stays
                    t = self._cents(x)
                    if t is None:
                        left.append(name + ": not a price")
                    elif first:
                        add.append(t)
                    elif i >= len(p.plan.targets):
                        left.append(name + ": the plan has no such target")
                    elif "t%d" % (i + 1) in p.filled:
                        left.append(name + ": already sold")
                    elif t > p.plan.targets[i].price:
                        left.append(name + ": over the plan's")
                    elif t < p.plan.targets[i].price:
                        done[name] = {"old": dollars(p.plan.targets[i].price), "new": dollars(t)}
                        p.plan.targets[i].price = t
                add.sort()
                for i, t in enumerate(add):   # a plan without targets takes its first ones: equal parts
                    p.plan.targets.append(HoldTarget(t, 1.0 / float(len(add) - i)))
                    done["target %d" % (i + 1)] = {"old": None, "new": dollars(t)}
        if given("max_hold"):
            d = cal.parse_date(want["max_hold"]) if isinstance(want["max_hold"], str) else None
            if d is None:
                left.append("max_hold: not a day (YYYY-MM-DD)")
            else:
                t = cal.from_et(d, 960)
                if p.plan.max_hold > 0 and t >= p.plan.max_hold:
                    left.append("max_hold: not before the plan's")
                else:
                    done["max_hold"] = {"old": cal.et_iso(p.plan.max_hold) if p.plan.max_hold > 0 else None,
                                        "new": cal.et_iso(t)}
                    p.plan.max_hold = t
        rec = {"type": "adjust", "plan_id": pid, "symbol": p.plan.symbol, "changed": done, "not_taken": left}
        if given("reason") and isinstance(want["reason"], str):
            rec["reason"] = want["reason"]
        self.journal(rec, now)

    def change(self, pid, want, now):
        """The same entry since A468 (rules 4: the AI sets its own rules): any stop under the last price or "none",
        when it is checked ("stop_check"), the targets not sold yet replaced by its list ([] = none), any last day or
        "none". -> {"changed": {...}, "not_taken": [...]} (None: not there)."""
        p = self._st.positions.get(pid)
        if p is None or not isinstance(want, dict):
            return None
        done, left = {}, []

        def given(k):
            return k in want and want[k] is not None

        def none(k):
            return want.get(k) == "none"

        def shown(x):
            return dollars(x) if x > 0 else None
        if given("stop"):
            v = 0
            last = self.mark_of(p.plan.symbol)
            if not none("stop"):
                v = self._cents(want["stop"])
            if v is None:
                left.append('stop: not a price or "none"')
            elif v > 0 and last > 0 and (v <= last if p.is_short() else v >= last):
                left.append('stop: the stop of a short has to be over the last price ("exit" covers now)' if p.is_short()
                            else 'stop: a sell stop has to be under the last price ("exit" sells now)')
            else:
                done["stop"] = {"old": shown(p.stop), "new": shown(v)}
                p.stop = v
                p.ai_stop = v if v > 0 else NO_STOP
        if given("stop_check"):
            r = hold_stop_check(want["stop_check"])
            if not r:
                left.append('stop_check: not "every_bar" or "week_end"')
            elif r != p.plan.stop_rule:
                done["stop_check"] = want["stop_check"]
                p.plan.stop_rule = r
        if given("targets"):
            fresh = []
            ok = isinstance(want["targets"], list)
            if not ok:
                left.append("targets: not a list")
            else:
                for t in want["targets"]:
                    part = 0.0
                    if isinstance(t, dict):
                        tp = t.get("part")
                        part = (float(tp) if is_num(tp) and not isinstance(tp, bool) else -1.0) if tp is not None else 1.0
                    price = self._cents(t.get("price") if isinstance(t, dict) else t)
                    if price is None or not (0 <= part <= 1) or (isinstance(t, dict) and part == 0):
                        left.append("targets: " + dumps(t) + " is not a target; they stay as they were")
                        ok = False
                        break
                    fresh.append(HoldTarget(price, part))
            if ok:
                for i, x in enumerate(fresh):   # prices alone: equal parts
                    if x.part == 0:
                        x.part = 1.0 / float(len(fresh) - i)
                before = []
                tg = []   # a sold target keeps its place (its fill names it by number); 0: no target there
                nxt = 0
                for i, x in enumerate(p.plan.targets):
                    if "t%d" % (i + 1) in p.filled:
                        tg.append(x)
                        continue
                    if x.price > 0:
                        before.append(dollars(x.price))
                    if nxt < len(fresh):
                        tg.append(fresh[nxt])
                        nxt += 1
                    else:
                        tg.append(HoldTarget(0, 1.0))
                while nxt < len(fresh):
                    tg.append(fresh[nxt])
                    nxt += 1
                after = [{"price": dollars(x.price), "part": float(x.part)} for x in fresh]
                while tg and tg[-1].price <= 0:
                    tg.pop()
                p.plan.targets = tg
                done["targets"] = {"old": before, "new": after}
        if given("max_hold"):
            old = cal.et_iso(p.plan.max_hold) if 0 < p.plan.max_hold < hold_no_end() else None
            d = cal.parse_date(want["max_hold"]) if isinstance(want["max_hold"], str) else None
            if none("max_hold"):
                done["max_hold"] = {"old": old, "new": None}
                p.plan.max_hold = hold_no_end()
            elif d is None:
                left.append('max_hold: not a day (YYYY-MM-DD) or "none"')
            else:
                p.plan.max_hold = cal.from_et(d, 960)
                done["max_hold"] = {"old": old, "new": cal.et_iso(p.plan.max_hold)}
        rec = {"type": "adjust", "plan_id": pid, "symbol": p.plan.symbol, "changed": done, "not_taken": left}
        if given("reason") and isinstance(want["reason"], str):
            rec["reason"] = want["reason"]
        self.journal(rec, now)
        return {"changed": done, "not_taken": left}

    def set_exit(self, pid, why, now, at="the next open", limit=0):
        """at: when it sells ("the next open", or "now" for an exit sold inside the step). limit > 0: the owner's
        sale at a limit (A441), which gives way to a later exit."""
        p = self._st.positions.get(pid)
        if p is None or p.selling_at_market():
            return
        p.exiting = why
        p.exit_limit = limit
        rec = {"type": "exit", "plan_id": pid, "symbol": p.plan.symbol, "why": why, "shares": p.shares, "at": at}
        if limit > 0:
            rec["limit"] = dollars(limit)
        self.journal(rec, now)

    def apply_dividends(self, lst, day, now):
        """A439: paid on the ex date (the price falls by it that morning) to the shares bought before it; part of the
        position's result, and once per date. -> how many were paid."""
        paid = 0
        today = cal.iso(day)
        for d in lst:
            for k, p in self._st.positions.items():
                if p.plan.symbol != d.symbol or not dividend_due(p, d, today):
                    continue
                v = _llround(d.rate * PX_SCALE * float(p.shares))
                if p.is_short():
                    v = -v   # the borrower pays it
                p.dividends.append(d.ex_date)
                p.proceeds += v
                p.realized += v
                self._st.cash += v
                paid += 1
                self.journal({"type": "dividend", "plan_id": k, "symbol": d.symbol, "ex_date": d.ex_date,
                              "rate": float(d.rate), "shares": p.shares, "amount": _money(v),
                              "cash_after": _money(self._st.cash)}, now)
        return paid

    def set_fill_rules(self, r):
        """A435: from the step record, never kept in book.json."""
        self._fills = list(r)

    # ---- orders (today's DAY orders) ----
    # ---- stock splits (A433) ----
    def apply_splits(self, splits, day, now):
        """The morning step, once the DAY orders of an earlier day are cancelled and before the day's marks and
        orders: every split whose ex date is `day` or before it, on the positions (shares bought before the ex date,
        the plan's prices, the stop), the waiting tickets and the last mark. What the shares cost does not change; a
        part of a share is paid in cash at the new price. Each split is applied once. -> how many positions and
        tickets changed."""
        changed = 0
        today = cal.iso(day)
        st = self._st
        for s in splits:
            if not s.ok() or s.ex_date > today:
                continue
            mark = self.mark_of(s.symbol)   # the last close: of before the split when the ex date is after the last step
            old_mark = mark > 0 and st.last_open < s.ex_date
            if old_mark:
                mark = split_px(mark, s)
            any_ = False
            for k, p in st.positions.items():
                if p.plan.symbol != s.symbol:
                    continue
                plan = split_hold_plan(p.plan, s)
                if plan:
                    p.stop = split_px(p.stop, s)
                if plan and p.ai_stop > 0:
                    p.ai_stop = split_px(p.ai_stop, s)
                if plan and p.exit_limit > 0:
                    p.exit_limit = split_px(p.exit_limit, s)
                shares = p.shares > 0 and bool(p.entered) and p.entered < s.ex_date and s.ex_date not in p.splits
                if not plan and not shares:
                    continue
                any_ = True
                changed += 1
                rec = {"type": "split", "plan_id": k, "symbol": s.symbol, "ex_date": s.ex_date,
                       "new_rate": float(s.new_rate), "old_rate": float(s.old_rate), "stop": dollars(p.stop)}
                if shares:
                    had = p.shares
                    p.shares, frac = split_qty(had, s)
                    p.bought = max(split_qty(p.bought, s)[0], p.shares)
                    p.splits.append(s.ex_date)
                    if frac > 0:   # cash in place of the part of a share: a sale of that part at the new price
                        at = mark if mark > 0 else split_px(p.cost // had, s)
                        v = _llround(float(at) * frac)
                        removed = p.cost if p.shares == 0 else _llround(float(p.cost) * frac / (float(p.shares) + frac))
                        if p.is_short():
                            v = 2 * removed - v
                        p.cost -= removed
                        p.proceeds += v
                        p.realized += v - removed
                        st.cash += v
                        rec["cash_for_fraction"] = _money(v)
                        if p.shares == 0:
                            p.sold_by = "split"
                    rec["shares_before"] = had
                    rec["shares_after"] = p.shares
                self.journal(rec, now)
            for k, t in st.tickets.items():
                if split_hold_plan(t, s):
                    any_ = True
                    changed += 1
                    self.journal({"type": "split", "plan_id": k, "symbol": s.symbol, "ex_date": s.ex_date,
                                  "new_rate": float(s.new_rate), "old_rate": float(s.old_rate), "ticket": True,
                                  "shares_after": t.shares}, now)
            if any_ and old_mark:
                st.marks[s.symbol] = mark
        return changed

    def open_orders(self, symbol=""):
        return self._broker.open_orders(symbol)

    def working_buys(self):
        return sum(o.in_.limit * o.in_.qty for o in self._broker.open_orders() if _opens(o.in_.side))

    def buy(self, pid, leg, qty, limit, now, capped=True):
        """An entry (a short plan: a short sale) or add buy through hold_check; False (a journaled refusal) when
        refused."""
        p = self._st.positions.get(pid)
        if p is None or qty <= 0 or limit <= 0:
            return False
        why = "" if p.plan.manual else self._st.owner.holds(p.plan.symbol, now, False)   # A485
        if not why:
            why = hold_check(self._s, self._st, self.working_buys(), limit * qty, capped)
        if why:
            self.journal_once("refused|%s|%s" % (pid, leg),
                              {"type": "refused", "plan_id": pid, "symbol": p.plan.symbol, "leg": leg, "qty": qty,
                               "limit": dollars(limit), "why": why}, now)
            return False
        i = OrderIntent(symbol=p.plan.symbol, side=Side.Short if p.is_short() else Side.Buy, type=OrderType.Limit, qty=qty, limit=limit,
                        purpose=Purpose.Entry, tag=leg, risk_stop=p.stop)
        oid = self._broker.submit(i, now)
        self._order_plan[oid] = pid
        self.journal({"type": "order", "id": oid, "plan_id": pid, "symbol": i.symbol, "side": side_name(i.side), "kind": "LIMIT",
                      "qty": qty, "limit": dollars(limit), "leg": leg}, now)
        return True

    def sell(self, pid, leg, type_, qty, price, purpose, now):
        """Sells shares held (a short: buys them back)."""
        p = self._st.positions.get(pid)
        if p is None or qty <= 0:
            return False
        i = OrderIntent(symbol=p.plan.symbol, side=Side.Cover if p.is_short() else Side.Sell, type=type_, qty=qty, purpose=purpose, tag=leg)
        if type_ == OrderType.Limit:
            i.limit = price
        if type_ == OrderType.Stop:
            i.stop = price
        oid = self._broker.submit(i, now)
        self._order_plan[oid] = pid
        rec = {"type": "order", "id": oid, "plan_id": pid, "symbol": i.symbol, "side": side_name(i.side),
               "kind": order_type_name(type_), "qty": qty, "leg": leg}
        if type_ != OrderType.Market:
            rec["price"] = dollars(price)
        self.journal(rec, now)
        return True

    def cancel_all(self, now, why):
        n = sum(1 for o in self._broker.open_orders() if self._broker.cancel(o.id))
        if n:
            self.journal({"type": "cancel", "orders": n, "why": why}, now)
        self._broker = VirtualBroker()   # DAY orders: the next day starts with a fresh order list
        self._order_plan = {}
        self._st.said.clear()

    def sized(self, p, qty):
        """A485: the size of a new buy or short of this plan after the owner's size control (a manual ticket's own
        size stays)."""
        return qty if p.manual else self._st.owner.sized(p.symbol, qty)

    def _cancel_where(self, pid, why, now, buys_only):
        n = 0
        for o in self._broker.open_orders():
            if self._order_plan.get(o.id) == pid and (not buys_only or _opens(o.in_.side)) \
                    and self._broker.cancel(o.id):
                n += 1
        if n:
            self.journal({"type": "cancel", "plan_id": pid, "orders": n, "why": why}, now)

    def cancel_plan_orders(self, pid, why, now):
        """Every working order of one plan cancelled (journaled when there was one)."""
        self._cancel_where(pid, why, now, False)

    def working(self, pid, leg):
        """The plan's working order of a leg (None: none)."""
        for o in self._broker.open_orders():
            if self._order_plan.get(o.id) == pid and o.in_.tag == leg:
                return o
        return None

    def cancel_plan_targets(self, pid, why, now):
        """The plan's working target orders cancelled: they are placed again for the shares held now (A467)."""
        n = 0
        for o in self._broker.open_orders():
            if self._order_plan.get(o.id) == pid and o.in_.purpose == Purpose.Target and self._broker.cancel(o.id):
                n += 1
        if n:
            self.journal({"type": "cancel", "plan_id": pid, "orders": n, "why": why}, now)

    def cancel_plan_stop(self, pid, why, now):
        """The plan's working stop order cancelled (the AI took the stop away)."""
        o = self.working(pid, "sl")
        if o is not None and self._broker.cancel(o.id):
            self.journal({"type": "cancel", "plan_id": pid, "orders": 1, "why": why}, now)

    def cancel_plan_buys(self, pid, why, now):
        """The plan's working buy orders cancelled (journaled when there was one)."""
        self._cancel_where(pid, why, now, True)

    def replace_stop(self, pid, stop, from_, qty=0):
        """The plan's working stop order moved to `stop`, working from `from_` (nothing when it has none), for `qty`
        shares (0: those held)."""
        for o in self._broker.open_orders():
            if self._order_plan.get(o.id) != pid or o.in_.type != OrderType.Stop or _opens(o.in_.side):
                continue
            i = OrderIntent(**vars(o.in_))
            self._broker.cancel(o.id)
            del self._order_plan[o.id]
            p = self._st.positions.get(pid)
            i.qty = i.qty if p is None else max(p.shares, 1)
            if qty > 0:
                i.qty = qty
            i.stop = stop
            oid = self._broker.submit(i, from_)
            self._order_plan[oid] = pid
            self.journal({"type": "order", "id": oid, "plan_id": pid, "symbol": i.symbol, "side": side_name(i.side),
                          "kind": "STOP", "qty": i.qty, "price": dollars(stop), "leg": i.tag, "replaces": o.id}, from_)
            return

    def on_bar(self, symbol, bar):
        """The day's bar of a symbol: its orders filled, the fills applied (in fill order)."""
        out = []
        self._broker.set_fill_rules(self._fills)
        for f in self._broker.on_bar(symbol, bar):
            pid = self._order_plan.get(f.order_id)
            if pid is None:
                continue
            p = self._st.positions.get(pid)
            if p is None:
                continue
            now = f.t
            if _opens(f.side):   # bought, or sold short: the money is spent, or set aside
                v = f.price * f.qty
                p.shares += f.qty
                p.cost += v
                p.invested += v
                p.bought += f.qty
                self._st.cash -= v
                if not p.open:
                    p.open = True
                    p.entered = _day_of(f.t)
                p.filled.add(f.tag)
            else:
                # a stop or market sell sells every share held; a target at most what is left
                n = p.shares if f.purpose in (Purpose.Stop, Purpose.Exit) else min(f.qty, p.shares)
                if n <= 0:
                    self.journal({"type": "fill_void", "id": f.order_id, "plan_id": pid, "symbol": symbol,
                                  "leg": f.tag, "why": "no shares left (sold by an earlier order on this bar)"}, now)
                    continue
                removed = p.cost if n == p.shares else cdiv(p.cost * n, p.shares)
                v = 2 * removed - f.price * n if p.is_short() else f.price * n
                p.shares -= n
                p.cost -= removed
                p.proceeds += v
                p.realized += v - removed
                self._st.cash += v
                p.filled.add(f.tag)
                f.qty = n
                if p.shares == 0:
                    p.sold_by = f.tag
            self.journal({"type": "fill", "id": f.order_id, "plan_id": pid, "symbol": symbol,
                          "side": side_name(f.side), "qty": f.qty, "price": dollars(f.price), "leg": f.tag,
                          "shares_after": p.shares, "cash_after": _money(self._st.cash)}, now)
            out.append(HoldFill(pid, f))
        return out

    # ---- money ----
    def mark(self, symbol, close):
        self._st.marks[symbol] = close

    def mark_of(self, symbol):
        return self._st.marks.get(symbol, 0)

    def holdings_value(self):
        """Every share at its mark (at its cost when there is no mark yet)."""
        v = 0
        for p in self._st.positions.values():
            if p.shares <= 0:
                continue
            m = self.mark_of(p.plan.symbol)
            v += p.value_at(m) if m > 0 else p.cost
        return v

    def equity(self):
        return self._st.cash + self.holdings_value()

    def realized(self):
        return sum(c.realized for c in self._st.closed) + sum(p.realized for p in self._st.positions.values())

    def equity_json(self):
        open_ = sum(1 for p in self._st.positions.values() if p.shares > 0)
        waiting = len(self._st.positions) - open_
        cost = sum(p.cost for p in self._st.positions.values())
        return {"cash": _money(self._st.cash), "holdings_value": _money(self.holdings_value()),
                "equity": _money(self.equity()), "held_cost": _money(cost),
                "unrealized": _money(self.holdings_value() - cost), "realized": _money(self.realized()),
                "positions_open": open_, "positions_waiting": waiting, "closed": len(self._st.closed)}

    # ---- persistence ----
    def to_json(self):
        closed = []
        for c in self._st.closed:
            x = {"plan_id": c.plan_id, "symbol": c.symbol, "adopted": c.adopted, "closed": c.closed,
                 "reason": c.reason, "invested": c.invested, "realized": c.realized}
            if c.is_short:
                x["side"] = "short"
                x["borrow"] = c.borrow
            if c.ai:
                x["ai"] = {"entered": c.entered, "setup": c.setup, "risk": c.risk}
            if c.bought > 0 or c.rating:
                x["memory"] = {"entered": c.entered, "rating": c.rating, "score": float(c.score), "bought": c.bought,
                               "risk": c.risk}
            closed.append(x)
        orders = []
        for o in self._broker.open_orders():
            orders.append({"id": o.id, "plan_id": self._order_plan.get(o.id, ""), "symbol": o.in_.symbol,
                           "side": side_name(o.in_.side), "type": order_type_name(o.in_.type), "qty": o.in_.qty,
                           "limit": o.in_.limit, "stop": o.in_.stop, "purpose": purpose_name(o.in_.purpose),
                           "tag": o.in_.tag, "placed": o.placed})
            if self._broker.triggered(o.id):
                orders[-1]["triggered"] = True   # A488: a stop touched outside the session sells at the next bar
        st = self._st
        # money in the book is in 1/10000 dollar (integers, exact); "summary" is the same in dollars for people
        out = {"version": 1, "units": "1/10000 dollar", "steps": self._st.steps, "last_open": self._st.last_open,
                "last_close": self._st.last_close, "cash": self._st.cash, "settings": hold_settings_json(self._s),
                "positions": {k: hold_position_json(p) for k, p in self._st.positions.items()},
                "closed": closed, "skipped": dict(self._st.skipped), "marks": dict(self._st.marks),
                "orders": orders, "summary": self.equity_json(), "ai_day": self._st.ai_day,
                "ai_cost": float(self._st.ai_cost),
                "tickets": {k: hold_plan_json(t) for k, t in self._st.tickets.items()},
                "last_start": st.last_start, "last_bars": st.last_bars, "last_trade": st.last_trade,
                "fed": {k: [v[0], v[1]] for k, v in st.fed.items()}, "weekly_done": sorted(st.weekly_done),
                "said": sorted(st.said), "next_order": self._broker.next_id()}
        if not st.owner.none():
            out["owner"] = st.owner.to_json()
        return out

    def from_json(self, j):
        """(True, "") with the book replaced, or (False, why) and the book unchanged."""
        try:
            return self._from_json(j)
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
            return False, "not a hold book: " + str(e)

    def _from_json(self, j):
        def i_(v):
            if not is_num(v):
                raise TypeError("not a number")
            return int(v)

        def s_(v):
            if not isinstance(v, str):
                raise TypeError("not a string")
            return v

        def b_(v):
            if not isinstance(v, bool):
                raise TypeError("not a boolean")
            return v
        if not isinstance(j, dict) or not (is_int(j.get("version")) and j.get("version") == 1):
            return False, "not a version 1 hold book"
        s, errs = load_hold_settings(j["settings"])
        if s is None:
            return False, "settings: " + errs[0]
        st = HoldState()
        st.steps = i_(j["steps"])
        st.last_open = s_(j["last_open"])
        st.last_close = s_(j["last_close"])
        st.cash = i_(j["cash"])
        st.ai_day = s_(j["ai_day"]) if "ai_day" in j else ""
        st.ai_cost = float(j["ai_cost"]) if is_num(j.get("ai_cost")) else 0.0
        if "owner" in j:
            st.owner = OwnerControls.from_json(j["owner"])
        st.last_start = s_(j["last_start"]) if "last_start" in j else ""   # a book from before A467 has none of these
        st.last_bars = i_(j["last_bars"]) if "last_bars" in j else 0
        st.last_trade = i_(j["last_trade"]) if "last_trade" in j else 0
        if isinstance(j.get("fed"), dict):
            st.fed = {k: (i_(v[0]), i_(v[1])) for k, v in j["fed"].items()}
        st.weekly_done = {s_(x) for x in j.get("weekly_done", [])}
        st.said = {s_(x) for x in j.get("said", [])}
        for k, x in j["positions"].items():
            plan, w = parse_hold_plan(x["plan"])
            if plan is None:
                return False, "position %s: %s" % (k, w)
            st.positions[k] = HoldPosition(
                plan=plan, open=b_(x["open"]), shares=i_(x["shares"]), cost=i_(x["cost"]),
                invested=i_(x["invested"]), proceeds=i_(x["proceeds"]), realized=i_(x["realized"]),
                stop=i_(x["stop"]), adopted=s_(x["adopted"]), entered=s_(x["entered"]),
                filled={s_(l) for l in x["filled"]}, exiting=s_(x["exiting"]), sold_by=s_(x["sold_by"]),
                bought=i_(x["bought"]) if "bought" in x else 0,
                splits=[s_(d) for d in x["splits"]] if isinstance(x.get("splits"), list) else [],   # none before A433
                dividends=[s_(d) for d in x["dividends"]] if isinstance(x.get("dividends"), list) else [],
                exit_limit=i_(x["exit_limit"]) if "exit_limit" in x else 0,
                ai_stop=i_(x["ai_stop"]) if "ai_stop" in x else 0)
        for c in j["closed"]:
            b = ClosedHold(s_(c["plan_id"]), s_(c["symbol"]), s_(c["adopted"]), s_(c["closed"]), s_(c["reason"]),
                           i_(c["invested"]), i_(c["realized"]))
            b.is_short = c.get("side") == "short"
            b.borrow = c.get("borrow", "") if isinstance(c.get("borrow"), str) else ""
            if isinstance(c.get("ai"), dict):
                a = c["ai"]
                b.ai = True
                b.entered = s_(a.get("entered", ""))
                b.setup = s_(a.get("setup", ""))
                b.risk = i_(a.get("risk", 0))
            if isinstance(c.get("memory"), dict):
                m = c["memory"]
                b.entered = s_(m.get("entered", b.entered))
                b.rating = s_(m.get("rating", ""))
                b.score = float(m.get("score", 0.0))
                b.bought = i_(m.get("bought", 0))
                b.risk = i_(m.get("risk", b.risk))
            st.closed.append(b)
        st.skipped = {k: s_(v) for k, v in j["skipped"].items()}
        st.marks = {k: i_(v) for k, v in j["marks"].items()}
        if isinstance(j.get("tickets"), dict):   # a book written before manual buy tickets has none
            for k, x in j["tickets"].items():
                t, w = parse_hold_plan(x)
                if t is None:
                    return False, "ticket %s: %s" % (k, w)
                st.tickets[k] = t
        br = VirtualBroker()
        op = {}
        for o in j["orders"]:
            t = s_(o["type"])
            pu = s_(o["purpose"])
            i = OrderIntent(symbol=s_(o["symbol"]), side=side_of(s_(o["side"])),
                            type=OrderType.Market if t == "MARKET" else OrderType.Stop if t == "STOP" else OrderType.Limit,
                            qty=i_(o["qty"]), limit=i_(o["limit"]), stop=i_(o["stop"]),
                            purpose={"target": Purpose.Target, "stop": Purpose.Stop,
                                     "exit": Purpose.Exit}.get(pu, Purpose.Entry), tag=s_(o["tag"]))
            ord_ = Order(i_(o["id"]), i, i_(o["placed"]), True)
            br.restore(ord_)
            if o.get("triggered") is True:
                br.set_triggered(ord_.id)
            op[ord_.id] = s_(o["plan_id"])
        br.set_next_id(i_(j["next_order"]) if "next_order" in j else 1)   # a book from before A482 has none
        self._s = s
        self._st = st
        self._broker = br
        self._order_plan = op
        return True, ""

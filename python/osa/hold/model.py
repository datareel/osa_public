# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The hold models, the Strategy of a hold core. A model sees the book and the plan book and acts only through the
HoldBook (orders through its money gate, the position changes journaled). Once a trading day:
  on_open   the morning step: waiting plans past their buy-by are retired, new plans adopted, the day's DAY orders
            placed (exits at the market, entries, the average-down legs, the stop, the targets)
  on_fill   a fill of the day's bars (the evening step): TAM moves the stop to the cost after Sell 1
  on_close  the evening step after the fills and marks: sold-out positions retired, and the exits decided for the next
            open (the plan ended by the model, max hold, the time stop, FAM's weekly close under the stop)
HoldRules is the engine's hold trader on daily and 5-minute bars:
  tam_rules  the stop is a DAY sell stop (a low at or under it sells everything); break-even after Sell 1
  fam_rules  stop_rule "plan": checked on the week's last trading day, a close under it sells everything at the next
             open; the default "disaster": a DAY sell stop disaster_stop_pct % under the last average-down level
Both average down (hold.average_down): the entry for entry_weight of plan_dollars, then each average-down level for its
weight, never chased, until Sell 1 fills."""
import dataclasses
import math
from dataclasses import dataclass, field

from osa.broker.broker import OrderType, Purpose
from osa.calendar import market as cal
from osa.core.cnum import is_num, jvalue
from osa.core.json_io import dumps
from osa.core.types import PX_SCALE, Side, _llround, dollars, px
from osa.cores.manual_orders import PLAN_MAX_DOLLARS, PLAN_MAX_PRICE, PLAN_MAX_SHARES

from .plans import HoldPlan, HoldTarget, hold_no_end, hold_stop_check


@dataclass
class HoldStep:
    """What a step knows besides the book."""
    now: int = 0              # the step's time (the morning step: open_at; the evening step: close + close_delay_min)
    day: object = None
    enabled: bool = True      # False: no new plan and no buy; held shares keep their stops, targets and exits
    plans_ok: bool = True     # False: the plan book could not be read (nothing adopted, nothing ended by the book)
    # the evening step: the symbols whose FAM weekly-close check already ran on the day's 5-minute bars; the others
    # get the daily rule in on_close
    weekly_done: set = field(default_factory=set)
    capped: bool = True       # the money gate's caps (settings.hold_capped: False only for hold_ai in virtual)
    # the evening step: True while the fills come from a symbol's 5-minute bars (an entry filled there gets its
    # average-down legs from the next bar); False on a daily bar (the next morning)
    intraday: bool = False
    # the rules this step was made under (the step record's "rules", 1 when it names none), so a rebuild from
    # steps.jsonl gives an old day's own result: 2 = a plan found no free slot waits for one, and a plan the model
    # stopped on the plan's own stop does not sell a position on the wide stop (A434)
    # 3 = the day in steps (A467, manager.py): the held shares' orders work from the open, and on_open runs again in
    # every trading pass, on the orders that are working
    # 4 = the hold AI's own rules (A468): its prices, parts, stops, targets and days as it gives them
    rules: int = 4
    start: bool = False   # the start step (09:30): the held shares' stops, targets and exits only, no buy
    no_adds: set = field(default_factory=set)   # the morning step: positions whose plan the model closed (no adds)
    ai: object = None         # hold_ai, the morning step: the AI's recorded decision (hold_plan/1, checked) or None


def own_rules(step, p):
    """The plan is the AI's own and is traded on its own rules."""
    return p.ai and step.rules >= 4


def cents(p):
    """Whole cents (round half up) at $1 and over; under $1 the 1/10000 tick is kept (no price rule: a sub-dollar
    price must not round to 0)."""
    return ((p + 50) // 100) * 100 if p >= PX_SCALE else p


def cents_up(p):
    return ((p + 99) // 100) * 100 if p >= PX_SCALE else p


def _usd(p):
    return "%.2f" % dollars(p)


def _padded(p, pct):
    """p moved by pct percent (up for a positive pct), whole cents."""
    return cents(p + _llround(p * pct / 100.0))


def _shares_for(plan_dollars, weight, limit):
    """Shares a part of plan_dollars buys at limit (whole shares, rounded down)."""
    if limit <= 0:
        return 0
    return px(plan_dollars * weight) // limit


# The stop of a rules plan by the core's settings (hold_ai's and manual tickets: their own)
HOLD_RULES = 4   # kHoldRules: the rules a new step record is made under (A434 2, A467 3, A468 4)

STOP_PLAN, STOP_WIDER, STOP_DISASTER = "plan", "wider", "disaster"


def hold_stop_rule(s, weekly_book, p):
    if p.ai or p.manual:
        return STOP_PLAN
    if s.stop_rule in (STOP_PLAN, STOP_WIDER, STOP_DISASTER):
        return s.stop_rule
    return STOP_DISASTER if weekly_book else STOP_PLAN   # "": the book's own


def last_average_down_level(p):
    """The plan's last (lowest) average-down level; its entry_high when it has none."""
    l = p.entry_high
    for a in p.adds:
        if 0 < a.price < l:
            l = a.price
    return l


def hold_rule_stop(s, weekly_book, p):
    """The stop price the rule gives (whole cents): plan = the plan's; wider = L - stop_wider_mult x (L - the plan's
    stop); disaster = L x (1 - disaster_stop_pct / 100), L = last_average_down_level."""
    l = last_average_down_level(p)
    r = hold_stop_rule(s, weekly_book, p)
    if r == STOP_WIDER:
        if p.stop <= 0 or l <= p.stop:
            return p.stop
        return cents(l - _llround((l - p.stop) * s.stop_wider_mult))
    if r == STOP_DISASTER:
        return cents(_llround(l * (1.0 - s.disaster_stop_pct / 100.0)))
    return p.stop


def last_trading_day_of_week(d):
    """The day is its week's last trading day (the next trading day is in a later Monday-Sunday week)."""
    z = cal.days_from_civil(d)
    wd = cal.weekday(d)
    for n in range(z + 1, z + 15):
        x = cal.civil_from_days(n)
        if not cal.is_trading_day(x):
            continue
        return not (cal.weekday(x) > wd and n - z < 7)
    return True


class HoldModel:
    def name(self):
        raise NotImplementedError

    def on_start(self, book, step):
        """The start of the day (rules 3): the orders of the shares held, which work from the open on."""
        pass

    def on_open(self, book, step, plans):
        raise NotImplementedError

    def on_fill(self, book, step, f):
        pass

    def on_close(self, book, step, plans):
        raise NotImplementedError

    def weekly_check_at(self, day):
        """FAM's weekly close on 5-minute bars: the time of the check on `day` (0: none that day)."""
        return 0

    def weekly_check(self, book, step, symbol, last, t):
        pass


DAILY_LOW, WEEKLY_CLOSE = "daily_low", "weekly_close"


class HoldRules(HoldModel):
    def __init__(self, name, rule, breakeven):
        self._name = name
        self._rule = rule
        self._breakeven = breakeven

    def name(self):
        return self._name

    def _weekly_book(self):
        return self._rule == WEEKLY_CLOSE

    def _weekly(self):
        """A stop may be one that is checked at the week's end."""
        return self._rule == WEEKLY_CLOSE

    # ---- the steps ----
    def on_open(self, book, step, plans):
        if step.rules >= 3:
            return self._pass(book, step, plans)
        plan = {p.id: p for p in plans}
        st = book.state()
        retire = []   # waiting plans that can no longer be entered
        for pid in sorted(st.positions):
            p = st.positions[pid]
            if p.open:
                continue
            it = plan.get(pid)
            if step.plans_ok and it is None:
                if not p.plan.ai and not p.plan.manual:
                    retire.append((pid, "the plan is gone from the model book"))
                elif step.now > p.plan.entry_by:
                    retire.append((pid, "buy-by passed"))
            elif step.plans_ok and it.closed_at(step.now):
                retire.append((pid, "the model closed the plan before the entry: " + it.close_reason))
            elif step.now > p.plan.entry_by:
                retire.append((pid, "buy-by passed"))
        for pid, why in retire:
            book.retire(pid, why, step.now)
        if step.enabled:
            self._adopt(book, step, plans)   # an unreadable plan book: the manual tickets only
        ids = sorted(st.positions)
        # A434: a plan the model ended since the last step (the night's plan run) buys no more, and what it held is
        # sold today, not a day later
        today = dataclasses.replace(step, no_adds=set(step.no_adds))
        if step.rules >= 2 and step.plans_ok:
            for pid in ids:
                p = st.positions[pid]
                it = plan.get(pid)
                if not p.open or p.plan.ai or p.plan.manual or it is None or not it.closed_at(step.now):
                    continue
                today.no_adds.add(pid)
                if p.shares > 0 and not p.selling_at_market() and self._sells_on_end(book.settings(), step, p, it):
                    book.set_exit(pid, "the model ended the plan: " + it.close_reason, step.now, "now")
        self._apply_stop_rule(book, step, ids)
        for pid in ids:
            self._orders(book, today, pid)

    def _apply_stop_rule(self, book, step, ids):
        """The stop rule of the core's settings (read at this step): a waiting plan and a held one take it, until
        TAM's break-even move after Sell 1 owns the stop."""
        st = book.state()
        for pid in ids:
            p = st.positions[pid]
            if self._breakeven and p.target_sold():
                continue
            rule = hold_rule_stop(book.settings(), self._weekly_book(), p.plan)
            want = max(p.ai_stop, 0) if step.rules >= 4 and p.ai_stop != 0 else max(rule, p.ai_stop)
            if want > 0 and want != p.stop:
                book.set_stop(pid, want, "stop_rule " + hold_stop_rule(book.settings(), self._weekly_book(), p.plan),
                              step.now)

    def on_start(self, book, step):
        ids = [k for k in sorted(book.state().positions) if book.state().positions[k].shares > 0]
        self._apply_stop_rule(book, step, ids)
        for pid in ids:
            self._orders(book, step, pid)

    def _pass(self, book, step, plans):
        """A trading pass (rules 3): what ended or ran out of time is sold at once, new plans are adopted, and each
        order that is missing is placed (those working stay as they are)."""
        plan = {p.id: p for p in plans}
        st = book.state()
        retire, exits = [], []
        today = dataclasses.replace(step, no_adds=set(step.no_adds))
        for pid in sorted(st.positions):
            p = st.positions[pid]
            bp = plan.get(pid)
            if p.open and p.shares == 0:
                retire.append((pid, _sold_reason(p)))
            elif not p.open:
                if step.now > p.plan.entry_by:
                    retire.append((pid, "buy-by passed"))
                elif step.plans_ok and not p.plan.ai and not p.plan.manual and (bp is None or bp.closed_at(step.now)):
                    retire.append((pid, "the model closed the plan before the entry: " + bp.close_reason if bp is not None
                                   else "the plan is gone from the model book"))
            else:
                if step.plans_ok and bp is not None and not p.plan.ai and not p.plan.manual and bp.closed_at(step.now):
                    today.no_adds.add(pid)
                if p.selling_at_market():
                    continue
                why = self._exit_reason(book, step, p, bp)
                if why:
                    exits.append((pid, why))
        for pid, why in retire:
            book.retire(pid, why, step.now)
        for pid, why in exits:
            book.set_exit(pid, why, step.now, "now")
        for pid in sorted(today.no_adds):
            book.cancel_plan_buys(pid, "the model ended the plan: no more averaging down", step.now)
        if step.enabled:
            self._adopt(book, step, plans)
        ids = sorted(st.positions)
        if not step.enabled:
            for pid in ids:
                book.cancel_plan_buys(pid, "the core is off or halted: no entry or average-down buy", step.now)
        self._apply_stop_rule(book, step, ids)
        for pid in ids:
            self._orders(book, today, pid)

    def _adopt(self, book, step, plans):
        s = book.settings()
        start = cal.parse_date(s.start_day) if s.start_day else None
        # A434: a plan that found every slot taken waits for one until its own buy-by time, also one an earlier
        # version skipped for good
        end = " plans open already"

        def slot_skip(pid):
            w = book.state().skipped.get(pid)
            return step.rules >= 2 and w is not None and len(w) > len(end) and w.endswith(end)

        fresh = [p for p in plans if not book.mine(p.id) or (not p.ai and slot_skip(p.id))]
        # oldest issue first, the higher score first on the same issue time
        fresh.sort(key=lambda p: (p.issued, -p.score))
        for p in fresh:
            if not step.plans_ok and not p.manual:
                continue
            if p.issued > step.now or p.closed_at(step.now) or step.now > p.entry_by:
                continue   # not (yet / any more) a plan to adopt
            if start is not None and not p.manual and cal.days_from_civil(cal.to_et(p.issued).date) < \
                    cal.days_from_civil(start):
                continue   # before the core's start
            # a manual ticket is never held back by the plan count
            if step.capped and not p.manual and book.open_count() >= s.max_open_plans:
                why = "%d plans open already" % s.max_open_plans
                if step.rules >= 2 and not p.ai:
                    book.journal_once("wait|" + p.id, {"type": "wait", "plan_id": p.id, "symbol": p.symbol,
                                                       "why": why, "until": cal.et_iso(p.entry_by)}, step.now)
                else:
                    book.skip(p, why, step.now)   # an AI plan is for its day only
                continue
            if step.rules >= 2 and _stop_passed(p, book.mark_of(p.symbol)):   # broken: no slot for it
                if own_rules(step, p):
                    book.journal_once("under|" + p.id, {
                        "type": "ai_not_taken", "plan_id": p.id, "symbol": p.symbol,
                        "why": "the last price " + _usd(book.mark_of(p.symbol))
                        + (" is not under the plan's stop " if p.is_short else " is not over the plan's stop ")
                        + _usd(p.stop)
                        + (": a short would be covered at once" if p.is_short else ": a buy would be sold at once")},
                        step.now)
                continue
            held = any(x.plan.symbol == p.symbol for x in book.state().positions.values())
            if held and step.capped:   # one plan per ticker; hold_ai in virtual makes its own calls
                book.skip(p, "the ticker is held by another plan", step.now)
                continue
            book.state().skipped.pop(p.id, None)
            book.adopt(p, step.now)

    def _sells_on_end(self, s, step, pos, book_plan):
        """The model ended a held position's plan: does the position sell? A434 (H6): not when the plan was stopped on
        its own, tighter stop while the position works on the wider or disaster stop the core's settings chose: it
        keeps that stop, its targets and its time limits."""
        if not book_plan.ended_at(step.now):
            return False
        if step.rules < 2 or book_plan.status != "STOPPED" or pos.plan.ai or pos.plan.manual:
            return True
        return hold_stop_rule(s, self._weekly_book(), pos.plan) == STOP_PLAN

    def _resting_stop(self, s, p):
        """The stop is a resting stop order (TAM, or any book on the wider / disaster rule), not FAM's weekly close.
        An AI plan: its own choice (A468)."""
        if p.ai:
            return p.stop_rule != "weekly_close"
        return self._rule == DAILY_LOW or hold_stop_rule(s, self._weekly_book(), p) != STOP_PLAN

    def _orders(self, book, step, pid):
        p = book.state().positions[pid]
        s = book.settings()
        mark = book.mark_of(p.plan.symbol)
        # (rules 3: the day's orders are working already; only what is missing or changed is placed)
        if p.exiting:
            x = book.working(pid, "x")
            if x is not None and x.in_.type == (OrderType.Limit if p.exit_limit > 0 else OrderType.Market) \
                    and x.in_.limit == p.exit_limit:
                return
            if step.rules >= 3:
                book.cancel_plan_orders(pid, "it sells: " + p.exiting, step.now)
            if p.shares > 0 and p.exit_limit > 0:   # the owner's limit sale: the stop protects the shares until it fills
                if self._resting_stop(s, p.plan) and p.stop > 0:
                    book.sell(pid, "sl", OrderType.Stop, p.shares, p.stop, Purpose.Stop, step.now)
                book.sell(pid, "x", OrderType.Limit, p.shares, p.exit_limit, Purpose.Exit, step.now)
            elif p.shares > 0:
                book.sell(pid, "x", OrderType.Market, p.shares, 0, Purpose.Exit, step.now)
            return
        if not p.open:
            # under the plan's own stop the plan is broken: no entry
            if step.start or book.working(pid, "e") is not None:
                return
            own = own_rules(step, p.plan)
            if not step.enabled or (mark <= 0 and not own) or (step.capped and s.min_price > 0 and mark < px(s.min_price)) \
                    or _stop_passed(p.plan, mark):
                return
            # the AI's own limit as it gave it, also for a stock with no price here yet: it fills on its own bars
            limit = cents(p.plan.entry_high) if own else min(cents(p.plan.entry_high), _padded(mark, s.buy_pad_pct))
            # the size: the AI plan's own (shares, else dollars); a rules plan averaging down: entry_weight of
            # plan_dollars (the adds buy the rest); one entry only: the full plan_dollars
            w = p.plan.entry_weight if s.average_down and not p.plan.ai and not p.plan.manual else 1.0
            if p.plan.shares > 0:
                q = p.plan.shares
            elif p.plan.dollars_size > 0:
                q = _shares_for(p.plan.dollars_size, 1.0, limit)
            else:
                q = _shares_for(s.plan_dollars, w, limit)
            q = book.sized(p.plan, q)
            if q < 1:
                return
            if book.buy(pid, "e", q, limit, step.now, step.capped) and self._resting_stop(s, p.plan) and p.stop > 0:
                book.sell(pid, "sl", OrderType.Stop, q, p.stop, Purpose.Stop, step.now)
            return
        if p.shares <= 0:
            return
        # averaging down: each add leg not filled yet is a DAY limit buy at its price for its weight of plan_dollars,
        # until Sell 1 fills; a level already far over the last price is not chased
        pending = self._add_orders(book, step, pid, mark, step.now)
        if self._resting_stop(s, p.plan) and p.stop > 0:
            # a stop that moved watches the 5-minute bar still open too
            o = book.working(pid, "sl")
            if o is not None:
                if o.in_.stop != p.stop or o.in_.qty < p.shares + pending:
                    book.replace_stop(pid, p.stop, step.now // 300 * 300, p.shares + pending)
            else:
                book.sell(pid, "sl", OrderType.Stop, p.shares + pending, p.stop, Purpose.Stop, step.now)
        elif own_rules(step, p.plan):
            book.cancel_plan_stop(pid, "the AI has no resting stop on it", step.now)
        self._target_orders(book, step, pid, mark, step.now)

    def _target_orders(self, book, step, pid, mark, from_):
        """The target legs not sold and not working yet, for the shares held, from `from_` (mark: the last price)."""
        p = book.state().positions[pid]
        s = book.settings()
        left = p.shares
        tg = p.plan.targets
        own = own_rules(step, p.plan)   # the AI's parts and prices as it gave them: its last target need not sell all
        for i, t in enumerate(tg):
            leg = "t%d" % (i + 1)
            if leg in p.filled or t.price <= 0:
                continue
            o = book.working(pid, leg)
            if o is not None:
                left -= o.in_.qty
                continue
            last = all("t%d" % (j + 1) in p.filled or tg[j].price <= 0 for j in range(i + 1, len(tg)))
            if own and t.part < 1:
                last = False
            q = left if last else _llround(float(left) * t.part)
            if q < 1:
                continue
            limit = cents(t.price)
            if mark > 0 and not own:
                limit = max(limit, _padded(mark, -s.sell_pad_pct))   # already over it: sell near the last close
            if book.sell(pid, leg, OrderType.Limit, q, limit, Purpose.Target, from_):
                left -= q

    def _add_orders(self, book, step, pid, last, from_):
        """The plan's average-down legs not filled yet as DAY limit buys from `from_` (the no-chase check against
        `last`); the shares they ask for."""
        p = book.state().positions[pid]
        s = book.settings()
        if (not step.enabled or step.start or pid in step.no_adds or not s.average_down or p.target_sold()
                or p.plan.ai or p.plan.manual or p.exiting):
            return 0
        pending = 0
        for i, a in enumerate(p.plan.adds):
            leg = "a%d" % (i + 1)
            if leg in p.filled:
                continue
            if any(o.in_.side == Side.Buy and o.in_.tag == leg for o in book.open_orders(p.plan.symbol)):
                continue
            limit = cents(a.price)
            if last > 0 and limit > _padded(last, s.buy_pad_pct):
                continue   # already far under it: no chase
            q = book.sized(p.plan, _shares_for(s.plan_dollars, a.weight, limit))
            if q >= 1 and book.buy(pid, leg, q, limit, from_, step.capped):
                pending += q
        return pending

    def on_fill(self, book, step, f):
        x = f.fill
        bought = x.side in (Side.Buy, Side.Short)   # the entry, of a short its sale
        # Sell 1 filled: no more average-down buys
        if not bought and x.tag == "t1":
            book.cancel_plan_buys(f.plan_id, "Sell 1 filled: no more averaging down", x.t)
        if step.rules >= 3 and step.intraday:
            at = book.state().positions.get(f.plan_id)
            if at is None:
                return
            if at.shares <= 0:   # all of it is sold: nothing of the plan works on
                book.cancel_plan_orders(f.plan_id, "every share is sold", x.t)
                return
            # shares bought: the targets work from the next bar, the entry's own day too, for all the shares held
            if bought and not at.exiting:
                book.cancel_plan_targets(f.plan_id, "more shares are held: the targets are placed again", x.t)
                self._target_orders(book, step, f.plan_id, x.price, x.t + 300)
        # the entry filled on a 5-minute bar: its average-down legs work from the next bar (on a daily bar they wait
        # for the next morning). No chase: against the fill price.
        if x.side == Side.Buy and x.tag == "e" and step.intraday and f.plan_id in book.state().positions:
            self._add_orders(book, step, f.plan_id, x.price, x.t + 300)
        if not self._breakeven or x.side != Side.Sell or x.tag != "t1":
            return
        p = book.state().positions.get(f.plan_id)
        if p is None or p.shares <= 0 or not p.plan.breakeven_after:
            return
        # the stop a hair over the average cost (a 0.05 % fee), up to the next cent
        avg = p.avg()
        be = cents_up(avg + (avg * 5 + 9999) // 10000)
        if be > p.stop:
            book.set_stop(f.plan_id, be, "Sell 1 filled: the stop to the cost", step.now)
            # the working stop order follows from the next bar
            book.replace_stop(f.plan_id, be, x.t + 300)

    def weekly_check_at(self, day):
        """The FAM check runs at 15:50 (the cycle starts at :20 seconds); on an early close day 10 minutes before."""
        if not self._weekly() or not last_trading_day_of_week(day):
            return 0
        return cal.from_et(day, min(950, cal.close_minute(day) - 10), 20)

    def weekly_check(self, book, step, symbol, last, t):
        st = book.state()
        hit = []
        for pid in sorted(st.positions):
            p = st.positions[pid]
            if (p.plan.symbol == symbol and p.open and p.shares > 0 and not p.selling_at_market() and last > 0
                    and _past_stop(p, last) and not self._resting_stop(book.settings(), p.plan)):
                hit.append((pid, p.stop))
        for pid, stop in hit:
            n = st.positions[pid].shares
            book.cancel_plan_orders(pid, "weekly close under the stop", t)
            book.set_exit(pid, "weekly close %s%s%s (%s, 5-minute bars)" % (
                _usd(last), " over the stop " if st.positions[pid].is_short() else " under the stop ", _usd(stop),
                cal.hhmm(cal.to_et(t).minute)), t, "now")
            book.sell(pid, "x", OrderType.Market, n, 0, Purpose.Exit, t)

    def _exit_reason(self, book, step, p, bp):
        """Why a held position is sold by the plan book or the time ("" = kept); bp: its plan in the plan book."""
        # out of the model's book (its top 10): sold, or kept on its own levels
        gone = step.plans_ok and bp is None and not p.plan.ai and not p.plan.manual
        if gone and book.settings().sell_on_drop:
            return "the plan is gone from the model book"
        if not gone and step.plans_ok and bp is not None and self._sells_on_end(book.settings(), step, p, bp):
            return "the model ended the plan: " + bp.close_reason
        if step.now >= p.plan.max_hold:
            return "max hold %s reached" % cal.iso(cal.to_et(p.plan.max_hold).date)
        if p.plan.time_stop > 0 and step.now >= p.plan.time_stop and not p.target_sold():
            return "time stop %s: no target sold" % cal.iso(cal.to_et(p.plan.time_stop).date)
        return ""

    def on_close(self, book, step, plans):
        plan = {p.id: p for p in plans}
        st = book.state()
        retire, exits = [], []
        for pid in sorted(st.positions):
            p = st.positions[pid]
            it = plan.get(pid)
            if p.open and p.shares == 0:
                retire.append((pid, _sold_reason(p)))
                continue
            if not p.open:
                if step.now >= p.plan.entry_by:
                    retire.append((pid, "buy-by passed"))
                elif step.plans_ok and not p.plan.ai and not p.plan.manual and (it is None or it.closed_at(step.now)):
                    retire.append((pid, "the plan is gone from the model book" if it is None
                                   else "the model closed the plan before the entry: " + it.close_reason))
                continue
            if p.selling_at_market():
                continue
            why = self._exit_reason(book, step, p, it)
            mark = book.mark_of(p.plan.symbol)
            if (not why and self._weekly() and not self._resting_stop(book.settings(), p.plan)
                    and p.plan.symbol not in step.weekly_done and last_trading_day_of_week(step.day)
                    and mark > 0 and _past_stop(p, mark)):
                why = "weekly close %s%s%s" % (_usd(mark), " over the stop " if p.is_short() else " under the stop ",
                                               _usd(p.stop))
            if why:
                exits.append((pid, why))
        for pid, why in retire:
            book.retire(pid, why, step.now)
        for pid, why in exits:
            book.set_exit(pid, why, step.now)


def _stop_passed(p, price):
    """A price at or past the plan's stop: a new position would end at once."""
    return p.stop > 0 and price > 0 and (price >= p.stop if p.is_short else price <= p.stop)


def _past_stop(p, close):
    """A weekly close past the stop (at the stop is not past it)."""
    return p.stop > 0 and close > p.stop if p.is_short() else close < p.stop


def _sold_reason(p):
    """Why a position whose shares are all sold is over."""
    if p.sold_by and p.sold_by[0] == "p":
        return "the AI sold it in parts"
    if p.sold_by == "sl":
        return "stop %s hit" % _usd(p.stop)
    if p.sold_by == "x":
        return p.exiting
    if p.sold_by == "split":
        return "a reverse split left no whole share: paid in cash"
    return "every target sold"


class HoldAi(HoldRules):
    """hold_ai (CHANGELOG A32): the AI's own plans (made from its hold_plan/1 decision by the hold core, recorded in
    the step as its plans) on the same book. The AI makes its own rules (A468): its prices, sizes, stops, targets, parts
    and days are used as it gives them, changed either way or taken away; nothing is added by the core. Its "exit"
    sells at the next bar, its "cancel" drops a waiting plan; an AI plan is never "gone from the book". In virtual
    (hold_capped False) no max_exposure, max_open_plans, min_price or one-entry-per-position: only the cash (and the AI
    cost cap, in the hold core)."""

    def __init__(self, rule):
        super().__init__("hold_ai", rule, False)

    def _weekly(self):
        return True   # on either book, for a plan that asks for it

    def _adjust(self, book, step):
        """A463: the decision's "adjust" list on the positions held. A bad entry is written down and the rest of the
        decision stands: it never costs the day's plans."""
        if step.ai.get("adjust") is None:
            return

        def refuse(e, why):
            book.journal({"type": "adjust", "entry": e, "changed": {}, "not_taken": [why]}, step.now)
        if not isinstance(step.ai["adjust"], list):
            return refuse(step.ai["adjust"], "adjust is not a list")
        st = book.state()
        for e in step.ai["adjust"]:
            if not isinstance(e, dict) or not _ticker_ok(e.get("ticker")):
                refuse(e, "no valid ticker")
                continue
            ids = [k for k in sorted(st.positions)
                   if st.positions[k].plan.symbol == e["ticker"] and st.positions[k].shares > 0
                   and not st.positions[k].plan.manual and not st.positions[k].selling_at_market()]
            if not ids:
                refuse(e, "no position of the core's own to change")   # never the owner's manual ticket
            for pid in ids:
                if step.rules >= 4:
                    book.change(pid, e, step.now)
                else:
                    book.adjust(pid, e, step.now)
                # its targets are working since the open: placed again at the prices they have now (the stop: orders)
                if step.rules >= 3:
                    book.cancel_plan_targets(pid, "the AI changed the position", step.now)

    def _sell_part(self, book, step, t):
        """An "exit" entry that names shares or a part: that many are sold at the market, the position stays."""
        def num(k):
            v = t.get(k) if isinstance(t, dict) else None
            return float(v) if is_num(v) and math.isfinite(v) else 0.0

        def refuse(why):
            book.journal({"type": "ai_not_taken", "entry": t, "why": why}, step.now)
        if not isinstance(t, dict) or not _ticker_ok(t.get("ticker")):
            return refuse("exit: no valid ticker")
        shares, part = num("shares") > 0, num("part") > 0
        if not shares and not part and (_given(t, "shares") or _given(t, "part")):
            return refuse("exit: shares or part is not a number over 0")
        want = min(num("shares"), 1e9)
        st = book.state()
        sell = []
        for k in sorted(st.positions):
            p = st.positions[k]
            if p.plan.symbol != t["ticker"] or p.shares <= 0 or p.selling_at_market():
                continue
            n = p.shares
            if shares:
                n = min(p.shares, int(want))
            elif part:
                n = min(p.shares, _llround(min(num("part"), 1.0) * float(p.shares)))
            if n < 1:
                continue
            want -= float(n)
            sell.append((k, n))
        if not sell:
            return refuse("exit: nothing of it is held to sell")
        for k, n in sell:
            if n >= st.positions[k].shares:
                book.set_exit(k, "the AI exited it", step.now, "now")
            else:
                book.sell(k, "p%d" % step.now, OrderType.Market, n, 0, Purpose.Target, step.now)

    def on_open(self, book, step, plans):
        if isinstance(step.ai, dict):
            ex, cancel, sales = set(), set(), []
            if isinstance(step.ai.get("exit"), list):
                for t in step.ai["exit"]:
                    if isinstance(t, str):
                        ex.add(t)
                    elif step.rules >= 4:
                        sales.append(t)
            if isinstance(step.ai.get("cancel"), list):
                cancel = {t for t in step.ai["cancel"] if isinstance(t, str)}
            st = book.state()
            sell, drop = [], []
            for pid in sorted(st.positions):
                p = st.positions[pid]
                if p.shares > 0 and p.plan.symbol in ex:
                    sell.append(pid)
                elif not p.open and (p.plan.symbol in ex or p.plan.symbol in cancel):
                    drop.append(pid)
            for pid in sell:
                book.set_exit(pid, "the AI exited it", step.now, "now")
            for pid in drop:
                book.retire(pid, "the AI cancelled it", step.now)
            self._adjust(book, step)
            for t in sales:
                self._sell_part(book, step, t)
        super().on_open(book, step, plans)


def make_hold_model(name, book=""):
    """A model by its name: tam_rules | fam_rules | hold_ai (book "tam" | "fam": hold_ai's stop rule); None
    otherwise."""
    if name == "tam_rules":
        return HoldRules("tam_rules", DAILY_LOW, True)
    if name == "fam_rules":
        return HoldRules("fam_rules", WEEKLY_CLOSE, False)
    if name == "hold_ai":
        return HoldAi(WEEKLY_CLOSE if book == "fam" else DAILY_LOW)
    return None


def _ticker_ok(t):
    if not isinstance(t, str) or not t or len(t) > 10:
        return False
    return all("A" <= c <= "Z" or "0" <= c <= "9" or c in ".-" for c in t)


def _given(j, k):
    return isinstance(j, dict) and k in j and j[k] is not None


def _num(v):
    return is_num(v) and not isinstance(v, bool)


def validate_hold_plan(d):
    """hold_plan/1 (the hold AI's decision): "" when well formed, else the first reason. Required: an object with
    "schema": "hold_plan/1". Optional (null = left out): "plans" (objects: "ticker" 1-10 capital letters, digits, . or
    -; "buy" > 0; "good_until" a day from today on; "stop" under the buy; "stop_check" every_bar | week_end; "targets"
    [{"price", "part" over 0 to 1}] or "target"; "shares", "dollars" >= 0; "max_hold_days"; "setup", "reason" text),
    "exit" (tickers, or {"ticker", "shares" | "part"}), "cancel" (tickers), "adjust" (HoldBook.change). Other keys are
    allowed and ignored. This checks the frame only: an entry that cannot be an order is left out alone and written
    down (hold_plan_error)."""
    if not isinstance(d, dict):
        return "not a JSON object"
    if d.get("schema") != "hold_plan/1":
        return "schema is not hold_plan/1"
    for k in ("exit", "cancel"):
        if _given(d, k) and not isinstance(d[k], list):
            return k + " is not a list"
    if not _given(d, "plans"):
        return ""
    if not isinstance(d["plans"], list):
        return "plans is not a list"
    return ""


def hold_plan_error(e, day):
    """Why one entry of "plans" cannot be an order ("" = it can)."""
    if not isinstance(e, dict):
        return "not an object"
    if not _ticker_ok(e.get("ticker")):
        return "no valid ticker"
    for k in ("buy", "sell", "stop", "target", "shares", "dollars", "max_hold_days"):
        if not _given(e, k):
            continue
        v = e[k]
        if not _num(v) or not math.isfinite(v) or v < 0:
            return k + " is not a number >= 0"
        # sane maxima (A141): a huge number would overflow the price / share conversions
        cap = (PLAN_MAX_SHARES if k == "shares" else PLAN_MAX_DOLLARS if k == "dollars"
               else 36500 if k == "max_hold_days" else PLAN_MAX_PRICE)
        if v > cap:
            return k + " is over " + dumps(float(cap))
    if _given(e, "side") and e["side"] not in ("long", "short"):
        return 'side is not "long" or "short"'
    is_short = _given(e, "side") and e["side"] == "short"
    entry = "sell" if is_short and _given(e, "sell") else "buy"
    if not _given(e, entry) or px(float(e[entry])) <= 0:
        return "a short has no sell price" if is_short else "no buy price"
    if not is_short and _given(e, "stop") and e["stop"] >= e["buy"]:
        return "the stop is not under the buy: it would sell at once"
    if is_short and _given(e, "stop") and e["stop"] > 0 and px(float(e["stop"])) <= px(float(e[entry])):
        return "the stop of a short is not over its sell price: it would cover at once"
    if _given(e, "stop_check") and not hold_stop_check(e["stop_check"]):
        return 'stop_check is not "every_bar" or "week_end"'
    if _given(e, "good_until"):
        x = cal.parse_date(e["good_until"]) if isinstance(e["good_until"], str) else None
        if x is None or cal.iso(x) < cal.iso(day):
            return "good_until is not a day from today on (YYYY-MM-DD)"
    if _given(e, "targets"):
        if not isinstance(e["targets"], list):
            return "targets is not a list"
        for t in e["targets"]:
            if not isinstance(t, dict) or not _num(t.get("price")) or px(float(t["price"])) <= 0:
                return "a target has no price"
            if t["price"] > PLAN_MAX_PRICE:
                return "a target price is over " + dumps(float(PLAN_MAX_PRICE))
            if _given(t, "part") and (not _num(t["part"]) or not 0 < t["part"] <= 1):
                return "a target part is not over 0 and at most 1"
    for k in ("setup", "reason"):
        if _given(e, k) and not isinstance(e[k], str):
            return k + " is not text"
    return ""


def hold_ai_plans(d, day, now, book, left_out=None, extended=False):
    """The decision's plans as hold plans issued at `now` (buy-by: the close of good_until, else of today; no
    max_hold_days: no last day; the stop at every bar unless it asks for the week's end). Ids
    "ai-<day>-<ticker>[-n]". left_out: a list that gets [{"plan", "why"}]. extended: "today" lasts to the end of the
    late session (A488)."""
    out = []
    if not isinstance(d.get("plans"), list):
        return out
    seen = {}
    for e in d["plans"]:
        bad = hold_plan_error(e, day)
        if bad:   # this plan only: the others stand
            if left_out is not None:
                left_out.append({"plan": e, "why": bad})
            continue

        def num(k):
            v = e.get(k)
            return float(v) if _num(v) else 0.0
        p = HoldPlan(ai=True)
        p.symbol = e["ticker"]
        seen[p.symbol] = seen.get(p.symbol, 0) + 1
        n = seen[p.symbol]
        p.id = "ai-%s-%s%s" % (cal.iso(day), p.symbol, "-%d" % n if n > 1 else "")
        p.model = "hold_ai"
        p.issued = now
        p.is_short = _given(e, "side") and e["side"] == "short"
        p.entry_high = px(num("sell") if p.is_short and num("sell") > 0 else num("buy"))
        p.stop = px(num("stop"))
        p.entry_weight = 1.0
        until = day
        if _given(e, "good_until"):
            until = cal.parse_date(e["good_until"]) or day
        p.entry_by = cal.from_et(until, cal.session_end_minute(until, cal.Session.Post) if extended
                                 else cal.close_minute(until))
        if num("max_hold_days") >= 1:   # none given: no last day
            p.max_hold = min(hold_no_end(), cal.from_et(cal.civil_from_days(
                cal.days_from_civil(day) + int(num("max_hold_days"))), 960))
        else:
            p.max_hold = hold_no_end()
        if isinstance(e.get("targets"), list):
            for t in e["targets"]:
                pr = t.get("price")
                pa = t.get("part")
                p.targets.append(HoldTarget(px(float(pr) if _num(pr) and math.isfinite(pr) else 0.0),
                                            float(pa) if _num(pa) and math.isfinite(pa) else 1.0))   # null part: 1.0
        elif num("target") > 0:
            p.targets = [HoldTarget(px(num("target")), 1.0)]
        p.stop_rule = hold_stop_check(e["stop_check"]) if _given(e, "stop_check") else "low"
        p.shares = int(min(num("shares"), 1e9)) if num("shares") > 0 else 0
        p.dollars_size = num("dollars")
        p.setup = e["setup"] if isinstance(e.get("setup"), str) else ""
        p.reason = e["reason"] if isinstance(e.get("reason"), str) else ""
        p.status = "OPEN"
        out.append(p)
    return out

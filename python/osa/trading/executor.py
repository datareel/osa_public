# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The position manager every stock model shares. A model hands it an EntryPlan (buy, stop, targets); the executor
applies the core's entry and exit rules (TradeSettings) and works the orders through the StrategyContext: the entry,
then a protective stop and the target sell(s), the entry time limit, the break-even move, the exit trail (trailing
stop and N finished 5 minute closes under the EMA9). One entry per symbol per day.
A short plan (side Short) is worked mirrored: a short sale limit at `buy`, a cover stop over it at `stop`, cover
limits under it at t1 / t2.
"""
import enum
import json
from dataclasses import dataclass, field, replace

from osa.broker import OrderIntent, OrderType, Purpose
from osa.calendar import market as cal
from osa.core.cnum import cdiv, is_int
from osa.core.types import Dir, Side, _llround, dollars, px, side_name, tick_round

from . import audit_hooks as audit
from osa.settings.settings import et_stamp, is_ai_model
from .session import GateMode, gate_mode, post_entry_end_minute, regular_entry_end_minute, short_reserve


@dataclass
class EntryPlan:
    symbol: str = ""
    side: Dir = Dir.Long
    buy: int = 0
    add: int = 0
    stop: int = 0
    t1: int = 0
    t2: int = 0
    size: float = 1.0      # a fraction of the full size (missed entry: 0.5)
    shares: int = 0        # > 0: at most this many shares (an AI plan's own size)
    ttl_min: int = -1      # >= 0: this entry's own time limit (else entry_ttl_min)
    source: str = ""
    own_risk: bool = False  # an AI plan: with an AiVirtualFree gate the plan sets its own risk
    gap_risk: int = 0       # A493 (ext_gap_risk_pct): added to the risk a share when the size is set
    max_adv_qty: int = 0    # max_order_pct_adv: > 0: an entry sized over this many shares is refused (adv_cap says why)
    adv_cap: str = ""       # "1% of the average daily volume 123456 shares (adv20_src feed)"


class Offer(enum.Enum):
    Placed = "placed"
    Retry = "retry"
    Refused = "refused"


@dataclass
class OfferResult:
    status: Offer = Offer.Refused
    reason: str = ""


@dataclass
class ManualResult:
    status: str = "refused"   # placed | done | refused
    reason: str = ""


def price_qty_cap(s, buy):
    """price_qty_tiers: the most shares one entry may take at this buy price (-1: no tier applies)."""
    avg = dollars(buy)
    best_p, best_q = -1.0, -1
    for p, q in s.price_qty_tiers:
        if avg >= p and p > best_p:
            best_p, best_q = p, int(q)
    return best_q


_RETRYABLE = ("outside the entry window", "max_open_positions", "over max_total_exposure", "not enough cash",
              "short_max_positions", "the last price is at or over the stop", "the short sale limit is more than",
              "the last price is at or under the stop", "the last bar's low is at or under the stop")


def under_stop_bar(ctx, symbol, stop):
    """A189: the symbol's last bar traded at or under a long entry's stop."""
    b = ctx.market().bars(symbol)
    return stop > 0 and bool(b) and b[-1].l > 0 and b[-1].l <= stop


def retryable(why):
    return why.startswith(_RETRYABLE)


class Ema5:
    """The EMA9 of finished 5 minute closes (US Eastern 5 minute buckets of 1 minute bars)."""

    def __init__(self):
        self._bucket = -1
        self._cur = 0.0
        self.ema = 0.0
        self.last_close = 0.0
        self.closes = 0

    def add(self, b):
        """True when this bar finished a 5 minute bucket."""
        e = cal.to_et(b.t)
        bucket = cal.days_from_civil(e.date) * 288 + e.minute // 5
        finished = False
        if self._bucket >= 0 and bucket != self._bucket:
            self._finish(self._cur)
            finished = True
        self._bucket = bucket
        self._cur = dollars(b.c)
        if e.minute % 5 == 4:
            self._finish(self._cur)
            self._bucket = -1
            finished = True
        return finished

    def _finish(self, close):
        self.last_close = close
        self.ema = close if self.closes == 0 else self.ema + (close - self.ema) * (2.0 / 10.0)
        self.closes += 1


class State(enum.Enum):
    Working = "working"
    Holding = "holding"
    Done = "done"


@dataclass
class Track:
    st: State = State.Working
    plan: EntryPlan = field(default_factory=EntryPlan)
    risk: int = 0
    placed: int = 0
    entries: list = field(default_factory=list)
    targets: list = field(default_factory=list)
    stop_id: int = 0
    stop_px: int = 0
    high: int = 0
    low: int = 0
    trail: bool = False
    breakeven: bool = False
    under: int = 0
    entry_t: int = 0           # A266: the last entry fill's time (a bar that began at or before it gives its close)
    manual_exit: bool = False  # a manual sale is working (A261: a manual limit sale keeps the stop working)
    manual_id: int = 0         # A261: the working manual sale (0: none)
    parts: list = field(default_factory=list)     # A459: entries filled in part, the rest still working
    watched: list = field(default_factory=list)   # A460: [(price, qty)] targets the broker refused: sold on a bar
    stop_retry: bool = False
    had_bar: bool = False      # a bar of the symbol came while the entry worked (else its expiry says "no bars")
    expired: bool = False      # A285: the entry expired (its time limit) with nothing filled
    halted: bool = False       # A493: the entry was cancelled on a trading halt with nothing filled


def _num(v):
    return json.dumps(float(v))


def _closed_order(ctx, oid):
    o = ctx.order(oid)
    return o is None or not o.open


def _past_entry_cutoff(s, now):
    """The day's last entry time passed (cancel_entries_at_cutoff_since): true in the regular session from
    regular_entry_end_minute on, in the post-market from post_entry_end_minute on (an extended-hours core)."""
    if not s.cancel_entries_at_cutoff_since:
        return False
    since = et_stamp(s.cancel_entries_at_cutoff_since)
    if since <= 0 or now < since:
        return False
    et = cal.to_et(now)
    ses = cal.session_at(now)
    if ses == cal.Session.Regular:
        return et.minute >= regular_entry_end_minute(s, et.date)
    if ses == cal.Session.Post:
        end = post_entry_end_minute(s, et.date)
        return end >= 0 and et.minute >= end
    return False


def _spendable(ctx, s):
    """The cash left after the working entries (a working short holds its margin part)."""
    spendable = ctx.day().cash
    for w in ctx.open_orders():
        if w.in_.purpose != Purpose.Entry:
            continue
        if w.in_.side == Side.Buy:
            spendable -= w.in_.limit * w.in_.qty
        elif w.in_.side == Side.Short:
            spendable -= short_reserve(w.in_.limit * w.in_.qty, s.short_margin_pct)
    return spendable


def _manual_switches_apply(ctx, p):
    """The manual switches (docs/manual_switches.md: entry_types_off, max_target_r, max_loss_r) act on a rules core's
    own entries only: never on an AI core's (it makes its own rules, even when one is set), never on a manual order."""
    return not is_ai_model(ctx.config().model) and p.source != "manual"


def _entry_type_off(ctx, p):
    """entry_types_off: "" or why the entry is refused (its entry rule takes no new entries)."""
    off = ctx.settings().entry_types_off
    if not off or not _manual_switches_apply(ctx, p) or p.source not in off:
        return ""
    return "entry type " + p.source + " off (entry_types_off)"


def _cap_targets(ctx, p, is_short):
    """max_target_r: a target farther than max_target_r R from the entry (R: the stop distance as placed) is pulled
    in to that distance; "" or how one was."""
    n = ctx.settings().max_target_r
    if not n > 0 or not _manual_switches_apply(ctx, p):
        return ""
    risk = p.stop - p.buy if is_short else p.buy - p.stop
    if risk <= 0:
        return ""
    dist = _llround(n * float(risk))
    cap = tick_round(p.buy - dist if is_short else p.buy + dist)
    if cap <= 0:
        return ""
    was = p.t1
    moved = False
    if not is_short:
        if p.t1 > cap:
            p.t1, moved = cap, True
        if p.t2 > cap:
            p.t2, moved = cap, True
        if p.t2 < p.t1:
            p.t2 = p.t1
    else:
        if p.t1 < cap:
            p.t1, moved = cap, True
        if p.t2 > 0 and p.t2 < cap:
            p.t2, moved = cap, True
        if p.t2 > p.t1:
            p.t2 = p.t1
    if not moved:
        return ""
    return "max_target_r: target 1 %.4g -> %.4g (%g R)" % (dollars(was), dollars(p.t1), n)


def _loss_cap_hit(ctx, plan, risk, avg, close, is_short):
    """max_loss_r: "" or why a held position is closed: its open loss at the bar's close is max_loss_r times its
    planned risk or more (a stop gapped through, or not working outside the regular session)."""
    n = ctx.settings().max_loss_r
    if not n > 0 or risk <= 0 or avg <= 0 or close <= 0 or not _manual_switches_apply(ctx, plan):
        return ""
    loss = float(close - avg if is_short else avg - close)
    if loss + 1e-9 < n * float(risk):
        return ""
    return "max_loss_r: the open loss %.2f R at %.4g is %g R or more" % (loss / float(risk), dollars(close), n)


class Executor:
    def __init__(self):
        self.t = {}     # symbol -> Track
        self.ema = {}   # symbol -> Ema5
        self.clamp_noted = set()   # symbols whose levels_clamped decision is written

    def reset(self):
        """A187: forget every track (a restart pinned to the previous journal adopts the held positions again)."""
        self.t.clear()

    def restore_done(self, symbol, side, buy, stop, expired, halted):
        """A restart pinned to the journal (A187): a ticker whose entry ended unfilled before the restart (expired,
        cut off, broken, halted) keeps that end, so reenter_after_unfilled false still keeps it done for the day.
        Before, reset() forgot it and the list's next row placed the entry again."""
        if symbol in self.t:
            return   # an adopted position (or a track already known) stands
        t = Track(st=State.Done)
        t.plan.symbol, t.plan.side, t.plan.buy, t.plan.stop = symbol, side, buy, stop
        t.expired, t.halted = expired, halted
        self.t[symbol] = t

    def working(self, s):
        t = self.t.get(s)
        return t is not None and t.st == State.Working

    def holding(self, s):
        t = self.t.get(s)
        return t is not None and t.st == State.Holding

    def known(self, s):
        return s in self.t

    # --- carry (an AI core in virtual holds overnight) ---------------------------------------------------------------
    def carry_info(self, s):
        t = self.t.get(s)
        if t is None or t.st != State.Holding or t.plan.side != Dir.Long:
            return {}
        return {"buy": t.plan.buy, "stop": t.stop_px, "t1": t.plan.t1, "t2": t.plan.t2, "risk": t.risk, "high": t.high,
                "trail": t.trail, "breakeven": t.breakeven, "own_risk": t.plan.own_risk, "source": t.plan.source}

    def adopt(self, ctx, s, info):
        if ctx.held(s) <= 0:
            return
        obj = info if isinstance(info, dict) else None

        def num(k):
            return obj[k] if obj is not None and is_int(obj.get(k)) else 0

        def flag(k):
            return bool(obj.get(k, False)) if obj is not None else False
        t = Track(st=State.Holding)
        t.plan.symbol = s
        t.plan.buy, t.plan.stop, t.plan.t1, t.plan.t2 = num("buy"), num("stop"), num("t1"), num("t2")
        t.plan.own_risk = flag("own_risk")
        t.plan.source = obj.get("source", "carried") if obj is not None else "carried"
        t.stop_px = t.plan.stop
        t.risk = num("risk")
        t.high = num("high")
        t.trail = flag("trail")
        t.breakeven = flag("breakeven")
        t.entry_t = num("entry_t")
        t.placed = ctx.now()
        self.t[s] = t
        self._place_exits(ctx, t)

    def adopt_short(self, ctx, s, info):
        """A held short taken over (a restart pinned to the journal): its cover stop and targets placed again."""
        if ctx.held_short(s) <= 0:
            return
        obj = info if isinstance(info, dict) else None

        def num(k):
            return obj[k] if obj is not None and is_int(obj.get(k)) else 0

        def flag(k):
            return bool(obj.get(k, False)) if obj is not None else False
        t = Track(st=State.Holding)
        t.plan.symbol = s
        t.plan.side = Dir.Short
        t.plan.buy, t.plan.stop, t.plan.t1, t.plan.t2 = num("buy"), num("stop"), num("t1"), num("t2")
        t.plan.source = obj.get("source", "pinned") if obj is not None else "pinned"
        t.stop_px = t.plan.stop
        t.risk = num("risk")
        t.low = num("low")
        t.trail = flag("trail")
        t.breakeven = flag("breakeven")
        t.entry_t = num("entry_t")
        t.placed = ctx.now()
        if t.risk <= 0 and t.plan.stop > t.plan.buy:
            t.risk = t.plan.stop - t.plan.buy
        self.t[s] = t
        self._place_exits_short(ctx, t)

    @staticmethod
    def _opened_on_premarket_levels(t, now):
        """A working entry placed in the pre-market, offered new levels in the regular session."""
        return (t.placed > 0 and cal.session_at(t.placed) == cal.Session.Pre
                and cal.session_at(now) == cal.Session.Regular)

    def _clamp_levels(self, ctx, p, is_short):
        """A plan's stop or target 1 farther than max_level_distance_pct from its entry, clamped to it (journaled once
        a day per symbol and flagged); False: no sane level."""
        d = ctx.settings().max_level_distance_pct
        if d <= 0 or p.buy <= 0:
            return True
        dist = _llround(float(p.buy) * d / 100.0)
        was = replace(p)
        what = []
        far_t = p.buy - dist if is_short else p.buy + dist
        if not is_short:
            if p.buy - p.stop > dist:
                p.stop = tick_round(p.buy - dist)
                what.append("stop")
            if p.t1 - p.buy > dist:
                p.t1 = tick_round(far_t)
                what.append("target 1")
            if p.t2 - p.buy > dist:
                p.t2 = max(p.t1, tick_round(far_t))
        else:
            if p.stop - p.buy > dist:
                p.stop = tick_round(p.buy + dist)
                what.append("stop")
            if p.buy - p.t1 > dist:
                p.t1 = tick_round(far_t)
                what.append("target 1")
            if p.buy - p.t2 > dist:
                p.t2 = min(p.t1, tick_round(far_t))
        if not what:
            return True
        sane = p.stop > 0 and p.t1 > 0 and ((p.stop > p.buy and p.t1 < p.buy) if is_short
                                            else (p.stop < p.buy and p.t1 > p.buy))
        if p.symbol not in self.clamp_noted:
            self.clamp_noted.add(p.symbol)
            lst = " and ".join(what)
            ctx.decide({"symbol": p.symbol, "action": "levels_clamped" if sane else "levels_refused",
                        "side": "short" if is_short else "long", "limit_pct": d, "clamped": lst,
                        "old": {"buy": dollars(was.buy), "stop": dollars(was.stop), "t1": dollars(was.t1),
                                "t2": dollars(was.t2)},
                        "new": {"buy": dollars(p.buy), "stop": dollars(p.stop), "t1": dollars(p.t1),
                                "t2": dollars(p.t2)}})
            text = "%s %s: %s more than %.0f%% from the entry %.2f (stop %.2f, target 1 %.2f) %s (stop %.2f, target 1 %.2f)" % (
                p.symbol, "short" if is_short else "long", lst, d, dollars(was.buy), dollars(was.stop), dollars(was.t1),
                "clamped to" if sane else "refused, no sane level from", dollars(p.stop), dollars(p.t1))
            ctx.flag("levels_clamped:" + p.symbol, text[:299])
        return sane

    @staticmethod
    def _reenter_ok(ctx, t, symbol):
        """A285: an entry that expired with nothing filled does not end the ticker's day (reenter_after_unfilled)."""
        return (t.st == State.Done and (t.halted or (t.expired and ctx.settings().reenter_after_unfilled))
                and symbol not in ctx.day().entered and ctx.held(symbol) == 0 and ctx.held_short(symbol) == 0)

    # --- entries ---------------------------------------------------------------------------------------------------
    def offer(self, ctx, plan):
        # A485: held by the owner: before anything of a working entry is touched; it waits, so a resume lets it go
        why = ctx.owner().holds(plan.symbol, ctx.now())
        if why:
            return OfferResult(Offer.Retry, why)
        # entry_types_off (a manual switch): refused before anything is touched (a working entry keeps working)
        why = _entry_type_off(ctx, plan)
        if why:
            return OfferResult(Offer.Refused, why)
        if plan.side == Dir.Short:
            return self._offer_short(ctx, plan)
        s = ctx.settings()
        p = replace(plan)
        if p.own_risk and gate_mode(ctx.config()) == GateMode.AiVirtualFree:
            return self._offer_own(ctx, p)
        if ctx.held(p.symbol) > 0 or ctx.held_short(p.symbol) > 0:
            return OfferResult(Offer.Refused, "one entry per position: " + p.symbol
                               + " is already held (no add, no averaging down)")
        t = self.t.get(p.symbol)
        if t is not None and self._reenter_ok(ctx, t, p.symbol):
            del self.t[p.symbol]   # A285: the expired entry bought nothing: a new entry may be placed
            t = None
        if t is not None:
            if t.st != State.Working:
                return OfferResult(Offer.Refused, "already entered today")
            if t.plan.buy == p.buy and t.plan.stop == p.stop and t.plan.t1 == p.t1 and t.plan.t2 == p.t2:
                return OfferResult(Offer.Refused, "working")
            # A258 (H1): new levels for a working entry keep the working order, its levels and its placed time. One
            # exception: an entry placed in the pre-market is replaced once by the list's first regular-session levels
            if not self._opened_on_premarket_levels(t, ctx.now()):
                return OfferResult(Offer.Refused,
                                   "working (keeps its levels and placed time; the list's new levels are not chased)")
            self._cancel_ids(ctx, t.entries, "new levels at the open: the pre-market entry is cancelled for them")
            ctx.decide({"symbol": p.symbol, "action": "premarket_entry_replaced", "old_buy": t.plan.buy, "buy": p.buy})
            del self.t[p.symbol]
        if s.no_reentry_after_stop and p.symbol in ctx.day().lost:
            return OfferResult(Offer.Refused, "no_reentry_after_stop")
        if p.symbol in ctx.day().entered:
            return OfferResult(Offer.Refused, "already entered today")
        if p.buy <= 0 or p.stop <= 0:
            return OfferResult(Offer.Refused, "no buy or stop")
        if p.stop >= p.buy:
            return OfferResult(Offer.Refused, "the stop is not under the buy")
        if p.t1 <= p.buy:
            return OfferResult(Offer.Refused, "target 1 is not over the buy")
        if p.t2 < p.t1:
            p.t2 = p.t1
        if not self._clamp_levels(ctx, p, False):
            return OfferResult(Offer.Refused, "levels far from the entry and none can be derived")
        if s.min_stop_pct > 0:
            floor_dist = _llround(p.buy * s.min_stop_pct / 100.0)
            if p.buy - p.stop < floor_dist:
                p.stop = tick_round(p.buy - floor_dist)
        # a stop rounded to the tick may meet the buy: no trade with no risk (and no / 0)
        if p.stop >= p.buy or p.t1 <= p.buy:
            return OfferResult(Offer.Refused, "the stop or target 1 rounds onto the buy")
        # max_target_r (a manual switch): the targets pulled in before reward / risk is checked, so the check sees them
        capped = _cap_targets(ctx, p, False)
        if capped and p.t1 <= p.buy:
            return OfferResult(Offer.Refused, "target 1 rounds onto the buy (max_target_r)")
        stop_pct = 100.0 * (p.buy - p.stop) / float(p.buy)
        if s.max_stop_pct > 0 and stop_pct > s.max_stop_pct + 1e-9:
            return OfferResult(Offer.Refused, "the stop is farther than max_stop_pct")
        rr = float(p.t1 - p.buy) / float(p.buy - p.stop)
        if s.min_entry_reward_risk > 0 and rr + 1e-9 < s.min_entry_reward_risk:
            return OfferResult(Offer.Refused, "reward/risk under min_entry_reward_risk")
        last = ctx.last(p.symbol)
        if s.max_limit_drift_pct > 0 and last > 0 and float(p.buy) > float(last) * (1 + s.max_limit_drift_pct / 100.0):
            return OfferResult(Offer.Retry, "the buy limit is more than max_limit_drift_pct over the last price")
        # A163: no long entry while the last price is at or under its stop (it waits, as the short side does)
        if last > 0 and last <= p.stop:
            return OfferResult(Offer.Retry, "the last price is at or under the stop")
        # A189: nor while the last bar's low is at or under it
        if under_stop_bar(ctx, p.symbol, p.stop):
            return OfferResult(Offer.Retry, "the last bar's low is at or under the stop")
        if last > 0 and last >= p.t1:
            if s.missed_entry == "refuse":
                return OfferResult(Offer.Refused, "missed: the price is at target 1")
            if s.missed_entry == "half":
                p.size *= 0.5
        risk = p.buy - p.stop
        by_risk = int(float(px(s.max_risk_per_trade)) * p.size / (risk + p.gap_risk))
        by_cost = int(float(px(s.max_position_dollars)) * p.size / p.buy)
        spendable = _spendable(ctx, s)
        by_cash = cdiv(spendable, p.buy) if spendable > 0 else 0
        qty = min(by_risk, by_cost, by_cash, int(s.max_shares))
        tier = price_qty_cap(s, p.buy)
        if tier >= 0:
            qty = min(qty, tier)
        if p.shares > 0:
            qty = min(qty, p.shares)
        if qty <= 0 and by_cash <= 0:
            return OfferResult(Offer.Retry, "not enough cash")
        if qty <= 0:
            return OfferResult(Offer.Refused, "sized to 0 shares")
        qty = ctx.owner().sized(p.symbol, qty)   # A485
        # max_order_pct_adv (the old OSA's liquidity_reason): refused, as the old OSA did, not cut to the limit
        if p.max_adv_qty > 0 and qty > p.max_adv_qty:
            return OfferResult(Offer.Refused, "liquidity: %d shares over %s" % (qty, p.adv_cap))
        return self._place_entry(ctx, p, risk, Side.Buy, "b", qty, capped)

    def _place_entry(self, ctx, p, risk, side, tag, qty, capped=""):
        """One entry per position: one leg (the plan's add price is not used)."""
        t = Track(plan=p, risk=risk, placed=ctx.now())
        r = ctx.submit(OrderIntent(symbol=p.symbol, side=side, type=OrderType.Limit, limit=p.buy, qty=qty,
                                   purpose=Purpose.Entry, tag=tag + "1", risk_stop=p.stop))
        if not r.ok:
            return OfferResult(Offer.Retry if retryable(r.reason) else Offer.Refused, r.reason)
        t.entries.append(r.id)
        self.t[p.symbol] = t
        return OfferResult(Offer.Placed, "placed; " + capped if capped else "placed")

    def _offer_own(self, ctx, p):
        """An AI plan in virtual: the levels must make sense as a long (either may be left out); the size is the
        plan's own (refused when the cash cannot pay it) or the core's default size capped by the cash."""
        s = ctx.settings()
        p.ttl_min = 0   # no entry time limit in virtual
        t = self.t.get(p.symbol)
        if t is not None:
            if t.st == State.Holding or ctx.held(p.symbol) > 0:
                return OfferResult(Offer.Refused, "held: one position per ticker (exit it first)")
            if t.st == State.Working:
                if (t.plan.buy == p.buy and t.plan.stop == p.stop and t.plan.t1 == p.t1 and t.plan.t2 == p.t2
                        and t.plan.shares == p.shares):
                    return OfferResult(Offer.Refused, "working")
                self._cancel_ids(ctx, t.entries, "new levels")
            del self.t[p.symbol]
        if ctx.held(p.symbol) > 0:
            return OfferResult(Offer.Refused, "held: one position per ticker (exit it first)")
        if p.buy <= 0:
            return OfferResult(Offer.Refused, "no buy price")
        if p.stop > 0 and p.stop >= p.buy:
            return OfferResult(Offer.Refused, "the stop is not under the buy")
        if p.t1 > 0 and p.t1 <= p.buy:
            return OfferResult(Offer.Refused, "the target is not over the buy")
        if p.t1 <= 0:
            p.t2 = 0
        elif p.t2 < p.t1:
            p.t2 = p.t1
        # A163: as offer(): not while the last price is at or under the plan's stop
        last = ctx.last(p.symbol)
        if p.stop > 0 and last > 0 and last <= p.stop:
            return OfferResult(Offer.Retry, "the last price is at or under the stop")
        spendable = _spendable(ctx, s)
        by_cash = cdiv(spendable, p.buy) if spendable > 0 else 0
        if p.shares > 0:
            if p.shares > by_cash:
                return OfferResult(Offer.Refused, "not enough cash: %d shares need %s, the cash left is %s" % (
                    p.shares, json.dumps(dollars(p.buy * p.shares)), json.dumps(dollars(max(spendable, 0)))))
            qty = p.shares
        else:
            by_cost = int(float(px(s.max_position_dollars)) / p.buy)
            qty = min(by_cost, by_cash)
            if p.stop > 0:
                qty = min(qty, int(float(px(s.max_risk_per_trade)) / (p.buy - p.stop)))
            if qty <= 0 and by_cash <= 0:
                return OfferResult(Offer.Refused, "not enough cash")
            if qty <= 0:
                return OfferResult(Offer.Refused, "sized to 0 shares")
        qty = ctx.owner().sized(p.symbol, qty)   # A485
        t = Track(plan=p, risk=p.buy - p.stop if p.stop > 0 else 0, placed=ctx.now())
        r = ctx.submit(OrderIntent(symbol=p.symbol, side=Side.Buy, type=OrderType.Limit, limit=p.buy, qty=qty,
                                   purpose=Purpose.Entry, tag="b1", risk_stop=p.stop))
        if not r.ok:
            return OfferResult(Offer.Refused, r.reason)
        t.entries.append(r.id)
        self.t[p.symbol] = t
        return OfferResult(Offer.Placed, "placed")

    def exit_position(self, ctx, symbol, why):
        """Sell a held long (or cover a held short) at the market now; False when nothing is held."""
        t = self.t.get(symbol)
        if ctx.held(symbol) <= 0 and ctx.held_short(symbol) > 0:
            if t is not None:
                self._exit_all_short(ctx, symbol, t, why)
                t.st = State.Done
                return True
            ctx.submit(OrderIntent(symbol=symbol, side=Side.Cover, type=OrderType.Market, qty=ctx.held_short(symbol),
                                   purpose=Purpose.Exit, tag="x"))
            ctx.decide({"symbol": symbol, "action": "exit", "why": why})
            return True
        if ctx.held(symbol) <= 0:
            return False
        if t is not None:
            self._exit_all(ctx, symbol, t, why)
            t.st = State.Done
            return True
        ctx.submit(OrderIntent(symbol=symbol, side=Side.Sell, type=OrderType.Market, qty=ctx.held(symbol),
                               purpose=Purpose.Exit, tag="x"))
        ctx.decide({"symbol": symbol, "action": "exit", "why": why})
        return True

    def _cancel_ids(self, ctx, ids, why):
        for i in list(ids):
            ctx.cancel(i, why)
        ids.clear()

    def cancel_entry(self, ctx, symbol, why):
        t = self.t.get(symbol)
        if t is None or t.st != State.Working:
            return
        self._cancel_ids(ctx, t.entries, why)
        t.st = State.Done

    def cancel_halted(self, ctx, symbol, why):
        """A493: a halted stock's working buy is cancelled; it may be offered again (nothing was bought)."""
        t = self.t.get(symbol)
        if t is None or t.plan.side == Dir.Short:
            return
        if t.st == State.Working:
            self.cancel_entry(ctx, symbol, why)
            t.halted = True
        else:   # bought in part: the rest is taken back, the shares keep their exits
            rest = list(t.parts)
            if not rest:
                return
            for i in rest:
                ctx.cancel(i, why)
                o = ctx.order(i)
                if o is None or not o.open:
                    self._entry_filled(ctx, t, i)
        ctx.decide({"symbol": symbol, "action": "entry_halted", "why": why})

    def cancel_all_entries(self, ctx, why):
        for sym in sorted(self.t):
            t = self.t[sym]
            if t.st == State.Working:
                self._cancel_ids(ctx, t.entries, why)
                t.st = State.Done
            elif t.st == State.Holding:
                self._cancel_ids(ctx, t.entries, why)

    # --- exits (long) ----------------------------------------------------------------------------------------------
    def _targets(self, s, t, held, rr, split_ok):
        if split_ok and rr + 1e-9 >= s.split_min_reward_risk and held >= 2:
            return [(t.plan.t1, held // 2), (t.plan.t2, held - held // 2)]
        return [(t.plan.t1, held)]

    def _submit_targets(self, ctx, t, side, tg):
        for i, (price, q) in enumerate(tg):
            r = ctx.submit(OrderIntent(symbol=t.plan.symbol, side=side, type=OrderType.Limit, limit=price, qty=q,
                                       purpose=Purpose.Target, tag="t%d" % (i + 1)))
            if r.ok:
                t.targets.append(r.id)
            else:   # A460: a broker may hold the shares for the stop and refuse a second order: watched here
                t.watched.append((price, q))
                ctx.decide({"symbol": t.plan.symbol, "action": "target_watched", "target": price, "qty": q,
                            "reason": r.reason})

    def _stop_intent(self, sym, side, stop, qty):
        return OrderIntent(symbol=sym, side=side, type=OrderType.Stop, stop=stop, qty=qty, purpose=Purpose.Stop,
                           tag="sl")

    def _place_exits(self, ctx, t):
        s = ctx.settings()
        sym = t.plan.symbol
        for i in t.targets:
            ctx.cancel(i, "resize")
        t.targets.clear()
        t.watched.clear()
        if t.stop_id:
            ctx.cancel(t.stop_id, "resize")
        t.stop_id = 0
        held = ctx.held(sym)
        if held <= 0:
            return
        if t.stop_px == 0:
            t.stop_px = t.plan.stop
        if t.stop_px > 0:   # an AI plan in virtual may have no stop: none is placed
            if not self._place_stop(ctx, t, self._stop_intent(sym, Side.Sell, t.stop_px, held), False,
                                    "protective stop") and t.st == State.Done:
                return
        if t.trail or t.plan.t1 <= 0:
            return
        rr = float(t.plan.t1 - t.plan.buy) / float(t.risk) if t.risk > 0 else 0.0
        tg = self._targets(s, t, held, rr, t.risk > 0 and t.plan.t2 > t.plan.t1)
        self._submit_targets(ctx, t, Side.Sell, tg)

    def _place_stop(self, ctx, t, st, moved, why):
        """The protective stop sent: never a position left without one. Refused while another stop of the position
        still works (its cancel pending): placed again on the next bar. Refused with none working: the position is
        closed at the market (an audit event)."""
        ai = ctx.config().model == "ai_trader"
        r = ctx.submit(st)
        if r.ok:
            t.stop_id = r.id
            t.stop_retry = False
            audit.stop(ctx.config().name, ai, moved, r.id, st.symbol, side_name(st.side), st.stop, st.qty, why, ctx.now())
            return True
        working = sum(w.in_.qty for w in ctx.open_orders(st.symbol)
                      if w.in_.side == st.side and w.in_.type == OrderType.Stop)
        if working > 0:
            if not t.stop_retry:
                ctx.decide({"symbol": st.symbol, "action": "stop_retry", "reason": r.reason, "working": working,
                            "held": st.qty})
            t.stop_retry = True
            return False
        t.stop_retry = False
        ext = cal.session_at(ctx.now()) != cal.Session.Regular
        how = "closed with the extended-hours exit limit (re-priced on its ladder)" if ext else "closed at the market"
        audit.stop_failed(ctx.config().name, ai, st.symbol, side_name(st.side), st.stop, st.qty, r.reason, ctx.now(), how)
        ctx.decide({"symbol": st.symbol, "action": "stop_failed", "reason": r.reason, "stop": st.stop, "qty": st.qty,
                    "close": "ext_limit" if ext else "market"})
        w = "no protective stop could be placed (" + r.reason + "): " + how
        if st.side == Side.Cover:
            self._exit_all_short(ctx, st.symbol, t, w)
        else:
            self._exit_all(ctx, st.symbol, t, w)
        t.st = State.Done
        return False

    def _retry_stop(self, ctx, t):
        is_short = t.plan.side == Dir.Short
        held = ctx.held_short(t.plan.symbol) if is_short else ctx.held(t.plan.symbol)
        if held <= 0:
            return
        st = self._stop_intent(t.plan.symbol, Side.Cover if is_short else Side.Sell, t.stop_px, held)
        self._place_stop(ctx, t, st, True, "protective stop placed again (the old one's cancel was pending)")

    def _move_stop(self, ctx, t, to, why):
        if to <= t.stop_px:
            return   # a stop is never lowered
        t.stop_px = to
        if t.stop_id:
            ctx.cancel(t.stop_id, why)
        t.stop_id = 0
        held = ctx.held(t.plan.symbol)
        if held <= 0:
            return
        self._place_stop(ctx, t, self._stop_intent(t.plan.symbol, Side.Sell, to, held), True, why)
        ctx.decide({"symbol": t.plan.symbol, "action": "stop_moved", "to": to, "why": why})

    def _exit_all(self, ctx, symbol, t, why):
        self._cancel_ids(ctx, t.entries, why)
        self._cancel_ids(ctx, t.targets, why)
        if t.stop_id:
            ctx.cancel(t.stop_id, why)
        t.stop_id = 0
        held = ctx.held(symbol)
        if held > 0:
            ctx.submit(OrderIntent(symbol=symbol, side=Side.Sell, type=OrderType.Market, qty=held,
                                   purpose=Purpose.Exit, tag="x"))
        ctx.decide({"symbol": symbol, "action": "exit", "why": why})

    def _close_track(self, ctx, t, cover=False):
        self._cancel_ids(ctx, t.entries, "position closed")
        self._cancel_ids(ctx, t.targets, "position closed")
        if t.stop_id:
            ctx.cancel(t.stop_id, "position closed")
        t.stop_id = 0
        if t.manual_id:
            ctx.cancel(t.manual_id, "position closed (the stop filled before the manual %s, A261)"
                       % ("cover" if cover else "sale"))
        t.manual_id = 0
        t.manual_exit = False
        t.st = State.Done

    @staticmethod
    def _entry_filled(ctx, t, oid):
        """A fill of an entry: the order stays tracked until it is closed (A459)."""
        t.parts[:] = [i for i in t.parts if i != oid]
        if _closed_order(ctx, oid):
            t.entries[:] = [i for i in t.entries if i != oid]
        else:
            t.parts.append(oid)

    def _watched_targets(self, ctx, t, bar):
        """A460 (both sides): True when a watched target was reached and its shares are being closed."""
        is_short = t.plan.side == Dir.Short
        for i in range(len(t.watched)):
            at, wq = t.watched[i]
            if (bar.l > at) if is_short else (bar.h < at):
                continue
            sym = t.plan.symbol
            held = ctx.held_short(sym) if is_short else ctx.held(sym)
            qty = min(wq, held)
            del t.watched[i]
            if qty <= 0:
                return False
            why = "target reached (watched here: the broker took no target order)"
            if qty == held:
                if is_short:
                    self._exit_all_short(ctx, sym, t, why)
                else:
                    self._exit_all(ctx, sym, t, why)
                t.st = State.Done
                return True
            # a part: the stop makes room for the sale; its fill puts a stop on the shares left (on_fill)
            if t.stop_id:
                ctx.cancel(t.stop_id, why)
            t.stop_id = 0
            ctx.submit(OrderIntent(symbol=sym, side=Side.Cover if is_short else Side.Sell, type=OrderType.Market,
                                   qty=qty, purpose=Purpose.Exit, tag="tw"))
            ctx.decide({"symbol": sym, "action": "target_sale", "qty": qty, "target": at})
            return True
        return False

    def on_fill(self, ctx, f):
        t = self.t.get(f.symbol)
        if t is None:
            return
        if t.plan.side == Dir.Short:
            self._on_fill_short(ctx, t, f)
            return
        if f.side == Side.Buy:
            self._entry_filled(ctx, t, f.order_id)
            t.st = State.Holding
            t.high = max(t.high, f.price)
            t.entry_t = max(t.entry_t, f.t)
            self._place_exits(ctx, t)
            return
        if _closed_order(ctx, f.order_id):   # A459: filled in part: the rest still works and stays tracked
            t.targets[:] = [i for i in t.targets if i != f.order_id]
            if f.order_id == t.stop_id:
                t.stop_id = 0
            if f.order_id == t.manual_id:
                t.manual_id = 0
        if ctx.held(f.symbol) <= 0:
            self._close_track(ctx, t)
            return
        if t.manual_exit and not t.manual_id:   # a manual partial sale filled: the exits come back
            t.manual_exit = False
            self._place_exits(ctx, t)
            return
        if t.st == State.Done or (t.manual_exit and not t.stop_id):
            return   # the closing sale filled in part: its rest works on
        keep = t.stop_px   # part sold (target 1): the stop covers what is left
        t.stop_px = 0
        if t.stop_id:
            ctx.cancel(t.stop_id, "resize")
        t.stop_id = 0
        self._move_stop(ctx, t, keep, "resize after a partial sale")

    @staticmethod
    def _ttl_due(s, t, now, close):
        """The entry time limit (entry_ttl_min with entry_ttl_away_pct, entry_ttl_hard_min; a plan's own ttl_min >= 0
        replaces both, 0 = none). close: the last price (0: no price known, so the away test cannot keep it working;
        with a hard limit it then waits for that, else it expires at entry_ttl_min). Returns (due, age_min)."""
        age = int(cdiv(now - t.placed, 60))
        ttl = t.plan.ttl_min if t.plan.ttl_min >= 0 else s.entry_ttl_min
        hard = t.plan.ttl_min < 0 and s.entry_ttl_hard_min > 0
        if hard and age >= s.entry_ttl_hard_min:
            return True, age
        if ttl <= 0 or age < ttl:
            return False, age
        if s.entry_ttl_away_pct <= 0 or t.plan.ttl_min >= 0:
            return True, age
        if close <= 0:
            return (not hard), age
        band, buy, c = s.entry_ttl_away_pct / 100.0, float(t.plan.buy), float(close)
        return (c < buy * (1.0 - band) if t.plan.side == Dir.Short else c > buy * (1.0 + band)), age

    def _expire(self, ctx, symbol, t, age):
        bars = t.had_bar
        is_short = t.plan.side == Dir.Short
        self.cancel_entry(ctx, symbol, "entry expired" if bars else "entry expired (no bars)")
        t.expired = t.st == State.Done
        d = {"symbol": symbol, "action": "entry_expired"}
        if is_short:
            d["side"] = "short"
        d["age_min"] = age
        if not bars:
            d["no_bars"] = True
        ctx.decide(d)

    def on_clock(self, ctx):
        """Once a minute, whether or not a bar came (the runner calls it after the minute's bars): the entry time limit
        for every working entry, so an entry whose ticker gets no bars still expires (CHANGELOG A97). A working entry
        order no track knows of (orphaned) is cancelled once older than entry_ttl_hard_min (else entry_ttl_min). An AI
        core in virtual keeps no entry time limit (C8): nothing is cancelled for it here. From
        cancel_entries_at_cutoff_since a rules core's working entries (and the rest of a part fill) are cancelled at
        the day's last entry time; AI cores, manual orders and a live core (unless cancel_entries_at_cutoff_live) are
        left alone."""
        if gate_mode(ctx.config()) == GateMode.AiVirtualFree:
            return
        s = ctx.settings()
        now = ctx.now()
        # AI cores make their own rules; a live core only with cancel_entries_at_cutoff_live (the owner's call)
        live_ok = ctx.config().run_mode != "live" or s.cancel_entries_at_cutoff_live
        if not is_ai_model(ctx.config().model) and live_ok and _past_entry_cutoff(s, now):
            self._entry_cutoff(ctx, now)
        known_ids = set()
        for sym in sorted(self.t):
            t = self.t[sym]
            known_ids.update(t.entries)
            if t.parts and s.entry_ttl_min > 0 and now - t.placed >= s.entry_ttl_min * 60:
                # A459: the rest of an entry filled in part has the same time limit
                for i in list(t.parts):
                    ctx.cancel(i, "entry expired: the rest of a part fill")
                    if _closed_order(ctx, i):
                        self._entry_filled(ctx, t, i)
            if t.st != State.Working or t.manual_exit:
                continue
            due, age = self._ttl_due(s, t, now, ctx.last(sym))
            if due:
                self._expire(ctx, sym, t, age)
        # working entry orders no track knows of (the track lost): nobody else ages them
        limit = s.entry_ttl_hard_min if s.entry_ttl_hard_min > 0 else s.entry_ttl_min
        if limit <= 0:
            return
        orphans = []
        for o in ctx.open_orders():
            if o.in_.purpose != Purpose.Entry or o.in_.tag == "manual" or o.id in known_ids:
                continue
            if int(cdiv(now - o.placed, 60)) >= limit:
                orphans.append((o.id, o.in_.symbol))
        for oid, sym in orphans:
            w = ctx.order(oid)
            age = int(cdiv(now - w.placed, 60)) if w is not None else 0
            ctx.cancel(oid, "entry expired (no track)")
            ctx.decide({"symbol": sym, "action": "entry_expired", "no_track": True, "order_id": oid, "age_min": age})

    def _entry_cutoff(self, ctx, now):
        for sym in sorted(self.t):
            t = self.t[sym]
            if t.manual_exit:
                continue
            if t.parts:   # the rest of an entry filled in part
                for i in list(t.parts):
                    ctx.cancel(i, "the last entry time passed: the rest of a part fill")
                    if _closed_order(ctx, i):
                        self._entry_filled(ctx, t, i)
            if t.st != State.Working:
                continue
            is_short = t.plan.side == Dir.Short
            self.cancel_entry(ctx, sym, "the last entry time passed")
            t.expired = t.st == State.Done
            d = {"symbol": sym, "action": "entry_cutoff", "age_min": int(cdiv(now - t.placed, 60))}
            if is_short:
                d["side"] = "short"
            ctx.decide(d)
        tracked = set()   # working entry orders no track knows of (not manual): cancelled too
        for t in self.t.values():
            tracked.update(t.entries)
        loose = [(o.id, o.in_.symbol) for o in ctx.open_orders()
                 if o.in_.purpose == Purpose.Entry and o.in_.tag != "manual" and o.id not in tracked]
        for oid, sym in loose:
            ctx.cancel(oid, "the last entry time passed (no track)")
            ctx.decide({"symbol": sym, "action": "entry_cutoff", "no_track": True, "order_id": oid})

    def _entry_age_check(self, ctx, symbol, t, bar, short):
        s = ctx.settings()
        broken = (t.plan.stop > 0 and bar.h >= t.plan.stop) if short else bar.l <= t.plan.stop
        extra = {"side": "short"} if short else {}
        if broken:
            self.cancel_entry(ctx, symbol, "entry broken: traded at or %s the stop before a fill"
                              % ("over" if short else "under"))
            ctx.decide(dict({"symbol": symbol, "action": "entry_broken"}, **extra))
            return
        t.had_bar = True
        due, age = self._ttl_due(s, t, ctx.now(), bar.c)
        if due:
            self._expire(ctx, symbol, t, age)

    def on_bar(self, ctx, symbol, bar):
        five_done = self.ema.setdefault(symbol, Ema5()).add(bar)
        t = self.t.get(symbol)
        if t is None or t.manual_exit:
            return
        if t.plan.side == Dir.Short:
            self._on_bar_short(ctx, symbol, t, bar, five_done)
            return
        s = ctx.settings()
        if t.st == State.Working:
            self._entry_age_check(ctx, symbol, t, bar, False)
            return
        if t.st != State.Holding or ctx.held(symbol) <= 0:
            return
        if t.stop_retry and not t.stop_id and t.stop_px > 0:
            self._retry_stop(ctx, t)
            if t.st != State.Holding:
                return
        # max_loss_r (a manual switch): an open loss of N R or more at this bar's close is closed at the market
        why = _loss_cap_hit(ctx, t.plan, t.risk, ctx.avg_cost(symbol), bar.c, False)
        if why:
            self._exit_all(ctx, symbol, t, why)
            t.st = State.Done
            return
        if not t.trail and self._watched_targets(ctx, t, bar):
            return
        # A266: the bar of the fill may have made its high before the fill: only its close counts
        t.high = max(t.high, bar.c if bar.t <= t.entry_t else bar.h)
        if t.risk <= 0:
            return   # no stop: no R, so no break-even or trail
        avg = ctx.avg_cost(symbol)
        if (s.breakeven_at_r > 0 and not t.breakeven
                and float(t.high) >= float(avg) + s.breakeven_at_r * float(t.risk)):
            t.breakeven = True
            self._move_stop(ctx, t, tick_round(avg), "break-even at " + _num(s.breakeven_at_r) + "R")
        if s.exit_trail and not t.trail and float(t.high) >= float(avg) + s.trail_activate_r * float(t.risk):
            t.trail = True
            t.under = 0
            self._cancel_ids(ctx, t.targets, "exit trail on")
            t.watched.clear()
            ctx.decide({"symbol": symbol, "action": "trail_on", "high": t.high})
        if not t.trail:
            return
        if s.trail_stop_r > 0:
            to = tick_round(t.high - _llround(s.trail_stop_r * float(t.risk)))
            self._move_stop(ctx, t, to, "trailing stop")
        if five_done:
            e = self.ema[symbol]
            t.under = t.under + 1 if e.last_close < e.ema - 1e-9 else 0
            if t.under >= s.trail_closes:
                self._exit_all(ctx, symbol, t, "%d 5m closes under the EMA9" % t.under)
                t.st = State.Done

    # --- manual orders ---------------------------------------------------------------------------------------------
    def manual_close(self, ctx, symbol, qty, limit):
        lng, sht = ctx.held(symbol), ctx.held_short(symbol)
        if lng <= 0 and sht <= 0:
            return ManualResult("refused", "no position in " + symbol)
        is_short = lng <= 0
        held = sht if is_short else lng
        if qty <= 0 or qty > held:
            qty = held
        t = self.t.get(symbol)
        if t is None:
            t = Track(st=State.Holding)
            t.plan.symbol = symbol
            t.plan.side = Dir.Short if is_short else Dir.Long
            self.t[symbol] = t
        # A261: a manual LIMIT sale keeps the protective stop working until the sale fills or is cancelled; a
        # market sale fills at once and takes the stop off
        keep_stop = limit > 0 and t.stop_id != 0 and t.st != State.Done
        self._cancel_ids(ctx, t.entries, "manual close")
        self._cancel_ids(ctx, t.targets, "manual close")
        if t.stop_id and not keep_stop:
            ctx.cancel(t.stop_id, "manual close")
            t.stop_id = 0
        for o in ctx.open_orders(symbol):
            if not (keep_stop and o.id == t.stop_id):
                ctx.cancel(o.id, "manual close")
        r = ctx.submit(OrderIntent(symbol=symbol, side=Side.Cover if is_short else Side.Sell,
                                   type=OrderType.Limit if limit > 0 else OrderType.Market, limit=limit, qty=qty,
                                   purpose=Purpose.Exit, tag="manual"))
        if not r.ok:
            if t.stop_px > 0 or t.plan.stop > 0:
                if is_short:
                    self._place_exits_short(ctx, t)
                else:
                    self._place_exits(ctx, t)
            return ManualResult("refused", r.reason)
        t.manual_exit = True
        t.manual_id = r.id
        return ManualResult("placed", "%s %d of %d %s" % ("cover" if is_short else "sell", qty, held,
                                                         "at a limit" if limit > 0 else "at the market"))

    def manual_cancel(self, ctx, symbol):
        n = 0
        t = self.t.get(symbol)
        if t is not None:
            n += len(t.entries)
            self._cancel_ids(ctx, t.entries, "manual cancel")
            if t.st == State.Working:
                t.st = State.Done
        for o in ctx.open_orders(symbol):
            if o.in_.purpose == Purpose.Entry:
                ctx.cancel(o.id, "manual cancel")
                n += 1
        exits = 0
        if t is not None and t.manual_exit and t.manual_id:   # A261: a working manual sale is cancelled too
            for w in ctx.open_orders(symbol):
                if w.id == t.manual_id:
                    ctx.cancel(w.id, "manual cancel")
                    exits += 1
                    break
            t.manual_id = 0
            t.manual_exit = False
            # the position's own exits come back (the stop, kept under a limit sale, is placed again with the targets)
            if t.stop_px > 0 or t.plan.stop > 0 or t.plan.t1 > 0:
                if t.plan.side == Dir.Short:
                    self._place_exits_short(ctx, t)
                else:
                    self._place_exits(ctx, t)
        if exits:
            return ManualResult("done", "cancelled the working manual sale"
                                + (" and %d working entry order(s)" % n if n else "")
                                + "; the position's stop and targets are back")
        if n == 0:
            if t is None:
                k = Track(st=State.Done)
                k.plan.symbol = symbol
                self.t[symbol] = k
            return ManualResult("refused", "no working entry in " + symbol)
        return ManualResult("done", "cancelled %d working entry order(s)" % n)

    def manual_entry(self, ctx, plan):
        """A buy or, with plan.side Short, a short sale: plan.buy = the limit, plan.stop required (under a buy, over a
        short sale), plan.t1 optional (0 = the stop only), plan.shares the size."""
        is_short = plan.side == Dir.Short
        word = "short sale" if is_short else "buy"
        t = self.t.get(plan.symbol)
        if t is not None and t.st != State.Done:
            return ManualResult("refused", "the core already has " + plan.symbol + " working or held: sell or cancel first")
        if ctx.held(plan.symbol) > 0 or ctx.held_short(plan.symbol) > 0:
            return ManualResult("refused", "a position in " + plan.symbol + " is already open")
        if plan.buy <= 0 or plan.stop <= 0 or (plan.stop <= plan.buy if is_short else plan.stop >= plan.buy):
            return ManualResult("refused", "a " + word + " needs a stop " + ("over" if is_short else "under") + " its price")
        if plan.t1 > 0 and (plan.t1 >= plan.buy if is_short else plan.t1 <= plan.buy):
            return ManualResult("refused", "the target is not " + ("under the short sale" if is_short else "over the buy"))
        if plan.shares <= 0:
            return ManualResult("refused", "no shares")
        t = Track(plan=replace(plan, ttl_min=0), risk=(plan.stop - plan.buy) if is_short else (plan.buy - plan.stop),
                  placed=ctx.now())
        r = ctx.submit(OrderIntent(symbol=plan.symbol, side=Side.Short if is_short else Side.Buy, type=OrderType.Limit,
                                   limit=plan.buy, qty=plan.shares, purpose=Purpose.Entry, tag="manual",
                                   risk_stop=plan.stop))
        if not r.ok:
            return ManualResult("refused", r.reason)
        t.entries.append(r.id)
        self.t[plan.symbol] = t
        # the owner's order: the plan's entry rules are not applied, on purpose; said once in the decisions
        ctx.decide({"symbol": plan.symbol, "action": "manual_short" if is_short else "manual_buy", "order_id": r.id,
                    "rules": "not applied",
                    "why": "manual: rules not applied (the owner's order: only the risk gate checked it)"})
        return ManualResult("placed", "%s %d at a limit (manual: rules not applied)" % (word, plan.shares))

    def manual_buy(self, ctx, plan):
        """The long manual entry (manual_entry)."""
        return self.manual_entry(ctx, plan)

    def manual_levels(self, ctx, symbol, stop, target):
        """The owner's new levels for a held position (long or short): stop and / or target 1 (0 = keep). The stop
        stays on the losing side of the last price, a target on the winning side; a new target replaces both targets
        with one for the whole position."""
        if stop <= 0 and target <= 0:
            return ManualResult("refused", "no new stop or target")
        t = self.t.get(symbol)
        is_short = ctx.held_short(symbol) > 0
        held = ctx.held_short(symbol) if is_short else ctx.held(symbol)
        if t is None or t.st != State.Holding or held <= 0:
            return ManualResult("refused", "no position in " + symbol + " held by this core")
        if t.manual_exit:
            return ManualResult("refused", "a manual sale of " + symbol + " is working: cancel or wait for it first")
        if target > 0 and t.trail:
            return ManualResult("refused", "the trailing stop has taken the targets off " + symbol + ": only the stop can be set")
        last = ctx.last(symbol)
        stop = tick_round(stop) if stop > 0 else 0
        target = tick_round(target) if target > 0 else 0
        if last > 0:
            if stop > 0 and (stop <= last if is_short else stop >= last):
                return ManualResult("refused", "the stop is " + ("at or under" if is_short else "at or over")
                                    + " the last price: " + ("cover" if is_short else "sell") + " instead")
            if target > 0 and (target >= last if is_short else target <= last):
                return ManualResult("refused", "the target is " + ("at or over" if is_short else "at or under")
                                    + " the last price: " + ("cover" if is_short else "sell") + " instead")
        old_stop = t.stop_px if t.stop_px > 0 else t.plan.stop
        old_t1, old_t2 = t.plan.t1, t.plan.t2
        loosened = False
        if stop > 0:
            loosened = old_stop > 0 and (stop > old_stop if is_short else stop < old_stop)
            t.stop_px = stop
            t.plan.stop = stop
        if target > 0:
            t.plan.t1 = target
            t.plan.t2 = 0   # one target for the whole position
        if is_short:
            self._place_exits_short(ctx, t)
        else:
            self._place_exits(ctx, t)
        ctx.decide({"symbol": symbol, "action": "manual_levels", "side": "short" if is_short else "long", "held": held,
                    "old": {"stop": old_stop, "t1": old_t1, "t2": old_t2},
                    "new": {"stop": t.stop_px, "t1": t.plan.t1, "t2": t.plan.t2},
                    "loosened": loosened, "why": "manual: the owner's levels"})
        if t.st == State.Done:
            return ManualResult("refused", "the new stop could not be placed: the position was closed (see stop_failed)")
        what = ""
        if stop > 0:
            what += "stop " + json.dumps(dollars(stop))
        if target > 0:
            what += (", " if what else "") + "target " + json.dumps(dollars(target))
        return ManualResult("done", "%s set for %d shares%s" % (what, held,
                                                                " (the stop is looser than before)" if loosened else ""))

    # --- the short side (mirrored) ---------------------------------------------------------------------------------
    def _offer_short(self, ctx, plan):
        s = ctx.settings()
        p = replace(plan)
        own = p.own_risk and gate_mode(ctx.config()) == GateMode.AiVirtualFree
        # ai.own_short_levels (shipped off, the owner's rule of 12/24): the AI short's own levels below (no stop or
        # target needed, no sale price band); off: an AI short needs both, as before
        own_levels = own and getattr(ctx.config().ai, "own_short_levels", False)
        if not own and (ctx.held(p.symbol) > 0 or ctx.held_short(p.symbol) > 0):
            return OfferResult(Offer.Refused, "one entry per position: " + p.symbol
                               + " is already held (no add, no averaging down)")
        t = self.t.get(p.symbol)
        if t is not None and own and t.st != State.Working:
            if ctx.held_short(p.symbol) > 0 or ctx.held(p.symbol) > 0:
                return OfferResult(Offer.Refused, "held: one position per ticker (exit it first)")
            del self.t[p.symbol]
            t = None
        if t is not None and not own and self._reenter_ok(ctx, t, p.symbol):
            del self.t[p.symbol]   # A285: the expired short entry sold nothing: a new one may be placed
            t = None
        if t is not None:
            if t.st != State.Working:
                return OfferResult(Offer.Refused, "already entered today")
            if (t.plan.side == Dir.Short and t.plan.buy == p.buy and t.plan.stop == p.stop and t.plan.t1 == p.t1
                    and t.plan.t2 == p.t2):
                return OfferResult(Offer.Refused, "working")
            at_open = not own and self._opened_on_premarket_levels(t, ctx.now())
            if not own and not at_open:   # A258 (H1)
                return OfferResult(Offer.Refused,
                                   "working (keeps its levels and placed time; the list's new levels are not chased)")
            if ctx.held_short(p.symbol) > 0 or ctx.held(p.symbol) > 0:
                return OfferResult(Offer.Refused, "part filled: levels kept")
            self._cancel_ids(ctx, t.entries, "new levels at the open: the pre-market entry is cancelled for them"
                             if at_open else "new levels")
            if at_open:
                ctx.decide({"symbol": p.symbol, "action": "premarket_entry_replaced", "old_buy": t.plan.buy,
                            "buy": p.buy})
            del self.t[p.symbol]
        if not own and s.no_reentry_after_stop and p.symbol in ctx.day().lost:
            return OfferResult(Offer.Refused, "no_reentry_after_stop")
        if not own and p.symbol in ctx.day().entered:
            return OfferResult(Offer.Refused, "already entered today")
        # D18 (the owner 12/23: "AI cores make their own rules"): an AI short in virtual needs only a sale price; a
        # stop and a target are placed when the plan gives them (a stop over the sale, a target under it), as on the
        # long side
        if own_levels:
            if p.buy <= 0:
                return OfferResult(Offer.Refused, "no short sale price")
            if p.stop > 0 and p.stop <= p.buy:
                return OfferResult(Offer.Refused, "the stop is not over the sale")
            if p.t1 > 0 and p.t1 >= p.buy:
                return OfferResult(Offer.Refused, "target 1 is not under the sale")
            if p.stop < 0:
                p.stop = 0
            if p.t1 <= 0:
                p.t1 = p.t2 = 0
            elif p.t2 <= 0 or p.t2 > p.t1:
                p.t2 = p.t1
        else:
            if p.buy <= 0 or p.stop <= 0:
                return OfferResult(Offer.Refused, "no short sale price or stop")
            if p.stop <= p.buy:
                return OfferResult(Offer.Refused, "the stop is not over the sale")
            if p.t1 <= 0 or p.t1 >= p.buy:
                return OfferResult(Offer.Refused, "target 1 is not under the sale")
            if p.t2 <= 0 or p.t2 > p.t1:
                p.t2 = p.t1
        if not own and not self._clamp_levels(ctx, p, True):
            return OfferResult(Offer.Refused, "levels far from the entry and none can be derived")
        if not own and s.min_stop_pct > 0:
            floor_dist = _llround(p.buy * s.min_stop_pct / 100.0)
            if p.stop - p.buy < floor_dist:
                p.stop = tick_round(p.buy + floor_dist)
        # a stop rounded to the tick may meet the sale price: no trade with no risk (and no / 0); an AI short in
        # virtual sets its own levels (it may have no stop)
        if not own_levels and (p.stop <= p.buy or p.t1 >= p.buy):
            return OfferResult(Offer.Refused, "the stop or target 1 rounds onto the sale")
        # max_target_r (a manual switch; never an AI short): the cover targets pulled in before reward / risk is checked
        capped = _cap_targets(ctx, p, True) if not own else ""
        if capped and p.t1 >= p.buy:
            return OfferResult(Offer.Refused, "target 1 rounds onto the sale (max_target_r)")
        if not own:
            stop_pct = 100.0 * (p.stop - p.buy) / float(p.buy)
            if s.max_stop_pct > 0 and stop_pct > s.max_stop_pct + 1e-9:
                return OfferResult(Offer.Refused, "the stop is farther than max_stop_pct")
            rr = float(p.buy - p.t1) / float(p.stop - p.buy)
            if s.min_entry_reward_risk > 0 and rr + 1e-9 < s.min_entry_reward_risk:
                return OfferResult(Offer.Refused, "reward/risk under min_entry_reward_risk")
        last = ctx.last(p.symbol)
        # no short sale while the last price is at or over the stop (it waits; it would be stopped out at once); an
        # AI short with no stop has nothing to wait for
        if p.stop > 0 and last > 0 and last >= p.stop:
            return OfferResult(Offer.Retry, "the last price is at or over the stop")
        # A285: the band is short_limit_band_pct (default 15; the old OSA's virtual broker used 10). Not for an AI short
        # in virtual (D18): its sale price is its own call
        if not own_levels and s.short_limit_band_pct > 0 and last > 0 and float(p.buy) < float(last) * (1 - s.short_limit_band_pct / 100.0):
            return OfferResult(Offer.Retry, "the short sale limit is more than short_limit_band_pct under the last price")
        if not own and last > 0 and last <= p.t1:
            if s.missed_entry == "refuse":
                return OfferResult(Offer.Refused, "missed: the price is at target 1")
            if s.missed_entry == "half":
                p.size *= 0.5
        p.size *= s.short_size_factor   # an AI short's own size (shares) is never cut by it: see below
        risk = p.stop - p.buy if p.stop > 0 else 0
        # no stop (an AI short in virtual): no R, so the default size is the position dollars and the cash only
        by_risk = int(float(px(s.max_risk_per_trade)) * p.size / risk) if risk > 0 else int(s.max_shares)
        by_cost = int(float(px(s.max_position_dollars)) * p.size / p.buy)
        spendable = _spendable(ctx, s)
        per_share = short_reserve(p.buy, s.short_margin_pct)
        if per_share <= 0:
            by_cash = int(s.max_shares)
        else:
            by_cash = cdiv(spendable, per_share) if spendable > 0 else 0
        qty = min(by_risk, by_cost, by_cash, int(s.max_shares))
        if own and p.shares > 0:
            if p.shares > by_cash:
                return OfferResult(Offer.Refused, "not enough cash for the plan's size")
            qty = p.shares
        elif p.shares > 0:
            qty = min(qty, p.shares)
        if qty <= 0 and by_cash <= 0:
            return OfferResult(Offer.Retry, "not enough cash")
        if qty <= 0:
            return OfferResult(Offer.Refused, "sized to 0 shares")
        qty = ctx.owner().sized(p.symbol, qty)   # A485
        # max_order_pct_adv (the old OSA's liquidity_reason): refused, as the old OSA did, not cut to the limit
        if p.max_adv_qty > 0 and qty > p.max_adv_qty:
            return OfferResult(Offer.Refused, "liquidity: %d shares over %s" % (qty, p.adv_cap))
        return self._place_entry(ctx, p, risk, Side.Short, "s", qty, capped)

    def _place_exits_short(self, ctx, t):
        s = ctx.settings()
        sym = t.plan.symbol
        for i in t.targets:
            ctx.cancel(i, "resize")
        t.targets.clear()
        t.watched.clear()
        if t.stop_id:
            ctx.cancel(t.stop_id, "resize")
        t.stop_id = 0
        held = ctx.held_short(sym)
        if held <= 0:
            return
        if t.stop_px == 0:
            t.stop_px = t.plan.stop
        # an AI short in virtual may have no stop (D18): none is placed
        if t.stop_px > 0 and not self._place_stop(ctx, t, self._stop_intent(sym, Side.Cover, t.stop_px, held), False,
                                                  "protective stop") and t.st == State.Done:
            return   # covered: no target
        if t.trail or t.plan.t1 <= 0:
            return   # the trail took the targets off; or no target known (a pinned short)
        rr = float(t.plan.buy - t.plan.t1) / float(t.risk) if t.risk > 0 else 0.0
        tg = self._targets(s, t, held, rr, t.plan.t2 < t.plan.t1)
        self._submit_targets(ctx, t, Side.Cover, tg)

    def _move_stop_short(self, ctx, t, to, why):
        if t.stop_px != 0 and to >= t.stop_px:
            return   # a short's stop is never raised
        t.stop_px = to
        if t.stop_id:
            ctx.cancel(t.stop_id, why)
        t.stop_id = 0
        held = ctx.held_short(t.plan.symbol)
        if held <= 0:
            return
        self._place_stop(ctx, t, self._stop_intent(t.plan.symbol, Side.Cover, to, held), True, why)
        ctx.decide({"symbol": t.plan.symbol, "action": "stop_moved", "side": "short", "to": to, "why": why})

    def _exit_all_short(self, ctx, symbol, t, why):
        self._cancel_ids(ctx, t.entries, why)
        self._cancel_ids(ctx, t.targets, why)
        if t.stop_id:
            ctx.cancel(t.stop_id, why)
        t.stop_id = 0
        held = ctx.held_short(symbol)
        if held > 0:
            ctx.submit(OrderIntent(symbol=symbol, side=Side.Cover, type=OrderType.Market, qty=held,
                                   purpose=Purpose.Exit, tag="x"))
        ctx.decide({"symbol": symbol, "action": "exit", "side": "short", "why": why})

    def _on_fill_short(self, ctx, t, f):
        if f.side == Side.Short:
            self._entry_filled(ctx, t, f.order_id)
            t.st = State.Holding
            t.low = f.price if t.low == 0 else min(t.low, f.price)
            t.entry_t = max(t.entry_t, f.t)
            self._place_exits_short(ctx, t)
            return
        if f.side != Side.Cover:
            return
        if _closed_order(ctx, f.order_id):   # A459
            t.targets[:] = [i for i in t.targets if i != f.order_id]
            if f.order_id == t.stop_id:
                t.stop_id = 0
            if f.order_id == t.manual_id:
                t.manual_id = 0
        if ctx.held_short(f.symbol) <= 0:
            self._close_track(ctx, t, True)
            return
        if t.manual_exit and not t.manual_id:
            t.manual_exit = False
            self._place_exits_short(ctx, t)
            return
        if t.st == State.Done or (t.manual_exit and not t.stop_id):
            return   # the closing cover filled in part: its rest works on
        keep = t.stop_px
        t.stop_px = 0
        if t.stop_id:
            ctx.cancel(t.stop_id, "resize")
        t.stop_id = 0
        self._move_stop_short(ctx, t, keep, "resize after a partial cover")

    def _on_bar_short(self, ctx, symbol, t, bar, five_done):
        s = ctx.settings()
        if t.st == State.Working:
            self._entry_age_check(ctx, symbol, t, bar, True)
            return
        if t.st != State.Holding or ctx.held_short(symbol) <= 0:
            return
        if t.stop_retry and not t.stop_id and t.stop_px > 0:
            self._retry_stop(ctx, t)
            if t.st != State.Holding:
                return
        # max_loss_r (a manual switch), mirrored: the loss of a short is the close over its sale price
        why = _loss_cap_hit(ctx, t.plan, t.risk, ctx.avg_short(symbol), bar.c, True)
        if why:
            self._exit_all_short(ctx, symbol, t, why)
            t.st = State.Done
            return
        if not t.trail and self._watched_targets(ctx, t, bar):
            return
        bar_low = bar.c if bar.t <= t.entry_t else bar.l   # A266: the fill's bar gives only its close
        t.low = bar_low if t.low == 0 else min(t.low, bar_low)
        if t.risk <= 0:
            return   # no stop (an AI short in virtual): no R, so no break-even or trail
        avg = ctx.avg_short(symbol)
        risk = float(t.risk)
        if s.breakeven_at_r > 0 and not t.breakeven and float(t.low) <= float(avg) - s.breakeven_at_r * risk:
            t.breakeven = True
            self._move_stop_short(ctx, t, tick_round(avg), "break-even at " + _num(s.breakeven_at_r) + "R")
        if s.exit_trail and not t.trail and float(t.low) <= float(avg) - s.trail_activate_r * risk:
            t.trail = True
            t.under = 0
            self._cancel_ids(ctx, t.targets, "exit trail on")
            t.watched.clear()
            ctx.decide({"symbol": symbol, "action": "trail_on", "side": "short", "low": t.low})
        if not t.trail:
            return
        if s.trail_stop_r > 0:
            self._move_stop_short(ctx, t, tick_round(t.low + _llround(s.trail_stop_r * risk)), "trailing stop")
        if five_done:
            e = self.ema[symbol]
            t.under = t.under + 1 if e.last_close > e.ema + 1e-9 else 0
            if t.under >= s.trail_closes:
                self._exit_all_short(ctx, symbol, t, "%d 5m closes over the EMA9" % t.under)
                t.st = State.Done

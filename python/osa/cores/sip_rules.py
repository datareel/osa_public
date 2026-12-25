# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""SipRulesStrategy (model "sip_rules"): the SIP day trade plan rows as fixed rules. Each row is an EntryPlan for the
shared Executor; the ported core switches (switches.py) may make a row wait or move its levels; trade_memory looks
up the entry's history before the first offer of a symbol each day (shadow: logged; enforce: skip or half size)."""
import math

from osa.broker.broker import Purpose
from osa.calendar import market as cal
from osa.core.cnum import cdiv, cround
from osa.core.json_io import dumps
from osa.core.types import Dir, Side, _llround, dollars
from osa.settings.settings import is_ai_model
from osa.trading.executor import EntryPlan, Executor, Offer
from osa.trading.strategy import Strategy

from . import tech_checks as tech
from .plan_list import PlanListState
from .switches import (Confirm, apply_entry_price, apply_extended_rules, apply_realistic_target, apply_stop_tier,
                       big_day_gain_reason, confirm_entry, entry_filter_reason, halt_reason, min_adv20_reason,
                       regime_positions, sub1_volume_reason)
from .trade_memory import TradeRecord, entry_features, memory_verdict


class Entered:
    def __init__(self, q, risk=0.0, bought=0):
        self.q = q
        self.risk = risk       # dollars per share
        self.bought = bought   # shares bought (a short: sold)


def unknown_record(core, model, symbol):
    """The record of a round trip whose entry this core did not see (a restart, a manual buy)."""
    return TradeRecord(core=core, model=model, symbol=symbol, setup="unknown", entry_bucket="unknown",
                       price_band="unknown", gap_bucket="unknown", rvol_bucket="unknown", news="unknown")


def hold_minutes(entered, closed):
    return int(cdiv(closed - entered, 60)) if entered else 0


def memory_keys_json(q, keys):
    return {k: q.key(k) for k in keys}


def set_adv_cap(s, adv, adv_src, p):
    """max_order_pct_adv: the most shares an entry at p.buy may take, from the 20-day mean dollar volume (0 or none
    known: no limit); the executor refuses a larger entry (Executor.offer)."""
    p.max_adv_qty = 0
    p.adv_cap = ""
    if not (s.max_order_pct_adv > 0) or not (adv > 0) or p.buy <= 0:
        return
    adv_shares = adv / dollars(p.buy)
    p.max_adv_qty = max(1, int(math.floor(adv_shares * s.max_order_pct_adv / 100.0 + 1e-9)))
    p.adv_cap = ("%g" % s.max_order_pct_adv + "% of the average daily volume " + str(_llround(adv_shares))
                 + " shares (adv20_src " + adv_src + ")")


def round2_dump(x):
    """A double rounded to 2 places as the engine's JSON prints it."""
    return dumps(cround(float(x) * 100) / 100)


class SipRulesStrategy(Strategy):
    def __init__(self, memory=None, daily=None):
        """memory: the shared TradeMemory (None: no lookups, no records; replays of recorded days). daily: each
        symbol's DailyStats before the day (the previous close for big_day_gain_pct; empty: not known)."""
        self.mem = memory
        self.daily = dict(daily or {})
        self.ex = Executor()
        self.entered = {}
        self.memo = {}           # symbol -> (enforced skip, verdict) today
        self.closed_seen = 0
        self.lookups = self.poor = self.applied = self.recorded = 0
        self.pending = {}        # the latest row per symbol not yet placed
        self.confirmed = set()   # entries placed at confirmation levels (kept, not re-leveled)
        self.last_note = {}
        self.list_ = PlanListState()   # A258: the newest plan list
        self.adv20_store = {}    # adv20 from the hourly bar store (wants_adv20)
        self.tech = {}           # the technical checks' bars before the day (tech_checks.History)
        self.theme = None        # A493 max_positions_per_theme: symbol -> theme ("fund", a sector; "": not known)

    # A277: a symbol's levels learnt in the day
    def wants_daily(self, symbol):
        return symbol not in self.daily

    def add_daily(self, symbol, stats):
        self.daily.setdefault(symbol, stats)

    def wants_tech(self, symbol):
        return symbol not in self.tech

    def add_tech(self, symbol, bars):
        self.tech.setdefault(symbol, tech.history_from_json(bars))

    def wants_adv20(self, symbol):
        d = self.daily.get(symbol)
        return symbol not in self.adv20_store and (d is None or not (getattr(d, "adv20", 0) > 0))

    def add_adv20(self, symbol, v):
        self.adv20_store.setdefault(symbol, v)

    def set_themes(self, f):
        """A493 (max_positions_per_theme): f(symbol) -> a stock's theme ("": not known, never counted)."""
        self.theme = f

    def name(self):
        return "sip_rules"

    def executor(self):
        return self.ex

    # hooks for a model built on these rules
    def shape(self, ctx, row, p):
        """(ok, why): reshape or refuse a plan row before the memory lookup."""
        return True, ""

    def placed(self, ctx, row, p):
        pass

    def regime_tag(self):
        """The regime recorded with the trade ("": unknown)."""
        return self.day_regime()

    def note(self, ctx, symbol, result, why):
        key = result + ": " + why
        if self.last_note.get(symbol) == key:
            return
        self.last_note[symbol] = key
        ctx.decide({"symbol": symbol, "model": self.name(), "result": result, "why": why})

    def try_row(self, ctx, row):
        s = ctx.settings()
        # A285: the old OSA refused "Bearish" only; "Mixed" (and any other) only with refuse_mixed_direction
        if row.direction and row.direction != "Bullish" and (row.direction == "Bearish" or s.refuse_mixed_direction):
            self.pending.pop(row.symbol, None)
            self.note(ctx, row.symbol, "refused", "direction " + row.direction + " (longs only)")
            return
        # A124: a long row whose Entry_State is "Below stop" (the setup is broken) is refused
        if row.side == Dir.Long and getattr(row, "entry_state", "") == "Below stop":
            self.pending.pop(row.symbol, None)
            self.note(ctx, row.symbol, "refused", "entry state Below stop")
            return
        if math.isfinite(row.score) and row.score < s.min_day_trade_score:
            self.pending.pop(row.symbol, None)
            self.note(ctx, row.symbol, "refused", "Day_Trade_Score under min_day_trade_score")
            return
        p = EntryPlan(symbol=row.symbol, buy=row.buy, add=row.add, stop=row.stop, t1=row.t1, t2=row.t2,
                      source="sip_plan")
        applied = ""   # what the ported switches changed (added to the decision's reason)
        if row.side == Dir.Long:
            if s.confirm_entry and row.symbol in self.confirmed and self.ex.working(row.symbol):
                self.pending.pop(row.symbol, None)
                self.note(ctx, row.symbol, "refused", "working (a confirmation entry keeps its levels)")
                return
            wait, applied = self.switches(ctx, row, p)
            if wait:
                self.pending[row.symbol] = row
                self.note(ctx, row.symbol, "waiting", wait)
                return
        ok, why = self.shape(ctx, row, p)
        if not ok:
            self.pending.pop(row.symbol, None)
            self.note(ctx, row.symbol, "refused", why)
            return
        if not self.memory_check(ctx, row, p):
            self.pending.pop(row.symbol, None)
            self.note(ctx, row.symbol, "refused", "trade_memory: " + self.memo[row.symbol][1])
            return
        r = self.ex.offer(ctx, p)
        if r.status == Offer.Placed and p.source == "confirm_break":
            self.confirmed.add(row.symbol)
        if r.status == Offer.Placed:
            self.placed(ctx, row, p)
        if r.status == Offer.Placed and row.symbol not in self.entered:
            q = entry_features(ctx.config().name, self.name(), row, ctx.now())
            if self.regime_tag():
                q.regime = self.regime_tag()
            if self.mem is not None:
                q.options_lean = ctx.options_lean(row.symbol).lean
            risk = dollars(row.buy - row.stop) if not applied else dollars(p.buy - p.stop)
            self.entered[row.symbol] = Entered(q, risk)
        if r.status == Offer.Retry:
            self.pending[row.symbol] = row
            self.note(ctx, row.symbol, "waiting", r.reason)
            return
        self.pending.pop(row.symbol, None)
        self.note(ctx, row.symbol, "placed" if r.status == Offer.Placed else "refused",
                  r.reason + ("" if not applied else "; " + applied))

    def on_plan(self, ctx, row):
        if self.list_.on:   # A258: the list decides: a listed symbol's row is refreshed (on_minute tries it); a row
            if row.symbol in self.list_.rows:   # whose symbol is not on the list in effect is not traded
                self.list_.rows[row.symbol] = row
            return
        self.try_row(ctx, row)

    def on_list(self, ctx, lst):
        for sym in self.list_.take(lst, self.pending):
            self.note(ctx, sym, "dropped", "left the plan list (A258)")
        self.pending.clear()   # the list is the state now: on_minute tries every listed row

    def switches(self, ctx, row, p):
        """(wait, applied): the ported core switches in old_osa's order (adv20, the sub-$1 volume floor, the
        confirmation entry, the big day gain gate, the entry filters, the technical checks, halts and room, then the
        entry price, the stop tier, the realistic targets and the rules outside regular hours). wait "" = go on."""
        s = ctx.settings()
        bars = ctx.market().bars(row.symbol)
        applied = ""
        d = self.daily.get(row.symbol)
        # adv20: the feed's daily stats first, else (adv20_source feed_then_store) the hourly bar store's; the source
        # used goes with the decision (adv20_src feed | store | none)
        adv, adv_src = 0.0, "none"
        if d is not None and getattr(d, "adv20", 0) > 0:
            adv, adv_src = d.adv20, "feed"
        elif s.adv20_source == "feed_then_store":
            a = self.adv20_store.get(row.symbol, 0)
            if a > 0:
                adv, adv_src = a, "store"
        why = min_adv20_reason(s, row, adv)
        if why:
            return why + " (adv20_src " + adv_src + ")", applied
        adv_note = ""
        if s.min_avg_dollar_volume_20d > 0 and row.side == Dir.Long:
            adv_note = "adv20_src " + adv_src + (" %d" % _llround(adv) if adv > 0 else "")
        why = sub1_volume_reason(s, row, bars, ctx.now())
        if why:
            return why, applied
        if s.confirm_entry and not self.ex.working(row.symbol) and row.symbol not in ctx.day().entered:
            c, why = confirm_entry(s, bars, ctx.now(), p)
            if c == Confirm.Wait:
                return why, applied
            if c == Confirm.Enter:
                applied = why
        why = big_day_gain_reason(s, bars, ctx.last(row.symbol), 0.0 if d is None else d.prior_close)
        if why:
            return why, applied
        why = entry_filter_reason(s, row, bars, ctx.last(row.symbol), ctx.now())   # A489
        if why:
            return why, applied
        if tech.tech_entry_on(s):   # the technical entry checks: wait and retry next minute
            why = tech.tech_entry_reason(s, getattr(row, "news_rating", ""), self.tech.get(row.symbol), bars,
                                         ctx.last(row.symbol), ctx.now(), getattr(row, "news_time", ""))
            if why:
                return why, applied
        # momentum_fade_block (a manual switch, docs/manual_switches.md): waits as the technical checks do; never an
        # AI core
        if s.momentum_fade_block and not is_ai_model(ctx.config().model):
            why = tech.momentum_fade_reason(s, self.tech.get(row.symbol), bars, ctx.now())
            if why:
                return why, applied
        why = halt_reason(s, ctx.halt(row.symbol), bars, ctx.now())   # A493
        if not why:
            why = self.room_reason(ctx, row.symbol)
        if why:
            return why, applied

        def add(w):
            nonlocal applied
            applied += ("; " if applied else "") + w
        if adv_note:
            add(adv_note)
        # entry_price_mode last first, so the stop tiers are taken from the buy actually placed
        for fn in (lambda: apply_entry_price(s, ctx.last(row.symbol), p), lambda: apply_stop_tier(s, row, p),
                   lambda: apply_realistic_target(s, row, p)):
            w = fn()
            if w:
                add(w)
        why, wide = apply_extended_rules(s, row, ctx.now(), p)   # A493
        if wide:
            add(wide)
        set_adv_cap(s, adv, adv_src, p)
        return why, applied

    def room_reason(self, ctx, symbol):
        """A493: the weak market (dynamic_positions) and theme (max_positions_per_theme) limits: "" or why."""
        s = ctx.settings()
        if not s.dynamic_positions and s.max_positions_per_theme <= 0:
            return ""
        names = {k for k, v in ctx.day().positions.items() if v.qty > 0}
        for o in ctx.open_orders():
            if o.in_.purpose == Purpose.Entry and o.in_.side == Side.Buy:
                names.add(o.in_.symbol)
        if symbol in names:
            return ""
        tag = self.regime_tag()
        if s.dynamic_positions and len(names) >= regime_positions(s, tag):
            return "dynamic_positions: %d of %d positions in a %s market" % (regime_positions(s, tag),
                                                                            s.max_open_positions, tag)
        if s.max_positions_per_theme > 0 and self.theme is not None:
            theme = self.theme(symbol)
            n = sum(1 for x in names if self.theme(x) == theme) if theme else 0
            if n >= s.max_positions_per_theme:
                return "max_positions_per_theme: %d in %s" % (n, theme)
        return ""

    def cancel_halted(self, ctx):
        """A493 halt_cancel: a halt takes a working buy back (the owner's own orders stay); the row is offered again
        once the stock trades, at the list's levels of then."""
        s = ctx.settings()
        if not s.halt_cancel:
            return
        why = {}
        for o in ctx.open_orders():
            if o.in_.purpose != Purpose.Entry or o.in_.side != Side.Buy or o.in_.tag == "manual":
                continue
            h = ctx.halt(o.in_.symbol)
            halted = getattr(h, "halted", 0) if h is not None else 0
            if halted <= 0 or (halted < o.placed and not halt_reason(s, h, ctx.market().bars(o.in_.symbol),
                                                                     ctx.now()).startswith("halted")):
                continue
            why[o.in_.symbol] = "halt_cancel: " + getattr(h, "text", "")
        for sym in sorted(why):
            self.ex.cancel_halted(ctx, sym, why[sym])

    def memory_check(self, ctx, row, p):
        """trade_memory: the lookup before an entry (once per symbol and day); False = enforce skips the entry."""
        m = ctx.config().memory
        if self.mem is None or not m.enabled:
            return True
        got = self.memo.get(row.symbol)
        if got is None:
            q = entry_features(ctx.config().name, self.name(), row, ctx.now())
            if self.regime_tag():
                q.regime = self.regime_tag()
            if "options_lean" in m.keys:
                q.options_lean = ctx.options_lean(row.symbol).lean
            st = self.mem.lookup(q, m.keys, ctx.day_date(), m.lookback_days)
            v = memory_verdict(m, st)
            self.lookups += 1
            if v.verdict == "poor":
                self.poor += 1
            if v.applied:
                self.applied += 1
            ctx.decide({"type": "memory", "symbol": row.symbol, "model": self.name(),
                        "mode": "enforce" if m.mode == "enforce" else "shadow", "keys": memory_keys_json(q, m.keys),
                        "stats": st.to_json(), "verdict": v.verdict, "action": v.action, "applied": v.applied,
                        "lookback_days": m.lookback_days, "min_samples": m.min_samples})
            why = "%s (%d matches, win rate %s, avg R %s)" % (v.verdict, st.n, round2_dump(st.win_rate),
                                                              round2_dump(st.avg_r))
            got = self.memo[row.symbol] = (v.applied and v.action == "skip", why)
            if v.applied and v.action == "half_size":
                p.size *= 0.5
        elif m.mode == "enforce" and not got[0] and got[1].startswith("poor") and m.action == "half_size":
            p.size *= 0.5   # a retry of the same row keeps the half size
        return not got[0]

    def on_bar(self, ctx, symbol, bar):
        self.ex.on_bar(ctx, symbol, bar)

    def on_fill(self, ctx, f):
        self.ex.on_fill(ctx, f)
        if f.side == Side.Buy and f.symbol in self.entered:
            self.entered[f.symbol].bought += f.qty
        self.record_closed(ctx)

    def record_closed(self, ctx):
        cl = ctx.day().closed
        while self.closed_seen < len(cl):
            c = cl[self.closed_seen]
            self.closed_seen += 1
            if self.mem is None:
                continue
            e = self.entered.get(c.symbol)
            r = TradeRecord(**vars(e.q)) if e is not None else unknown_record(ctx.config().name, self.name(), c.symbol)
            r.day = cal.iso(ctx.day_date())
            r.closed = c.closed
            r.hold_min = hold_minutes(r.entered, c.closed)
            r.pnl = dollars(c.pnl)
            if e is not None and e.risk > 0 and e.bought > 0:
                r.r_mult = r.pnl / (e.risk * float(e.bought))
            r.source = "osa"
            if (not r.regime or r.regime == "unknown") and self.day_regime():
                r.regime = self.day_regime()
            if self.mem.add(r)[0]:
                self.recorded += 1
            self.entered.pop(c.symbol, None)

    def status(self):
        if self.mem is None:
            return None
        return {"memory": {"lookups": self.lookups, "poor": self.poor, "applied": self.applied,
                           "recorded": self.recorded}}

    def on_minute(self, ctx):
        self.record_closed(ctx)
        self.cancel_halted(ctx)
        if self.list_.on:   # A258: every listed row, every minute (a passing refusal is tried again)
            rows = self.list_.listed()
        else:
            rows = [self.pending[k] for k in sorted(self.pending)]
        for r in rows:
            self.try_row(ctx, r)

    def on_disable(self, ctx):
        self.pending.clear()
        self.list_.rows.clear()
        self.ex.cancel_all_entries(ctx, "core disabled")

    def on_day_end(self, ctx):
        self.record_closed(ctx)

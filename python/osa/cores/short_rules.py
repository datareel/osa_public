# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""ShortRulesStrategy: the short side of the SIP rules model. A sip_rules core with plan_side "short" (short_bias)
trades the short day trade list as fixed rules: each short row is an EntryPlan with side Short for the shared Executor
(a short sale limit at Short_Entry, a cover stop at Stop_Cover, cover targets at Cover_Target_1 / _2).

A row with a Short_Score under short_min_score is not traded (an unknown score is not a refusal reason); a ticker gets
one short entry a day and keeps the levels it was placed with; an entry the gate refuses for a reason that can pass
waits and is offered again each minute. trade_memory is SHADOW ONLY here: the first offer of a ticker each day looks
up the short round trips of earlier days and logs the verdict; each closed short round trip is recorded."""
import math

from osa.calendar import market as cal
from osa.core.types import Dir, Side, dollars
from osa.trading.executor import EntryPlan, Executor, Offer
from osa.trading.strategy import Strategy

from .plan_list import PlanListState
from .sip_rules import Entered, hold_minutes, memory_keys_json, unknown_record
from .switches import apply_short_trap
from .trade_memory import TradeRecord, entry_features, memory_verdict


class ShortRulesStrategy(Strategy):
    def __init__(self, memory=None):
        self.mem = memory
        self.ex = Executor()
        self.entered = {}
        self.looked_up = set()
        self.closed_seen = 0
        self.lookups = self.poor = self.recorded = 0
        self.pending = {}           # the latest row per symbol not yet placed
        self.list_ = PlanListState()   # A258: the newest plan list (plan_list.py)
        self.last_note = {}

    def name(self):
        return "sip_rules"

    def executor(self):
        return self.ex

    def shape(self, ctx, row, p):
        return True, ""

    def placed(self, ctx, row, p):
        pass

    def note(self, ctx, symbol, result, why):
        key = result + ": " + why
        if self.last_note.get(symbol) == key:
            return
        self.last_note[symbol] = key
        ctx.decide({"symbol": symbol, "model": self.name(), "side": "short", "result": result, "why": why})

    def try_row(self, ctx, row):
        s = ctx.settings()
        if row.side != Dir.Short:
            self.note(ctx, row.symbol, "refused", "a long row (plan_side short trades the short list)")
            return
        if self.ex.known(row.symbol):   # a ticker once placed keeps its first levels all day
            self.pending.pop(row.symbol, None)
            if self.ex.working(row.symbol):
                self.note(ctx, row.symbol, "kept", "working: the levels it was placed with are kept")
            return
        if math.isfinite(row.score) and row.score < s.short_min_score:
            self.pending.pop(row.symbol, None)
            self.note(ctx, row.symbol, "refused", "Short_Score under short_min_score")
            return
        p = EntryPlan(symbol=row.symbol, side=Dir.Short, buy=row.buy, add=row.add, stop=row.stop, t1=row.t1, t2=row.t2,
                      source="sip_short_plan")
        trap = apply_short_trap(s, ctx.market().bars(row.symbol), ctx.now(), p)   # A493
        ok, why = self.shape(ctx, row, p)
        if not ok:
            self.pending.pop(row.symbol, None)
            self.note(ctx, row.symbol, "refused", why)
            return
        self.memory_shadow(ctx, row)
        r = self.ex.offer(ctx, p)
        if r.status == Offer.Placed:
            self.placed(ctx, row, p)
        if r.status == Offer.Placed and self.mem is not None and row.symbol not in self.entered:
            q = entry_features(ctx.config().name, self.name(), row, ctx.now())
            q.side = "short"
            q.options_lean = ctx.options_lean(row.symbol).lean
            self.entered[row.symbol] = Entered(q, dollars(row.stop - row.buy) if not trap else dollars(p.stop - p.buy))
        if r.status == Offer.Retry:
            self.pending[row.symbol] = row
            self.note(ctx, row.symbol, "waiting", r.reason)
            return
        self.pending.pop(row.symbol, None)
        self.note(ctx, row.symbol, "placed" if r.status == Offer.Placed else "refused",
                  r.reason + ("; " + trap if trap else ""))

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

    def memory_shadow(self, ctx, row):
        m = ctx.config().memory
        if self.mem is None or not m.enabled or row.symbol in self.looked_up:
            return
        self.looked_up.add(row.symbol)
        q = entry_features(ctx.config().name, self.name(), row, ctx.now())
        q.side = "short"
        if "options_lean" in m.keys:
            q.options_lean = ctx.options_lean(row.symbol).lean
        st = self.mem.lookup(q, m.keys, ctx.day_date(), m.lookback_days)
        v = memory_verdict(m, st)
        self.lookups += 1
        if v.verdict == "poor":
            self.poor += 1
        ctx.decide({"type": "memory", "symbol": row.symbol, "model": self.name(), "side": "short", "mode": "shadow",
                    "keys": memory_keys_json(q, m.keys), "stats": st.to_json(), "verdict": v.verdict,
                    "action": v.action, "applied": False, "lookback_days": m.lookback_days,
                    "min_samples": m.min_samples})

    def on_bar(self, ctx, symbol, bar):
        self.ex.on_bar(ctx, symbol, bar)

    def on_fill(self, ctx, f):
        self.ex.on_fill(ctx, f)
        if f.side == Side.Short and f.symbol in self.entered:
            self.entered[f.symbol].bought += f.qty
        self.record_closed(ctx)

    def record_closed(self, ctx):
        cl = ctx.day().closed
        while self.closed_seen < len(cl):
            c = cl[self.closed_seen]
            self.closed_seen += 1
            if self.mem is None or c.side != Dir.Short:
                continue
            e = self.entered.get(c.symbol)
            r = TradeRecord(**vars(e.q)) if e is not None else unknown_record(ctx.config().name, self.name(), c.symbol)
            r.side = "short"
            r.day = cal.iso(ctx.day_date())
            if (not r.regime or r.regime == "unknown") and self.day_regime():
                r.regime = self.day_regime()
            r.closed = c.closed
            r.hold_min = hold_minutes(r.entered, c.closed)
            r.pnl = dollars(c.pnl)
            if e is not None and e.risk > 0 and e.bought > 0:
                r.r_mult = r.pnl / (e.risk * float(e.bought))
            r.source = "osa"
            if self.mem.add(r)[0]:
                self.recorded += 1
            self.entered.pop(c.symbol, None)

    def status(self):
        if self.mem is None:
            return None
        return {"memory": {"lookups": self.lookups, "poor": self.poor, "applied": 0, "recorded": self.recorded,
                           "mode": "shadow"}}

    def on_minute(self, ctx):
        self.record_closed(ctx)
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

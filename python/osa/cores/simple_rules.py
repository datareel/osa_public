# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Model "simple_rules": the one small rule set every rules core can share. It trades the core's SIP plan rows through
the same executor as sip_rules, with these rules (every threshold in the core.json "simple" block):
  entry:   reward/risk on target 1 >= min_reward_risk, buy >= min_price, the regular session only, no new long after
           last_long_entry; longs only in long_regimes (regime.py), or shadowed
  brake:   max_losses_per_day losing round trips and the core is done for the day
  manage:  the plan's stop placed and the size from it (about -1R when stopped), the stop to the cost at
           +breakeven_r, half sold at +partial_r, the rest at the plan's last target capped at max_target_r
  close:   flat at flatten_at (no carry); no exit trail
  cross:   optional, at most max_cores_per_ticker simple cores in one ticker a day (a TickerBook the manager shares)
SimpleShortStrategy mirrors them for a short list core (R = stop - entry; shorts only in short_regimes)."""
import threading

from osa.calendar import market as cal
from osa.core.types import _llround, dollars, px, tick_round

from .regime import Regime
from .short_rules import ShortRulesStrategy
from .sip_rules import SipRulesStrategy


class TickerBook:
    """Which cores entered which ticker on a day (shared by the cores of one manager)."""

    def __init__(self):
        self._mu = threading.Lock()
        self._m = {}

    def others(self, day, symbol, core):
        with self._mu:
            s = self._m.get(day + "|" + symbol)
            if s is None:
                return 0
            return len(s) - (1 if core in s else 0)

    def add(self, day, symbol, core):
        with self._mu:
            self._m.setdefault(day + "|" + symbol, set()).add(core)


def fmt2(x):
    return "%.2f" % x


def _regime_filter(st, ctx, row, side, regimes, shadow):
    """The regime filter, noted once per symbol: (allowed, rg)."""
    rg = st.regime.label
    allowed = rg in regimes
    if row.symbol not in st.regime_noted:
        st.regime_noted.add(row.symbol)
        ctx.decide({"type": "regime", "symbol": row.symbol, "model": st.name(), "side": side, "regime": rg,
                    "mode": "shadow" if shadow else "enforce", "filter": "allow" if allowed else "refuse",
                    "why": st.regime.why})
        if not allowed:
            if shadow:
                st.shadow_would_refuse += 1
            else:
                st.regime_refused += 1
    return allowed, rg


def _cross_check(st, ctx, row):
    s = ctx.config().simple
    if st.book is not None and s.max_cores_per_ticker > 0:
        n = st.book.others(cal.iso(ctx.day_date()), row.symbol, ctx.config().name)
        if n >= s.max_cores_per_ticker:
            return "simple: %d other core(s) entered this ticker today (max_cores_per_ticker)" % n
    return ""


def _regime_status(st):
    return {"regime": st.regime.label, "asof": st.regime.asof, "why": st.regime.why,
            "shadow_would_refuse": st.shadow_would_refuse, "refused": st.regime_refused}


class SimpleRulesStrategy(SipRulesStrategy):
    def __init__(self, regime=None, memory=None, book=None):
        super().__init__(memory)
        self.regime = regime if regime is not None else Regime()
        self.book = book
        self.regime_noted = set()
        self.shadow_would_refuse = self.regime_refused = 0

    def name(self):
        return "simple_rules"

    def regime_tag(self):
        return self.regime.label

    def shape(self, ctx, row, p):
        s = ctx.config().simple
        risk = p.buy - p.stop
        if p.buy <= 0 or p.stop <= 0 or risk <= 0:
            return False, "simple: no risk (the stop is not under the buy)"
        if p.t1 <= p.buy:
            return False, "simple: no target 1 over the buy"
        rr = float(p.t1 - p.buy) / float(risk)
        if rr + 1e-9 < s.min_reward_risk:
            return False, "simple: reward/risk %s under min_reward_risk %s" % (fmt2(rr), fmt2(s.min_reward_risk))
        if s.min_price > 0 and dollars(p.buy) + 1e-9 < s.min_price:
            return False, "simple: buy under min_price " + fmt2(s.min_price)
        allowed, rg = _regime_filter(self, ctx, row, "long", s.long_regimes, s.regime_mode == "shadow")
        if not allowed and s.regime_mode != "shadow":
            return False, "simple: regime %s (longs open only in the long_regimes)" % rg
        why = _cross_check(self, ctx, row)
        if why:
            return False, why
        last = max(p.t1, p.t2)
        cap = p.buy + _llround(s.max_target_r * float(risk))
        fin = tick_round(min(last, cap))
        half = tick_round(p.buy + _llround(s.partial_r * float(risk)))
        if fin > half:
            p.t1, p.t2 = half, fin
        else:
            p.t1, p.t2 = fin, 0
        p.source = "simple_rules"
        return True, ""

    def placed(self, ctx, row, p):
        if self.book is not None:
            self.book.add(cal.iso(ctx.day_date()), row.symbol, ctx.config().name)

    def status(self):
        j = super().status()
        if not isinstance(j, dict):
            j = {}
        j["regime"] = _regime_status(self)
        return j


class SimpleShortStrategy(ShortRulesStrategy):
    def __init__(self, regime=None, book=None, daily=None):
        super().__init__(None)
        self.regime = regime if regime is not None else Regime()
        self.book = book
        self.daily = dict(daily or {})
        self.regime_noted = set()
        self.shadow_would_refuse = self.regime_refused = 0

    def name(self):
        return "simple_rules"

    def own_levels(self, ctx, row, p):
        s = ctx.config().simple
        d = self.daily.get(row.symbol)
        if d is None or d.atr <= 0:
            return False, "simple: own levels: no ATR(14) for " + row.symbol
        e = p.buy
        stop = e + px(s.stop_atr_mult * d.atr)
        hi = 0
        if s.stop_over_day_high:
            for b in ctx.market().bars(row.symbol):
                hi = max(hi, b.h)
            if hi > 0:
                stop = max(stop, hi + px(s.stop_high_buffer_atr * d.atr))
        if s.short_min_stop_pct > 0:
            stop = max(stop, e + _llround(float(e) * s.short_min_stop_pct / 100.0))
        stop = tick_round(stop)
        if stop <= e:
            stop = e + tick_round(px(0.01))
        risk = stop - e
        need = e - _llround(s.min_reward_risk * float(risk))
        tgt, frm = 0, ""
        for v, name in ((row.t1, "plan cover target 1"), (row.t2, "plan cover target 2"),
                        (px(d.prior_low), "prior session low"), (px(d.prior_close), "prior session close")):
            if 0 < v <= need and v > tgt:
                tgt, frm = v, name
        if tgt == 0:
            tgt, frm = e - px(s.target_atr_mult * d.atr), "ATR"
        cap = e - _llround(s.max_target_r * float(risk))
        if tgt < cap:
            tgt = cap
            frm += " (capped at max_target_r)"
        tgt = tick_round(tgt)
        if tgt <= 0:
            return False, "simple: own levels: no target over 0"
        p.stop, p.t1, p.t2 = stop, tgt, 0
        ctx.decide({"type": "levels", "symbol": row.symbol, "model": self.name(), "side": "short", "entry": e,
                    "stop": stop, "target": tgt, "target_from": frm, "atr": float(d.atr), "day_high": hi,
                    "plan_stop": row.stop, "plan_target": row.t1})
        return True, ""

    def shape(self, ctx, row, p):
        s = ctx.config().simple
        if s.short_levels == "own":
            ok, why = self.own_levels(ctx, row, p)
            if not ok:
                return False, why
        risk = p.stop - p.buy
        if p.buy <= 0 or p.stop <= 0 or risk <= 0:
            return False, "simple: no risk (the cover stop is not over the short entry)"
        if p.t1 <= 0 or p.t1 >= p.buy:
            return False, "simple: no cover target 1 under the short entry"
        rr = float(p.buy - p.t1) / float(risk)
        if rr + 1e-9 < s.min_reward_risk:
            return False, "simple: reward/risk %s under min_reward_risk %s" % (fmt2(rr), fmt2(s.min_reward_risk))
        if s.min_price > 0 and dollars(p.buy) + 1e-9 < s.min_price:
            return False, "simple: short entry under min_price " + fmt2(s.min_price)
        allowed, rg = _regime_filter(self, ctx, row, "short", s.short_regimes, s.regime_mode == "shadow")
        if not allowed and s.regime_mode != "shadow":
            return False, "simple: regime %s (shorts open only in the short_regimes)" % rg
        why = _cross_check(self, ctx, row)
        if why:
            return False, why
        last = min(p.t1, p.t2) if p.t2 > 0 else p.t1
        cap = p.buy - _llround(s.max_target_r * float(risk))
        fin = tick_round(max(last, cap))
        half = tick_round(p.buy - _llround(s.partial_r * float(risk)))
        if fin < half:
            p.t1, p.t2 = half, fin
        else:
            p.t1, p.t2 = fin, 0
        if s.short_low_price > 0 and dollars(p.buy) < s.short_low_price:
            p.size *= s.short_low_price_size
        p.source = "simple_rules"
        return True, ""

    def placed(self, ctx, row, p):
        if self.book is not None:
            self.book.add(cal.iso(ctx.day_date()), row.symbol, ctx.config().name)

    def status(self):
        return {"regime": _regime_status(self)}

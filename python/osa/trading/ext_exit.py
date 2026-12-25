# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The price of an exit sent outside the regular session (a marketable limit) and its re-price ladder. Pure.

A sale (a buy to cover is the mirror):
  reference  the last price
  anchor     max(reference, the prior regular-session close); the floor = anchor x (1 - band_pct %)
  suspect    a reference under the floor: the limit is held at the floor (sell by hand if the drop is real)
  target     the reference less slippage_pct %
  step k     target x (1 - ladder_pct[k] %), never under the floor (k = 0 is the first limit)
  final      after the last step: target - max(target x final_pct %, final_cents), at most the last step's price,
             never under the floor
No quote is ever asked (the twin makes no market-data call), so the bid / ask paths of the original are not here.
"""
import json
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core.types import Side, _llround, dollars, px, tick_round


def _scaled(p, f):
    return _llround(float(p) * f)


def _usd(p):
    return json.dumps(dollars(p))


@dataclass
class ExtExitPrice:
    buy: bool = False
    reference: int = 0
    prior: int = 0
    anchor: int = 0
    bound: int = 0
    suspect: bool = False
    note: str = ""

    def record(self):
        r = {"reference": self.reference, "anchor": self.anchor, ("ceiling" if self.buy else "floor"): self.bound,
             "suspect": self.suspect}
        if self.prior > 0:
            r["prior_close"] = self.prior
        if self.note:
            r["note"] = self.note
        return r


@dataclass
class ExtExitStep:
    limit: int = 0
    final: bool = False


def ext_exit_assess(side, reference, prior_close, s):
    p = ExtExitPrice()
    p.buy = side in (Side.Buy, Side.Cover)
    p.reference = reference if reference > 0 else 0
    p.prior = prior_close if prior_close > 0 else 0
    if not s.reprice:
        return p
    band = s.band_pct / 100.0
    if not p.buy:
        p.anchor = max(p.reference, p.prior)
        if p.anchor > 0:
            p.bound = tick_round(_scaled(p.anchor, 1.0 - band))
        if p.reference > 0 and p.bound > 0 and p.reference < p.bound:
            p.suspect = True
            pct = int(_llround(100.0 * (1.0 - p.reference / p.anchor)))
            p.note = ("the last %s is %d %% under %s: suspect, the floor %s stands (sell by hand if the drop is real)"
                      % (_usd(p.reference), pct, _usd(p.anchor), _usd(p.bound)))
    else:
        p.anchor = min(p.reference, p.prior) if p.reference > 0 and p.prior > 0 else max(p.reference, p.prior)
        if p.anchor > 0:
            p.bound = tick_round(_scaled(p.anchor, 1.0 + band))
        if p.reference > 0 and p.bound > 0 and p.reference > p.bound:
            p.suspect = True
            pct = int(_llround(100.0 * (p.reference / p.anchor - 1.0)))
            p.note = ("the last %s is %d %% over %s: suspect, the ceiling %s stands (cover by hand if the rise is real)"
                      % (_usd(p.reference), pct, _usd(p.anchor), _usd(p.bound)))
    return p


def ext_exit_step(p, step, s):
    """step 0 = the first limit; step >= len(ladder_pct) = the final one."""
    r = ExtExitStep()
    if p.reference <= 0:
        return r
    sgn = 1.0 if p.buy else -1.0
    target = _scaled(p.reference, 1.0 + sgn * s.slippage_pct / 100.0)
    if not s.reprice:
        r.limit = max(tick_round(target), 1)
        return r

    def clamp(x):
        if p.bound > 0:
            x = min(x, p.bound) if p.buy else max(x, p.bound)
        return max(tick_round(x), 1)

    lad = s.ladder_pct
    if step < len(lad):
        r.limit = clamp(_scaled(target, 1.0 + sgn * lad[step] / 100.0))
        return r
    last = lad[-1] if lad else 0.0
    off = max(_scaled(target, s.final_pct / 100.0), px(s.final_cents))
    if p.buy:
        fin = max(target + off, _scaled(target, 1.0 + last / 100.0))
    else:
        fin = min(target - off, _scaled(target, 1.0 - last / 100.0))
    r.limit = clamp(fin)
    r.final = True
    return r


def ext_exit_final_due(now, s):
    """The session's end less final_lead_sec is within one ladder_sec of now. The regular session: False."""
    ss = cal.session_at(now)
    if ss == cal.Session.Regular:
        return False
    if ss == cal.Session.Closed:
        return True
    e = cal.to_et(now)
    end = cal.from_et(e.date, cal.session_end_minute(e.date, ss))
    return now + s.ladder_sec >= end - s.final_lead_sec

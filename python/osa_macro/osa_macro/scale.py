# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The macro surprise / reaction scale: a step from -2 to +2, + = hot inflation / a hawkish Fed (risk-off for longs).

Measured, never forecast (the owner 11/05):

  data step      at the release, actual minus the consensus (cpi_step: core CPI MoM, percentage points;
                 fomc_step: the rate decision vs the market-implied expectation, basis points)
  reaction step  the market's own first move after the release time (reaction_step: SPY, QQQ, TLT, UUP over 15 min;
                 hot / hawkish = SPY and QQQ down, TLT down, the dollar up). Always available from our own bars.

The reading (Reading) is the data step when a consensus and an actual are recorded, else the reaction step, else a
manual step (osa_macro.sh set), with the basis and a confidence.
"""

from __future__ import annotations

import dataclasses
import math

STEPS = (-2, -1, 0, 1, 2)
LABELS = {
    'cpi': {2: 'very hot', 1: 'hot', 0: 'in line', -1: 'cool', -2: 'very cool'},
    'fomc': {2: 'very hawkish', 1: 'hawkish', 0: 'neutral', -1: 'dovish', -2: 'very dovish'},
}
# the names settings use (macro_step_size, macro_step_lift): one word per step and kind
NAMES = {
    'cpi': {2: 'very_hot', 1: 'hot', 0: 'in_line', -1: 'cool', -2: 'very_cool'},
    'fomc': {2: 'very_hawkish', 1: 'hawkish', 0: 'neutral', -1: 'dovish', -2: 'very_dovish'},
}
# the contract's long labels (events.json "label")
LONG_LABELS = {
    'cpi': {2: 'very hot inflation', 1: 'hot inflation', 0: 'inflation in line', -1: 'cool inflation',
            -2: 'very cool inflation'},
    'fomc': {2: 'very hawkish Fed', 1: 'hawkish Fed', 0: 'neutral Fed', -1: 'dovish Fed', -2: 'very dovish Fed'},
}
# the reaction's instruments and the sign a hot / hawkish surprise gives each (+1: it goes up)
REACTION_SIGNS = {'SPY': -1, 'QQQ': -1, 'TLT': -1, 'UUP': +1}
# a typical 15 minute move (percent) of each after a release, the unit of the reaction score: the 11/10 study
# (docs/automation/osa_macro.md, "Volatility"); a setting of the CLI, these are the defaults
REACTION_SCALE_PCT = {'SPY': 0.30, 'QQQ': 0.40, 'TLT': 0.25, 'UUP': 0.12}
REACTION_STEP1 = 1.0        # |score| at or over this: a +-1 reading
REACTION_STEP2 = 2.0        # ... this: +-2


def kind_family(kind: str) -> str:
    """'cpi' for the inflation and jobs releases (hot / cool), 'fomc' for the Fed (hawkish / dovish)."""
    return 'fomc' if str(kind).lower().startswith('fomc') else 'cpi'


def label_of(kind: str, step, long: bool = False) -> str:
    if step is None:
        return ''
    fam = kind_family(kind)
    return (LONG_LABELS if long else LABELS)[fam].get(int(step), '')


def name_of(kind: str, step) -> str:
    return '' if step is None else NAMES[kind_family(kind)].get(int(step), '')


def step_from_name(name: str):
    """'very_hot' / 'hawkish' / '+1' / '-2' / 'in line' -> the step, None when it is not one."""
    s = str(name).strip().lower()
    try:
        v = int(s)
        return v if v in STEPS else None
    except ValueError:
        pass
    n = s.replace(' ', '_').replace('-', '_')
    for fam in NAMES.values():
        for k, v in fam.items():
            if v == n:
                return k
    return None


def _clamp(v: int) -> int:
    return max(-2, min(2, v))


def cpi_step(actual, consensus, step1: float = 0.1, step2: float = 0.2):
    """Core CPI MoM: actual - consensus in percentage points (rounded to 0.01 first, so 0.3 - 0.2 is 0.1).
    >= step2 hot +2, >= step1 +1, <= -step2 -2, <= -step1 -1, else 0. None without both numbers."""
    a, c = _num(actual), _num(consensus)
    if a is None or c is None:
        return None
    d = round(a - c, 2)
    if d >= step2 - 1e-9:
        return 2
    if d >= step1 - 1e-9:
        return 1
    if d <= -step2 + 1e-9:
        return -2
    if d <= -step1 + 1e-9:
        return -1
    return 0


def fomc_step(decision_bp, expected_bp, step1: float = 5.0, step2: float = 15.0, tone=None):
    """The rate change decided (bp, + = hike) minus the market-implied expected change (bp: the odds-weighted move,
    e.g. 80 % cut 25 = -20). >= step2 +2 ... ; tone (-2..2, the statement / dots, when a source gives it) moves the
    step by one toward it when they disagree. None without both numbers (then tone alone, when given)."""
    d, e = _num(decision_bp), _num(expected_bp)
    t = _num(tone)
    if d is None or e is None:
        return _clamp(int(t)) if t is not None else None
    x = round(d - e, 2)
    s = 2 if x >= step2 else 1 if x >= step1 else -2 if x <= -step2 else -1 if x <= -step1 else 0
    if t is not None and int(t) != s:
        s += 1 if t > s else -1
    return _clamp(s)


def reaction_step(moves: dict, scale: dict | None = None, step1: float = REACTION_STEP1,
                  step2: float = REACTION_STEP2) -> tuple:
    """moves: {symbol: percent move over the window (15 min)}. (step, score, confidence): score = the mean of
    sign x move / typical move over the instruments with a move; confidence = the share of them agreeing with the
    score's sign (0 when the score is 0 or nothing moved). (None, None, 0) with no instrument."""
    scale = scale or REACTION_SCALE_PCT
    parts = []
    for sym, sign in REACTION_SIGNS.items():
        m = _num((moves or {}).get(sym))
        if m is None or not scale.get(sym):
            continue
        parts.append(sign * m / scale[sym])
    if not parts:
        return None, None, 0.0
    score = round(sum(parts) / len(parts), 3)
    a = abs(score)
    step = 0 if a < step1 else (2 if a >= step2 else 1)
    step = step if score >= 0 else -step
    agree = sum(1 for p in parts if p * score > 0) / len(parts) if score else 0.0
    return step, score, round(agree, 2)


@dataclasses.dataclass
class Reading:
    """One event's reading: step -2..2 (None: nothing known yet), its basis (consensus | reaction | manual | none),
    the confidence (0-1) and the numbers behind it."""
    event: str
    kind: str
    step: int | None = None
    basis: str = 'none'
    confidence: float = 0.0
    data_step: int | None = None
    reaction_step: int | None = None
    reaction_score: float | None = None

    @property
    def label(self) -> str:
        return label_of(self.kind, self.step)

    @property
    def name(self) -> str:
        return name_of(self.kind, self.step)

    def text(self) -> str:
        """'CPI hot (+1, consensus)' for a list column / a log line; '' with no step."""
        if self.step is None:
            return ''
        return f"{self.event} {self.label} ({self.step:+d}, {self.basis})"


def combine(event: str, kind: str, data_step=None, reaction=None, manual=None) -> Reading:
    """The reading: a manual step wins (the owner's override), then the data step (confidence 0.9, 1.0 when the reaction
    agrees in sign), then the reaction (its own confidence, at most 0.6)."""
    rs, score, conf = reaction if reaction else (None, None, 0.0)
    r = Reading(event=event, kind=kind, data_step=data_step, reaction_step=rs, reaction_score=score)
    if manual is not None:
        r.step, r.basis, r.confidence = int(manual), 'manual', 1.0
    elif data_step is not None:
        agree = rs is not None and (rs == 0 and data_step == 0 or rs * data_step > 0)
        r.step, r.basis, r.confidence = int(data_step), 'consensus', 1.0 if agree else 0.9
    elif rs is not None:
        r.step, r.basis, r.confidence = int(rs), 'reaction', round(min(0.6, conf * 0.6), 2)
    return r


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None

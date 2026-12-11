# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The forecast cone's entry check (docs/automation/osa_sip_cone.md, "The trader hook"; design rule 11/09: the cone in the
next day's trading).

Before an entry the trader reads the pick's cone from the current SIP run (sip_forecast_latest.json, written by
osa_sip_cone after the lists are published) and decides one of:

  skip     the cone says Sell 1 is out of reach: no entry (cone_mode on), see `decide`
  reduce   the plan odds are weak but not skip-weak: the size times cone_reduce_factor, or times
           cone_reduce_low_factor under cone_reduce_low_p_t1 (two tiers, both off by default)
  tighten  the top of the cone's calibrated band (cone_t1_band at cone_t1_horizon_min) is under the plan's Sell 1:
           Sell 1 moves down to that band, never under entry + cone_t1_min_r x risk (off by default)
  none     the cone does not object
  no_cone  no usable cone: missing file, another day or session, older than the current list, a baseline cone (no
           fitted model), or the pick not in it. No effect.

Hard bounds: the check may only skip an entry, make it smaller or move its Sell 1 lower (still over the entry plus
the minimum). It never adds size, never raises a target, never moves a stop or a buy limit, and never makes an
entry. cone_mode 'shadow' logs the same decision and changes nothing. Any error is no_cone.

Every decision carries an `action` for the ledger: skip | reduce | tighten | reduce+tighten | none | no_cone |
shadow_band_above_t1 (cone_band_above_t1_r > 0: the band's q90 sits that many R over Sell 1, money the plan may leave
on the table; a log line only, nothing changes).
"""
from __future__ import annotations

import dataclasses
import datetime
import json
import math
from pathlib import Path

MODES = ('off', 'shadow', 'on')
RULES = ('both', 'odds', 'band', 'either')
BANDS = ('off', 'q75', 'q80', 'q90')
SKIP, REDUCE, TIGHTEN, NONE, NO_CONE = 'skip', 'reduce', 'tighten', 'none', 'no_cone'
SHADOW_BAND = 'shadow_band_above_t1'
# q80 from the calibrated q75 / q90 (normal quantiles: z .80 = 0.8416, z .75 = 0.6745, z .90 = 1.2816)
_Q80_W = (0.8416 - 0.6745) / (1.2816 - 0.6745)
LATEST = 'sip_forecast_latest.json'


@dataclasses.dataclass
class ConeDecision:
    decision: str
    reason: str
    size_factor: float = 1.0                # 1.0 except for reduce (always 0 < f < 1 there)
    numbers: dict = dataclasses.field(default_factory=dict)
    stamp: str = ''
    new_t1: float | None = None             # tighten: the lower Sell 1 (entry + min <= new_t1 < T1), else None
    band_above_t1: bool = False             # the shadow 'money left on the table' sign (a log only)

    @property
    def action(self) -> str:
        if self.decision in (SKIP, NO_CONE):
            return self.decision
        parts = (['reduce'] if self.decision == REDUCE and self.size_factor < 1 else []) + \
            (['tighten'] if self.new_t1 is not None else [])
        if parts:
            return '+'.join(parts)
        return SHADOW_BAND if self.band_above_t1 else NONE

    def record(self, ticker: str, mode: str) -> dict:
        out = {'ticker': ticker, 'decision': self.decision, 'action': self.action, 'mode': mode,
               'reason': self.reason, 'stamp': self.stamp, **self.numbers, 'size_factor': self.size_factor}
        if self.new_t1 is not None:
            out['new_t1'] = self.new_t1
        if self.band_above_t1:
            out['band_above_t1'] = True
        if mode != 'on' and self.decision in (SKIP, REDUCE, TIGHTEN):
            out['effect'] = 'none (shadow)'
        return out


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def cone_path(reports_dir) -> Path:
    """The latest cone beside a list folder (<internal>/screeners/sip/reports/forecast/sip_forecast_latest.json)."""
    return Path(reports_dir) / 'forecast' / LATEST


def read_doc(path) -> dict | None:
    """The cone document, with its file's mtime as '_mtime'; None when missing or unreadable."""
    try:
        p = Path(path)
        doc = json.loads(p.read_text(encoding='utf-8'))
        if not isinstance(doc, dict):
            return None
        doc['_mtime'] = p.stat().st_mtime
        return doc
    except (OSError, ValueError):
        return None


def stamp_time(stamp: str):
    try:
        return datetime.datetime.strptime(str(stamp)[:15], '%Y%m%d_%H%M%S')
    except ValueError:
        return None


def _stale(doc: dict, day: str, phase: str, now: datetime.datetime, plan_mtime, max_age_min: float) -> str:
    if not doc:
        return 'no cone file'
    if str(doc.get('day') or '') != str(day):
        return f"cone is for {doc.get('day')}, not {day}"
    if phase and str(doc.get('phase') or '') != phase:
        return f"cone is for the {doc.get('phase')} session, not {phase}"
    if doc.get('baseline'):
        return 'baseline cone (no fitted model)'
    st = stamp_time(doc.get('stamp', ''))
    if st is None:
        return 'cone without a stamp'
    naive = now.replace(tzinfo=None) if now.tzinfo else now
    age = (naive - st).total_seconds() / 60.0
    if age < -1:
        return f"cone stamp {doc.get('stamp')} is after now"
    if max_age_min > 0 and age > max_age_min:
        return f"cone {doc.get('stamp')} is {age:.0f} min old (over {max_age_min:g})"
    mt = doc.get('_mtime')
    if plan_mtime is not None and mt is not None and mt + 1.0 < plan_mtime:
        return f"cone {doc.get('stamp')} is older than the current list"
    return ''


def _pick(doc: dict, ticker: str):
    t = str(ticker).upper()
    for p in doc.get('picks') or []:
        if str(p.get('ticker', '')).upper() == t:
            return p
    return None


def _horizon(pick: dict, want: int):
    """(minutes, node) of the longest uncut horizon at or under `want` (the cone is cut at the session's end)."""
    best = None
    for k, node in (pick.get('horizons') or {}).items():
        try:
            h = int(k)
        except ValueError:
            continue
        if h <= want and isinstance(node, dict) and not node.get('cut', True) and _num(node.get('q90')) is not None:
            if best is None or h > best[0]:
                best = (h, node)
    return best or (None, None)


def _band_top(node, band: str):
    """The calibrated band top of one horizon node: q75, q90 or q80 (between them, normal quantiles)."""
    if not node:
        return None
    q75, q90 = _num(node.get('q75')), _num(node.get('q90'))
    if band == 'q90':
        return q90
    if band == 'q75':
        return q75
    if band == 'q80' and q75 is not None and q90 is not None:
        return q75 + _Q80_W * (q90 - q75)
    return None


def _up_tick(price: float) -> float:
    """The price rounded UP to the broker's tick (4 decimals under $1, 2 from $1), so a floor stays a floor."""
    step = 0.0001 if price < 1 else 0.01
    return round(math.ceil(round(price / step, 6)) * step, 4 if price < 1 else 2)


def _tighten(pick, entry: float, risk: float, t1: float, settings, row: dict):
    """(new T1 or None, numbers): Sell 1 down to the calibrated band top when that is under T1, never under
    entry + cone_t1_min_r x risk (and never at or under the entry), never higher than T1."""
    band = getattr(settings, 'cone_t1_band', 'off')
    if band not in BANDS or band == 'off':
        return None, {}
    if str(row.get('Exit_Plan') or '') == 'runner':     # an explosive runner: no Target 1 sale, nothing to move
        return None, {}
    h, node = _horizon(pick, int(getattr(settings, 'cone_t1_horizon_min', 30) or 30))
    top = _band_top(node, band)
    nums = {'t1_band': band, 't1_band_horizon': h, 't1_band_top': None if top is None else round(top, 4)}
    if top is None or top >= t1:
        return None, nums
    floor = entry + max(0.0, float(getattr(settings, 'cone_t1_min_r', 0.25) or 0)) * risk
    new = _up_tick(max(top, floor))
    if not entry < new < t1:                            # the bound: only lower, still over the entry
        return None, nums
    nums['t1_floor'] = round(floor, 4)
    return new, nums


def _close(a, b, tol_pct: float) -> bool:
    return a is not None and b is not None and b > 0 and abs(a - b) / b * 100.0 <= tol_pct


def decide(doc: dict | None, ticker: str, row: dict, entry, settings, now: datetime.datetime, day: str,
           phase: str, plan_mtime=None) -> ConeDecision:
    """The cone's decision for one entry (pure: reads nothing, changes nothing).

    entry: the buy price (the lowest buy limit, else Buy_Start). The row's own Stop_Exit and Sell_Target_1 are the
    plan the trade would carry. Two weak signs, each from a calibrated piece of the cone:

      odds  P(Sell 1 before the stop) under min(cone_skip_p_t1, break-even), break-even = (entry - stop) /
            (T1 - stop), the win rate a T1-or-stop trade needs. Only when the cone's own T1 / stop are the row's
            (within cone_level_tolerance_pct): the odds were fit for those levels.
      band  at the horizon (cone_horizon_min, the longest uncut one at or under it) the top of the calibrated
            10-90% band (q90) is under T1 and its upside from the entry is smaller than the stop distance.

    cone_skip_rule both (the default) skips only when both are weak; odds / band use that one; either, any.
    reduce: not a skip, the odds under cone_reduce_p_t1 and cone_reduce_factor < 1; a second, lower tier: the
    odds under cone_reduce_low_p_t1 and cone_reduce_low_factor < 1 (the smaller factor wins). Only with the odds
    of the row's own levels (levels_match).
    tighten (cone_t1_band q75 / q80 / q90, not a skip): the band top at cone_t1_horizon_min under T1 = Sell 1 down
    to it, floored at entry + cone_t1_min_r x risk; never higher, never at or under the entry, the stop untouched.
    shadow sign (cone_band_above_t1_r > 0): the q90 at cone_t1_horizon_min over T1 + that many R, logged only."""
    mode = getattr(settings, 'cone_mode', 'off')
    if mode not in ('shadow', 'on'):
        return ConeDecision(NO_CONE, 'cone_mode off')
    why = _stale(doc, day, phase, now, plan_mtime, float(getattr(settings, 'cone_max_age_min', 15) or 0))
    if why:
        return ConeDecision(NO_CONE, why, stamp=str((doc or {}).get('stamp', '')))
    stamp = str(doc.get('stamp', ''))
    pick = _pick(doc, ticker)
    if pick is None:
        return ConeDecision(NO_CONE, 'pick not in the cone', stamp=stamp)
    if pick.get('baseline'):
        return ConeDecision(NO_CONE, 'baseline cone for this pick', stamp=stamp)
    # the cone's origin bar must be recent: a pick whose bars stopped hours ago gives a cone from an old price
    # (PROD 11/20); cone_max_origin_age_min, default 60, 0 = no limit
    max_min = float(getattr(settings, 'cone_max_origin_age_min', 60) or 0)
    ot = str(pick.get('origin_time') or '')
    nows = now.strftime('%Y-%m-%d %H:%M') if isinstance(now, datetime.datetime) else str(now or '')
    if max_min > 0 and len(ot) >= 16 and len(nows) >= 16 and ot[:10] == nows[:10]:
        try:
            om = int(ot[11:13]) * 60 + int(ot[14:16])
            nm = int(nows[11:13]) * 60 + int(nows[14:16])
        except ValueError:
            om = nm = 0
        if nm - om > max_min:
            return ConeDecision(NO_CONE, f"the cone's origin bar ({ot[11:16]}) is over {max_min:.0f} min old",
                                stamp=stamp)
    stop, t1 = _num(row.get('Stop_Exit')), _num(row.get('Sell_Target_1'))
    entry = _num(entry) or _num(row.get('Buy_Start'))
    if not (stop and t1 and entry) or not (t1 > entry > stop):
        return ConeDecision(NO_CONE, 'no long plan levels (stop < entry < T1)', stamp=stamp)
    risk, reward = entry - stop, t1 - entry
    breakeven = risk / (t1 - stop)
    lv = pick.get('levels') or {}
    tol = float(getattr(settings, 'cone_level_tolerance_pct', 2.0) or 0)
    p_t1 = _num(pick.get('p_t1_first'))
    same = _close(_num(lv.get('t1')), t1, tol) and _close(_num(lv.get('stop')), stop, tol)
    h, node = _horizon(pick, int(getattr(settings, 'cone_horizon_min', 30) or 30))
    q50, q90 = (_num(node.get('q50')), _num(node.get('q90'))) if node else (None, None)
    nums = {'entry': round(entry, 4), 'stop': stop, 't1': t1, 'breakeven': round(breakeven, 3),
            'p_t1_first': None if p_t1 is None else round(p_t1, 3), 'levels_match': same,
            'origin_price': _num(pick.get('origin_price')), 'origin_time': pick.get('origin_time'),
            'horizon_min': h, 'q50': None if q50 is None else round(q50, 4),
            'q90': None if q90 is None else round(q90, 4)}
    floor = min(float(getattr(settings, 'cone_skip_p_t1', 0.20)), breakeven)
    odds = None if (p_t1 is None or not same) else p_t1 < floor
    band = None if q90 is None else (q90 < t1 and (q90 - entry) < risk)
    rule = getattr(settings, 'cone_skip_rule', 'both')
    sign = {'both': (odds is True and band is True), 'odds': odds is True, 'band': band is True,
            'either': (odds is True or band is True)}.get(rule, False)
    parts = []
    if odds is not None:
        parts.append(f"P(Sell 1 first) {p_t1:.2f} {'<' if odds else '>='} {floor:.2f}")
    else:
        parts.append('no plan odds' + ('' if p_t1 is None else ' (levels changed)'))
    if band is not None:
        parts.append(f"{h} min 90th pct {q90:.4g} {'under' if q90 < t1 else 'reaches'} T1 {t1:.4g}, upside "
                     f"{q90 - entry:+.4g} vs risk {risk:.4g}")
    else:
        parts.append('no band horizon')
    text = '; '.join(parts)
    if sign:
        return ConeDecision(SKIP, f"cone ({rule}): {text}", numbers=nums, stamp=stamp)
    factor, notes = 1.0, []
    if p_t1 is not None and same:
        for pk, fk in (('cone_reduce_p_t1', 'cone_reduce_factor'), ('cone_reduce_low_p_t1', 'cone_reduce_low_factor')):
            f, lim = float(getattr(settings, fk, 1.0)), float(getattr(settings, pk, 0.0))
            if 0 < f < 1 and p_t1 < lim and f < factor:
                factor = f
                notes = [f"P(Sell 1 first) {p_t1:.2f} < {lim:.2f}: size x {f:g}"]
    new_t1, tn = _tighten(pick, entry, risk, t1, settings, row)
    nums.update(tn)
    if new_t1 is not None:
        notes.append(f"{tn['t1_band_horizon']} min {tn['t1_band']} {tn['t1_band_top']:.4g} under T1 {t1:.4g}: "
                     f"Sell 1 {t1:.4g} -> {new_t1:.4g}")
    above_r = float(getattr(settings, 'cone_band_above_t1_r', 0.0) or 0)
    shadow_band = False
    if above_r > 0:
        _, sn = _horizon(pick, int(getattr(settings, 'cone_t1_horizon_min', 30) or 30))
        top90 = _band_top(sn, 'q90')
        if top90 is not None and top90 > t1 + above_r * risk:
            shadow_band = True
            nums['q90_over_t1_r'] = round((top90 - t1) / risk, 2)
            notes.append(f"q90 {top90:.4g} is {(top90 - t1) / risk:.1f}R over T1 {t1:.4g} (shadow, no action)")
    decision = REDUCE if factor < 1 else (TIGHTEN if new_t1 is not None else NONE)
    return ConeDecision(decision, f"cone: {'; '.join(notes) or text}", size_factor=factor, numbers=nums,
                        stamp=stamp, new_t1=new_t1, band_above_t1=shadow_band)


def apply(decision: ConeDecision, intents: list, mode: str) -> tuple[list, str]:
    """(intents, refusal reason) after the decision. Only 'on' changes anything: skip refuses, reduce scales each
    quantity down (int(q * f), never up, the prices and stops untouched); a leg rounded to 0 is dropped."""
    if mode != 'on' or decision.decision not in (SKIP, REDUCE):
        return intents, ''
    if decision.decision == SKIP:
        return intents, decision.reason
    f = min(1.0, max(0.0, decision.size_factor))
    out = []
    for i in intents:
        q = int(i.quantity * f)
        if 0 < q <= i.quantity:
            out.append(dataclasses.replace(i, quantity=q))
    return (out, '') if out else (intents, decision.reason + ' (rounds to 0 shares)')


def apply_row(decision: ConeDecision, row: dict, entry, mode: str) -> dict:
    """The plan row after the decision: only 'on' with a new_t1 changes anything, and only Sell_Target_1, only
    lower and only while it stays over the entry. The stop, the buy and every other level are the row's own."""
    if mode != 'on' or decision.decision in (SKIP, NO_CONE) or decision.new_t1 is None:
        return row
    t1, new, entry = _num(row.get('Sell_Target_1')), _num(decision.new_t1), _num(entry) or _num(row.get('Buy_Start'))
    if t1 is None or new is None or entry is None or not entry < new < t1:
        return row
    return {**row, 'Sell_Target_1': new}


def validate(settings, where='') -> str:
    """'' or what is wrong with the cone settings."""
    if settings.cone_mode not in MODES:
        return f"{where}cone_mode must be off, shadow or on"
    if settings.cone_skip_rule not in RULES:
        return f"{where}cone_skip_rule must be both, odds, band or either"
    if getattr(settings, 'cone_t1_band', 'off') not in BANDS:
        return f"{where}cone_t1_band must be off, q75, q80 or q90"
    for k, lo, hi in (('cone_skip_p_t1', 0.0, 1.0), ('cone_reduce_p_t1', 0.0, 1.0), ('cone_reduce_factor', 0.0, 1.0),
                      ('cone_reduce_low_p_t1', 0.0, 1.0), ('cone_reduce_low_factor', 0.0, 1.0),
                      ('cone_t1_min_r', 0.0, 10.0), ('cone_band_above_t1_r', 0.0, 10.0)):
        v = getattr(settings, k)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not lo <= v <= hi:
            return f"{where}{k} must be a number from {lo:g} to {hi:g}"
    for k in ('cone_horizon_min', 'cone_t1_horizon_min', 'cone_max_age_min', 'cone_max_origin_age_min',
              'cone_level_tolerance_pct'):
        v = getattr(settings, k)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
            return f"{where}{k} must be a number, 0 or more"
    return ''


__all__ = ['ConeDecision', 'decide', 'apply', 'apply_row', 'read_doc', 'cone_path', 'validate', 'MODES', 'RULES',
           'BANDS', 'SKIP', 'REDUCE', 'TIGHTEN', 'NONE', 'NO_CONE', 'SHADOW_BAND']

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Applying the regression corrections: in every SIP run (sip_row, on each pick after its score and levels)
and every SIP trader cycle (TraderCorrections, on the entries). Fully automatic: whatever the newest
valid corrections file says is applied; a missing, stale or invalid file applies nothing. Each use is
logged (SIP run log, trader ledger), and every pick carries its Regression_Adj and Regression_Note.

Switch: OSA_REGRESSION=off in the environment turns every correction off (an emergency stop that needs
no file change); the models keep fitting and reporting.
"""

from __future__ import annotations

import dataclasses
import logging
import math
import os

from . import store
from . import human
from .sip_model import CAPS as SIP_CAPS, FEATURES

log = logging.getLogger('osa_sip.regression')


def enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return env.get('OSA_REGRESSION', '').strip().lower() not in ('off', '0', 'no', 'false')


# ---- SIP ----

def sip_corrections(data_dir, now=None, env=None) -> dict:
    """The SIP corrections to apply this run, or {} (logged either way)."""
    if not enabled(env):
        log.info("regression corrections: off (OSA_REGRESSION)")
        return {}
    doc, why, override = human.read('sip', data_dir, now)
    if why:
        log.info("regression corrections: none (%s)", why)
        return {}
    note = override.note()
    log.info("regression corrections: SIP fit of %s (%s)%s", doc.get('generated'), doc.get('host'),
             f"; {note}" if note else '')
    doc = human.scale_sip(doc, override)
    if note:
        doc['human'] = note
    return doc


def _r(x: float) -> float:
    return round(x, 4) if x < 1 else round(x, 2)


def feature_points(row: dict, phase_fit: dict) -> float:
    feats = phase_fit.get('features') or {}
    if not feats or not phase_fit.get('features_active'):
        return 0.0
    total = 0.0
    readers = dict(FEATURES)
    warnings = row.get('Warnings')
    count = len(warnings) if isinstance(warnings, list) else len([w for w in str(warnings or '').split(';') if w.strip()])
    row = {**row, 'Warning_Count': count}
    for name, f in feats.items():
        read = readers.get(name)
        sd = f.get('sd') or 0
        if read is None or sd <= 0:
            continue
        try:
            v = read(row)
        except Exception:   # noqa: BLE001 - a feature that can't be read adds nothing
            v = None
        if v is None:
            continue
        z = store.clamp((v - f['mean']) / sd, -3.0, 3.0)
        total += store.clamp(f['points_per_sd'] * z, -SIP_CAPS['feature_each'], SIP_CAPS['feature_each'])
    return store.clamp(total, -SIP_CAPS['feature_total'], SIP_CAPS['feature_total'])


def capped_factor(value, caps: dict, key: str) -> float:
    """A level factor inside its sip_caps range (the doc's 'sip_caps', else the code's CAPS): the fit's writer clamps,
    a hand-edited frozen.json did not (PROD sip_run_regress.h, review 11/20). Missing / 0 -> 1.0, NaN -> 1.0."""
    v = store.num(value) if value else None
    if v is None or v != v:
        return 1.0
    lo, hi = SIP_CAPS[key]
    c = caps.get(key) if isinstance(caps, dict) else None
    if isinstance(c, (list, tuple)) and len(c) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                                                           for x in c):
        lo, hi = float(c[0]), float(c[1])
    return store.clamp(v, lo, hi)


def sip_row(row: dict, doc: dict, phase: str) -> dict:
    """Correct one pick in place (score and levels) and return it. phase: regular, pre or post."""
    fit = ((doc or {}).get('phases') or {}).get(phase) or {}
    if not fit or not row.get('Buy_Start'):
        return row
    notes = []
    score_key = 'Day_Trade_Score' if phase == 'regular' else 'Session_Score'
    raw = store.num(row.get(score_key))
    if raw is not None:
        adj = store.clamp((fit.get('score_offset') or 0.0) + (feature_points(row, fit) if phase == 'regular' else 0.0),
                          -SIP_CAPS['total'], SIP_CAPS['total_up'])
        if abs(adj) >= 0.05:
            new = round(store.clamp(raw + adj, 0.0, 100.0), 1)
            row[score_key] = new
            if phase != 'regular':
                row['Day_Trade_Score'] = new
            notes.append(f"score {adj:+.1f}")
        row['Regression_Adj'] = round(adj, 1)
    caps = (doc or {}).get('sip_caps') or {}
    dip = capped_factor(fit.get('dip_factor'), caps, 'dip')
    tgt = capped_factor(fit.get('target_factor'), caps, 'target')
    stp = capped_factor(fit.get('stop_factor'), caps, 'stop')
    if max(abs(dip - 1), abs(tgt - 1), abs(stp - 1)) >= 0.005:
        _levels(row, dip, tgt, stp, notes)
    if notes:
        row['Regression_Note'] = f"regression ({phase}): " + ', '.join(notes)
    return row


def _levels(row: dict, dip: float, tgt: float, stp: float, notes: list) -> None:
    ref, buy = store.num(row.get('Reference_Price')), store.num(row.get('Buy_Start'))
    add, stop = store.num(row.get('Add_Price')), store.num(row.get('Stop_Exit'))
    targets = [store.num(row.get(f'Sell_Target_{i}')) for i in range(1, 5)]
    if not buy or stop is None or add is None or stop >= buy or any(t is None for t in targets):
        return
    new_buy = ref - (ref - buy) * dip if ref and ref > buy else buy
    new_add = new_buy - (buy - add) * stp
    new_stop = new_buy - (buy - stop) * stp
    if new_stop <= 0 or new_add <= new_stop:
        return
    new_t, prev = [], new_buy
    for t in targets:
        nt = max(new_buy + (t - buy) * tgt, prev * 1.001)
        new_t.append(nt)
        prev = nt
    avg = (new_buy + new_add) / 2
    row.update({'Buy_Start': _r(new_buy), 'Add_Price': _r(new_add), 'Stop_Exit': _r(max(new_stop, 0.01)),
                'Average_Entry': _r(avg), **{f'Sell_Target_{i + 1}': _r(t) for i, t in enumerate(new_t)},
                'Gain_To_Peak_Pct': round(new_t[3] / new_buy - 1, 4),
                'Gain_To_T2_From_Average_Pct': round(new_t[1] / avg - 1, 4),
                'Risk_From_Average_Pct': round(1 - new_stop / avg, 4),
                'Reward_Risk': round((new_t[1] - avg) / (avg - new_stop), 2) if avg > new_stop else math.nan})
    for name, f in (('buy', dip), ('targets', tgt), ('stop', stp)):
        if abs(f - 1) >= 0.005:
            notes.append(f"{name} x{f:.2f}")


# ---- SIP trader ----

@dataclasses.dataclass
class PhaseCorrection:
    entry_offset_pct: float = 0.0   # buy limits this % higher (toward the market), never above the last price
    size_factor: float = 1.0        # position cost and risk x this (never above 1)
    floor_raise: float = 0.0        # the session's score floor + this (never lowered)


@dataclasses.dataclass
class TraderCorrections:
    phases: dict = dataclasses.field(default_factory=dict)
    source: str = ''                # 'paper fit of 2026-10-29T16:40:00 (primary-host)', or why none

    def phase(self, phase: str | None) -> PhaseCorrection:
        return self.phases.get(phase or 'regular') or PhaseCorrection()

    def settings_for(self, settings, phase: str | None):
        """The trade settings with this session's score floor raise (the size factor is applied by the
        trader after the goal based risk sets the risk per trade)."""
        c = self.phase(phase)
        if c.floor_raise <= 0:
            return settings
        key = 'ext_min_session_score' if phase in ('pre', 'post') else 'min_day_trade_score'
        return dataclasses.replace(settings, **{key: getattr(settings, key) + c.floor_raise})

    def entry_price(self, price: float, last: float | None, phase: str | None) -> float:
        off = self.phase(phase).entry_offset_pct
        if off <= 0 or not price:
            return price
        new = price * (1 + off / 100)
        if last:
            new = min(new, last)
        new = max(new, price)
        return round(new, 4) if new < 1 else round(new, 2)

    def summary(self) -> dict:
        return {p: dataclasses.asdict(c) for p, c in self.phases.items()}

    @property
    def active(self) -> bool:
        return any(c != PhaseCorrection() for c in self.phases.values())


TRADER_CAPS = {'entry_offset_pct': (0.0, 0.5), 'size_factor': (0.5, 1.0), 'floor_raise': (0.0, 10.0)}
# What a mode without enough results of its own may take from another mode's fit: only what makes it
# more careful (a higher floor, a smaller size), never a price change
RISK_REDUCING = ('size_factor', 'floor_raise')


def _phase_from(d: dict, keys=None) -> PhaseCorrection:
    keys = keys or tuple(TRADER_CAPS)
    vals = {}
    for k in keys:
        v = store.num((d or {}).get(k))
        if v is not None:
            vals[k] = store.clamp(v, *TRADER_CAPS[k])
    return PhaseCorrection(**vals)


def trader_corrections(data_dir, mode: str, api: str = 'webull', now=None, env=None) -> TraderCorrections:
    """The corrections for this account mode and broker API. live_preview reads live's. A mode whose own
    fit is not active yet (too few trades) takes only the risk-reducing parts of the paper fit."""
    if not enabled(env):
        return TraderCorrections(source='off (OSA_REGRESSION)')
    doc, why, override = human.read('sip_trader', data_dir, now)
    if why:
        return TraderCorrections(source=f'none ({why})')
    out = _trader_fit(doc, mode, api)
    note = override.note()
    if note:
        for p in override.phases_off:
            out.phases.pop(p, None)
        s = override.strength
        if s < 1:
            out.phases = {p: PhaseCorrection(entry_offset_pct=c.entry_offset_pct * s,
                                             size_factor=1 - (1 - c.size_factor) * s, floor_raise=c.floor_raise * s)
                          for p, c in out.phases.items()}
        out.source += f"; {note}"
    return out


def _trader_fit(doc: dict, mode: str, api: str) -> TraderCorrections:
    base = 'live' if mode == 'live_preview' else mode
    fits = ((doc.get('apis') or {}).get(api) or {})
    own = fits.get(base) or {}
    out = TraderCorrections(source=f"{base} fit of {doc.get('generated')} ({doc.get('host')})")
    if own.get('active'):
        out.phases = {p: _phase_from(c) for p, c in (own.get('phases') or {}).items()}
    elif base != 'paper' and (fits.get('paper') or {}).get('active'):
        out.phases = {p: _phase_from(c, RISK_REDUCING) for p, c in (fits['paper'].get('phases') or {}).items()}
        out.source = f"paper fit of {doc.get('generated')} ({doc.get('host')}), risk-reducing parts only"
    else:
        out.source = f"{base}: not enough trades yet (fit of {doc.get('generated')})"
    return out

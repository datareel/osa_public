# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Human error correction for the regression models: the owner's overrides of what the corrections do,
set from the monitor while watching the day (cpp/osa_trader_flow's regression panel), one file a model:

    $OSA_DATA/db/regression/<model>/human.json         model: sip or sip_trader (else the old
                                                        var/osa_regression/<model>/human.json)
    {"apply": true,                 false: this model's corrections are not applied (the model keeps fitting)
     "phases_off": ["pre"],         sessions whose corrections are not applied
     "strength": 0.5,               0-1: every correction this fraction of its size (1 = as fitted)
     "freeze": true,                apply the frozen fit (frozen.json) instead of newer fits
     "reason": "...", "updated": "...", "by": "osa_monitor"}
    $OSA_DATA/db/regression/<model>/frozen.json        the fit the monitor froze (a copy of corrections.json)

Every override only makes the corrections smaller or older, never larger: the caps of the fits stay.
A missing or unreadable file changes nothing. The applied override is named in the corrections source
the SIP run log and the trader ledger record, so the reports show what the owner did.
"""

from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass, field

from . import store

log = logging.getLogger('osa_sip.regression')


@dataclass
class Override:
    apply: bool = True
    phases_off: list = field(default_factory=list)
    strength: float = 1.0
    freeze: bool = False
    reason: str = ''
    present: bool = False

    def note(self) -> str:
        """What the override does, for the corrections source ('' when it does nothing)."""
        parts = []
        if not self.apply:
            parts.append('off')
        else:
            if self.freeze:
                parts.append('frozen fit')
            if self.strength < 1:
                parts.append(f"strength {self.strength:.2f}")
            if self.phases_off:
                parts.append('off in ' + ', '.join(self.phases_off))
        if not parts:
            return ''
        return 'human: ' + ', '.join(parts) + (f" ({self.reason})" if self.reason else '')


def load(model: str, data_dir=None) -> Override:
    path = store.override_file(model, 'human.json', data_dir)
    if not path.exists():
        return Override()
    try:
        d = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        log.warning("regression human overrides %s unreadable (%s): none applied", path, error)
        return Override()
    if not isinstance(d, dict):
        return Override()
    strength = store.num(d.get('strength'))
    return Override(apply=d.get('apply') is not False,
                    phases_off=[p for p in (d.get('phases_off') or []) if p in store.PHASES],
                    strength=1.0 if strength is None else store.clamp(strength, 0.0, 1.0),
                    freeze=d.get('freeze') is True, reason=str(d.get('reason') or ''), present=True)


def read(model: str, data_dir=None, now=None) -> tuple[dict, str, Override]:
    """(corrections, why none, override): store.read, or the frozen fit when frozen, then off / phases off."""
    o = load(model, data_dir)
    if not o.apply:
        return {}, o.note(), o
    if o.freeze:
        frozen = store.override_file(model, 'frozen.json', data_dir)
        doc, why = store.read_path(frozen, model, now)
        if why:
            why = f"frozen fit: {why}"
    else:
        doc, why = store.read(model, data_dir, now)
    if why:
        return {}, why, o
    return doc, '', o


def scale_sip(doc: dict, o: Override) -> dict:
    """The SIP corrections with the override: sessions off removed, every fit scaled by the strength."""
    if not o.present or (o.strength >= 1 and not o.phases_off):
        return doc
    out = copy.deepcopy(doc)
    phases = out.get('phases') or {}
    for p in o.phases_off:
        phases.pop(p, None)
    s = o.strength
    if s < 1:
        for fit in phases.values():
            if not isinstance(fit, dict):
                continue
            if store.num(fit.get('score_offset')) is not None:
                fit['score_offset'] = fit['score_offset'] * s
            for k in ('dip_factor', 'target_factor', 'stop_factor'):
                f = store.num(fit.get(k))
                if f is not None:
                    fit[k] = 1 + (f - 1) * s
            for feat in (fit.get('features') or {}).values():
                if isinstance(feat, dict) and store.num(feat.get('points_per_sd')) is not None:
                    feat['points_per_sd'] = feat['points_per_sd'] * s
    out['phases'] = phases
    return out

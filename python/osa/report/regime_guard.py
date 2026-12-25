# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""regime_guard: every core declares the market it is built for in core.json ("regime": bull | bear | neutral |
any). The production core is held to it: when the day's regime does not match it opens no new entries; positions it
holds are managed to their exits. A dev core trades in every regime: its guard is a shadow record unless core.json
says regime_filter enforce. An unknown regime never holds entries back (a missing input is not a refusal)."""
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.cores.regime import Regime, market_regime
from osa.report.gate import NONE, ENFORCE, auto_pause_mode
from osa.trading.session import EntryGuard


def regime_matches(cfg, current):
    """(matches, why)"""
    cur = current.label
    if cfg.regime == "any":
        return True, cfg.name + " declares regime any (trades in every regime)"
    if cur == "unknown":
        return True, ("the regime is unknown (" + (current.why or "no regime") +
                      "): not enforced (a missing input is not a refusal)")
    if cfg.regime == cur:
        return True, cfg.name + " declares " + cfg.regime + " and the market is " + cur
    return False, (cfg.name + " declares " + cfg.regime + " but the market is " + cur +
                   ("" if not current.why else " (" + current.why + ")"))


def entry_guards_for(cfg, production, current, gate, pause=None):
    g = []
    match, why = regime_matches(cfg, current)
    if production:
        if not match:   # A285: a warning (shadow) unless prod_regime_filter is enforce
            enf = getattr(cfg, "prod_regime_filter", "shadow") == "enforce"
            g.append(EntryGuard("prod_regime_guard", enf, why + (": the PROD core opens no new entries" if enf else
                                                                  ": a warning only (prod_regime_filter shadow)")))
        pm, pw = auto_pause_mode(cfg, True, gate, pause)
        if pm != NONE:
            g.append(EntryGuard("auto_pause", pm == ENFORCE, pw))
    elif not match:
        g.append(EntryGuard("regime_guard", cfg.regime_filter == "enforce", why))
    return g


def read_regime(osa_data, prod_data, day):
    """The day's regime without writing anything: <prod_data>/regime/<day>.json when there, else computed"""
    d = cal.parse_date(day)
    if d is None:
        return Regime()
    if prod_data:
        j, _ = json_io.read_json(os.path.join(prod_data, "regime", day + ".json"))
        if isinstance(j, dict) and j.get("schema", "") == "regime/1":
            return Regime.from_json(j)
    return market_regime(osa_data, "", d)

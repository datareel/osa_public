# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""gate: weekly scoring's alerts, the go-live gate and the production core's auto pause.

Alerts from a core's scorecard on the report day (each key names its day or week, so raising it again is a no-op):
  red_day:<core>:<day>        the day finished red (info)
  red_days_3:<core>:<day>     the 3rd or more red day in a row (warn)
  red_week:<core>:<monday>    the report day completes a red week (warn)
  review_core:<core>:<monday> the 2nd or more red week in a row: the core fails the go-live gate (error)
Only the production core's alerts go to the alert path; a dev core's alerts are report lines only.

The gate file, one per core: <prod_data>/cores/<core>/var/gate.json (schema "gate/1"): fail with 2 or more complete red
weeks in a row, no_data with no traded day yet, pass otherwise."""
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import jvalue
from osa.report.scorecard import fmt_dollars, week_last_trading_day, week_of
from osa.trading import audit_hooks

GATE_FAIL_RED_WEEKS = 2


class ScoreAlert:
    def __init__(self, core, key, level, text, push):
        self.core, self.key, self.level, self.text, self.push = core, key, level, text, push

    def to_json(self):
        return {"core": self.core, "key": self.key, "level": self.level, "text": self.text, "push": self.push}


def score_alerts(c, production):
    out = []
    if not c.have_today or not c.today.finished:
        return out
    who = ("PROD core " if production else "core ") + c.core

    def add(kind, tail, level, text):
        out.append(ScoreAlert(c.core, kind + ":" + c.core + ":" + tail, level, text, production))
    if c.today.color() == "red":
        add("red_day", c.asof, "info", who + ": red day " + c.asof + " (net " + fmt_dollars(c.today.net) + ")")
        if c.red_streak >= 3:
            add("red_days_3", c.asof, "warn", "%s: %d red days in a row (to %s)" % (who, c.red_streak, c.asof))
    wk = week_of(c.asof)
    for w in c.weeks:
        if w.week != wk or not w.complete or w.color() != "red" or week_last_trading_day(wk) != c.asof:
            continue
        add("red_week", wk, "warn", who + ": red week of " + wk + " (net " + fmt_dollars(w.net) + ")")
        if c.red_weeks_in_row >= GATE_FAIL_RED_WEEKS:
            add("review_core", wk, "error", "%s: review this core: %d red weeks in a row; it fails the go-live gate"
                % (who, c.red_weeks_in_row))
    return out


class GateStatus:
    def __init__(self):
        self.core = self.day = self.updated = ""
        self.production = False
        self.status = "no_data"
        self.reasons = []
        self.red_weeks_in_row = self.red_streak = 0
        self.regime = "any"
        self.auto_pause_after = 0
        self.auto_pause = False
        self.scorecard = {}

    def to_json(self):
        return {"schema": "gate/1", "core": self.core, "day": self.day, "updated": self.updated,
                "production": self.production, "status": self.status, "reasons": list(self.reasons),
                "red_weeks_in_row": self.red_weeks_in_row, "red_streak": self.red_streak, "regime": self.regime,
                "auto_pause": {"after_red_weeks": self.auto_pause_after, "paused": self.auto_pause,
                               "applies": self.production},
                "scorecard": self.scorecard}

    @staticmethod
    def from_json(j):
        """GateStatus or None"""
        if not isinstance(j, dict) or j.get("schema", "") != "gate/1":
            return None
        x = GateStatus()
        try:
            x.core = jvalue(j, "core", "")
            x.day = jvalue(j, "day", "")
            x.updated = jvalue(j, "updated", "")
            x.production = jvalue(j, "production", False)
            x.status = jvalue(j, "status", "no_data")
            if isinstance(j.get("reasons"), list):
                x.reasons = [r for r in j["reasons"] if isinstance(r, str)]
            x.red_weeks_in_row = jvalue(j, "red_weeks_in_row", 0)
            x.red_streak = jvalue(j, "red_streak", 0)
            x.regime = jvalue(j, "regime", "any")
            if isinstance(j.get("auto_pause"), dict):
                x.auto_pause_after = jvalue(j["auto_pause"], "after_red_weeks", 0)
                x.auto_pause = jvalue(j["auto_pause"], "paused", False)
            if "scorecard" in j:
                x.scorecard = j["scorecard"]
        except TypeError:
            return None
        if x.status not in ("pass", "fail", "no_data"):
            return None
        return x


def gate_from_scorecard(c, cfg, production, now):
    g = GateStatus()
    g.core, g.day, g.updated, g.production = c.core, c.asof, cal.et_iso(now), production
    g.red_weeks_in_row, g.red_streak = c.red_weeks_in_row, c.red_streak
    g.regime = cfg.regime
    g.auto_pause_after = auto_pause_rule(cfg)[0]
    sc = c.to_json()
    sc.pop("weeks", None)
    g.scorecard = sc
    if c.red_weeks_in_row >= GATE_FAIL_RED_WEEKS:
        g.status = "fail"
        g.reasons.append("%d red weeks in a row (review this core)" % c.red_weeks_in_row)
    elif c.traded == 0:
        g.status = "no_data"
        g.reasons.append("no traded day yet")
    else:
        g.status = "pass"
    g.auto_pause, why = auto_pause_due(cfg, production, g)
    if g.auto_pause:
        g.reasons.append(why)
    return g


def gate_path(prod_data, core):
    return os.path.join(prod_data, "cores", core, "var", "gate.json")


def read_gate(prod_data, core):
    """(GateStatus, "") or (None, why) when the file is missing or not a gate/1 file"""
    p = gate_path(prod_data, core)
    j, why = json_io.read_json(p)
    if j is None:
        return None, why
    g = GateStatus.from_json(j)
    if g is None:
        return None, p + ": not a gate/1 file"
    return g, ""


def write_gate(prod_data, g):
    return json_io.atomic_write(gate_path(prod_data, g.core), json_io.dump1(g.to_json()) + "\n")


def gate_allows_promote(prod_data, core):
    """(allowed, why): refused only when the core's gate status is fail"""
    g, _ = read_gate(prod_data, core)
    if g is None:
        return True, "no gate status for " + core + " (never scored): allowed"
    if g.status == "fail":
        return False, "%s fails the go-live gate (%s, %s)" % (core, g.reasons[0] if g.reasons else "red weeks", g.day)
    return True, "%s gate %s (%s)" % (core, g.status, g.day)


def auto_pause_rule(cfg):
    """(weeks, enforce): an explicit auto_pause_after_red_weeks wins (0: off); not set: 2 red weeks, enforced in paper
    / live, a flag only in virtual"""
    if cfg.auto_pause_after_red_weeks >= 0:
        w = cfg.auto_pause_after_red_weeks
        return w, w > 0
    return GATE_FAIL_RED_WEEKS, cfg.run_mode != "virtual"


def _pause_words(cfg, rule, red):
    weeks, enforce = rule
    if cfg.auto_pause_after_red_weeks >= 0:
        setting = "auto_pause_after_red_weeks %d" % cfg.auto_pause_after_red_weeks
    else:
        setting = "auto_pause_after_red_weeks not set: %s at %d" % (
            "on in paper / live" if enforce else "flag only in virtual", weeks)
    return "%d red weeks in a row (%s)" % (red, setting)


def auto_pause_due(cfg, production, gate):
    """(due, why)"""
    weeks, enforce = auto_pause_rule(cfg)
    if not production or not enforce or weeks <= 0 or gate is None:
        return False, ""
    if gate.red_weeks_in_row < weeks:
        return False, ""
    return True, ("auto pause: " + _pause_words(cfg, (weeks, enforce), gate.red_weeks_in_row) +
                  "; new entries paused, open positions managed to their exits")


class AutoPauseState:
    def __init__(self):
        self.paused = False
        self.cleared = False
        self.red_weeks = 0
        self.since = ""
        self.why = ""


def auto_pause_path(prod_data, core):
    return os.path.join(prod_data, "cores", core, "var", "auto_pause.json")


def read_auto_pause(prod_data, core):
    """AutoPauseState, or None when there is no file"""
    j, _ = json_io.read_json(auto_pause_path(prod_data, core))
    if not isinstance(j, dict) or j.get("schema", "") != "auto_pause/1":
        return None
    st = AutoPauseState()
    st.paused = jvalue(j, "paused", False)
    st.cleared = not st.paused and "cleared" in j
    st.red_weeks = jvalue(j, "red_weeks", 0) if st.paused else jvalue(j, "cleared_red_weeks", 0)
    st.since = jvalue(j, "since", "")
    st.why = jvalue(j, "why", "")
    return st


def write_auto_pause(prod_data, core, st):
    j = {"schema": "auto_pause/1", "core": core, "paused": st.paused}
    if st.paused:
        j.update({"since": st.since, "why": st.why, "red_weeks": st.red_weeks})
    else:
        j.update({"cleared": st.since, "cleared_red_weeks": st.red_weeks})
    return json_io.atomic_write(auto_pause_path(prod_data, core), json_io.dump1(j) + "\n")


NONE, FLAG, ENFORCE = "none", "flag", "enforce"


def auto_pause_mode(cfg, production, gate, st):
    """(mode, why): what the production core's auto pause does today"""
    weeks, enforce = auto_pause_rule(cfg)
    if not production or weeks <= 0:
        return NONE, ""
    if st is not None and st.paused and enforce:
        return ENFORCE, "auto pause since %s: %s (held until `osa core clear-pause %s`)" % (st.since, st.why, cfg.name)
    if gate is None or gate.red_weeks_in_row < weeks:
        return NONE, ""
    if st is not None and st.cleared and gate.red_weeks_in_row <= st.red_weeks:
        return NONE, ""
    words = _pause_words(cfg, (weeks, enforce), gate.red_weeks_in_row)
    if not enforce:
        return FLAG, "auto pause flag: " + words + "; virtual: entries go ahead (review this core)"
    return ENFORCE, ("auto pause: " + words +
                     "; new entries paused until the owner clears it, open positions managed to their exits")


def clear_auto_pause(prod_data, core, now):
    """(ok, why): the owner clears a held pause (audited)"""
    g, _ = read_gate(prod_data, core)
    st = read_auto_pause(prod_data, core)
    if st is None or not st.paused:
        return False, core + " is not paused"
    c = AutoPauseState()
    c.cleared = True
    c.since = cal.et_iso(now)
    c.red_weeks = g.red_weeks_in_row if g is not None else st.red_weeks
    ok, why = write_auto_pause(prod_data, core, c)
    if not ok:
        return False, why
    audit_hooks.auto_pause_cleared(core, {"paused_since": st.since, "paused_why": st.why, "red_weeks": c.red_weeks},
                                   now)
    return True, "%s: auto pause cleared (paused since %s); paused again only after a new red week" % (core, st.since)


def raise_once(log, key, level, text, now):
    """Raise an alert unless the alert file already has its key (any day)"""
    for r in json_io.read_jsonl(log.path())[0]:
        if isinstance(r, dict) and r.get("key", "") == key:
            return False
    return log.raise_(key, level, text, now)

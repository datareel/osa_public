# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP trader's macro event rule (TradeSettings macro_*; docs/automation/osa_macro.md; python/osa_macro).

Scheduled US releases (CPI 08:30, FOMC 14:00 + press 14:30, optional PPI / jobs / PCE) move every list stock at once.
Around each one this decides, for the trader:

  entry(...)    block  inside the blackout window (macro_no_entry_before_min before the group's first release to
                       macro_no_entry_after_min after its last; FOMC: macro_fomc_no_entry_after_min after the press
                       conference), extended by macro_step_extend_min on a +-2 reading, ended early
                       (macro_lift_after_min after the release) on a step named in macro_step_lift
                skip   a long in a rate-sensitive name on a hot / hawkish reading (macro_rate_sensitive)
                size   after the window: x macro_size_factor for the rest of the event's session (macro_size_scope),
                       x the reading's macro_step_size factor for the rest of the day; the smallest factor wins
  cancel_due    the blackout is on: working (unfilled) buys are cancelled (macro_cancel_working_buys)
  exit(...)     macro_stop_mode for a held position from macro_stop_lead_min before the release to the window's end:
                tighten (the stop to cost + pad when the price is over it, else halfway up to the price) or
                flatten_before (sell before the release)

Hard bounds: it only blocks, cancels, shrinks or raises a stop; it never adds size, lowers a stop, loosens a limit
or makes an entry. Any error (a missing or bad calendar) = no effect. The trader logs every decision: on = ledger
lines, shadow = trading/<api>/<mode>/macro_shadow/<day>.jsonl (the ledger unchanged).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import sys
from pathlib import Path

_PY = Path(__file__).resolve().parents[3]
if str(_PY / 'osa_macro') not in sys.path:
    sys.path.insert(0, str(_PY / 'osa_macro'))

from osa_macro import calendar_db as cdb, scale  # noqa: E402

MODES = ('off', 'shadow', 'on')
STOP_MODES = ('hold', 'tighten', 'flatten_before')
SCOPES = ('session', 'day')
BLOCK, SKIP, SIZE, NONE = 'block', 'skip', 'size', 'none'


def _names(v) -> set:
    return {x.strip().lower() for x in str(v or '').split(',') if x.strip()}


def step_sizes(text) -> dict:
    """'very_hot:0.5,very_hawkish:0.5' -> {(family, step): factor}; raises ValueError on a bad item."""
    out = {}
    for item in str(text or '').split(','):
        if not item.strip():
            continue
        name, _, f = item.partition(':')
        n = name.strip().lower()
        fam = next((k for k, d in scale.NAMES.items() if n in d.values()), None)
        if fam is None:
            raise ValueError(f"{name.strip()!r} is not a step name")
        step = next(k for k, v in scale.NAMES[fam].items() if v == n)
        factor = float(f)
        if not 0 < factor <= 1:
            raise ValueError(f"{item.strip()}: the factor must be over 0 and at most 1")
        out[(fam, step)] = factor
    return out


def validate(s, where: str = '') -> str:
    """'' when the macro settings are usable, else the problem."""
    if s.macro_mode not in MODES:
        return f"{where}macro_mode must be off, shadow or on"
    if s.macro_rate_sensitive not in MODES:
        return f"{where}macro_rate_sensitive must be off, shadow or on"
    if s.macro_stop_mode not in STOP_MODES:
        return f"{where}macro_stop_mode must be hold, tighten or flatten_before"
    if s.macro_size_scope not in SCOPES:
        return f"{where}macro_size_scope must be session or day"
    for name in ('macro_no_entry_before_min', 'macro_no_entry_after_min', 'macro_fomc_no_entry_after_min',
                 'macro_stop_lead_min', 'macro_step_extend_min', 'macro_lift_after_min'):
        v = getattr(s, name)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 240:
            return f"{where}{name} must be minutes from 0 to 240"
    f = s.macro_size_factor
    if not isinstance(f, (int, float)) or isinstance(f, bool) or not 0 < f <= 1:
        return f"{where}macro_size_factor must be over 0 and at most 1 (it never sizes up)"
    if not isinstance(s.macro_rate_sensitive_max_cap, (int, float)) or s.macro_rate_sensitive_max_cap < 0:
        return f"{where}macro_rate_sensitive_max_cap must be dollars, 0 or more"
    try:
        step_sizes(s.macro_step_size)
    except ValueError as error:
        return f"{where}macro_step_size: {error}"
    bad = [n for n in _names(s.macro_step_lift) if scale.step_from_name(n) is None or n.lstrip('+-').isdigit()]
    if bad:
        return f"{where}macro_step_lift takes step names (in_line, neutral, cool, ...), not {', '.join(bad)}"
    return ''


@dataclasses.dataclass
class Decision:
    action: str                     # block | skip | size | none
    reason: str = ''
    factor: float = 1.0             # size: 0 < factor < 1
    group: str = ''
    window: str = ''
    reading: str = ''

    def record(self, ticker: str = '', mode: str = 'on') -> dict:
        out = {'ticker': ticker, 'action': self.action, 'mode': mode, 'reason': self.reason, 'group': self.group,
               'window': self.window}
        if self.action == SIZE:
            out['size_factor'] = self.factor
        if self.reading:
            out['reading'] = self.reading
        if mode != 'on':
            out['effect'] = 'none (shadow)'
        return out


def _session_of(t: dt.datetime) -> str:
    m = t.hour * 60 + t.minute
    return 'pre' if m < 570 else 'regular' if m < 960 else 'post'


class MacroDay:
    """One day's events, windows and readings for a trader cycle (read once; any error = no events)."""

    def __init__(self, settings, day, cal: dict | None = None, readings: dict | None = None):
        self.s = settings
        self.day = day
        self.error = ''
        self.windows: list = []
        self.readings: dict = {}
        try:
            cal = cdb.load_calendar() if cal is None else cal
            readings = cdb.load_readings() if readings is None else readings
            self.windows = cdb.windows(day, settings.macro_events_on, settings.macro_no_entry_before_min,
                                       settings.macro_no_entry_after_min,
                                       {'FOMC': settings.macro_fomc_no_entry_after_min}, cal)
            for w in self.windows:
                self.readings[w.group] = cdb.reading(day, w.group, readings, cal)
            self._adjust()
        except Exception as error:      # noqa: BLE001 - a bad calendar never stops a cycle
            self.error = f"{type(error).__name__}: {error}"[:200]
            self.windows = []

    def _adjust(self) -> None:
        """A +-2 reading extends the window; a step in macro_step_lift ends it early (never before the release +
        macro_lift_after_min, never later than it was)."""
        lift = _names(self.s.macro_step_lift)
        for w in self.windows:
            r = self.readings.get(w.group)
            if r is None or r.step is None:
                continue
            if abs(r.step) == 2 and self.s.macro_step_extend_min > 0:
                w.end = w.end + dt.timedelta(minutes=float(self.s.macro_step_extend_min))
            elif r.name in lift:
                w.end = min(w.end, w.last + dt.timedelta(minutes=float(self.s.macro_lift_after_min)))

    def active(self, now: dt.datetime):
        return next((w for w in self.windows if w.contains(now)), None)

    def reading_text(self, group: str) -> str:
        r = self.readings.get(group)
        return r.text() if r is not None else ''

    def entry(self, now: dt.datetime, row: dict | None, ticker: str = '') -> Decision:
        w = self.active(now)
        if w is not None:
            return Decision(BLOCK, f"macro: {w.tag()} blackout {w.start:%H:%M}-{w.end:%H:%M} "
                                   f"(macro_no_entry_before_min / after_min)", group=w.group,
                            window=f"{w.start:%H:%M}-{w.end:%H:%M}", reading=self.reading_text(w.group))
        done = [w for w in self.windows if now >= w.end]
        if not done:
            return Decision(NONE)
        # a hot / hawkish reading: no long in a rate-sensitive name
        if self.s.macro_rate_sensitive != 'off' and row is not None:
            for w in done:
                r = self.readings.get(w.group)
                if r is not None and r.step is not None and r.step >= 1 and rate_sensitive(row, ticker, self.s):
                    return Decision(SKIP, f"macro: {r.text()}: rate-sensitive {ticker or 'name'} "
                                          f"(macro_rate_sensitive)", group=w.group, reading=r.text())
        factor, why, grp = 1.0, [], ''
        steps = step_sizes(self.s.macro_step_size)
        for w in done:
            same = self.s.macro_size_scope == 'day' or _session_of(now) == _session_of(w.first)
            if same and self.s.macro_size_factor < factor:
                factor, grp = float(self.s.macro_size_factor), w.group
                why.append(f"after {w.tag()} x{self.s.macro_size_factor:g} (macro_size_factor)")
            r = self.readings.get(w.group)
            if r is not None and r.step is not None:
                f = steps.get((scale.kind_family(r.kind), r.step))
                if f is not None and f < factor:
                    factor, grp = f, w.group
                    why.append(f"{r.text()} x{f:g} (macro_step_size)")
        if factor < 1:
            return Decision(SIZE, 'macro: ' + '; '.join(why), factor, grp, reading=self.reading_text(grp))
        return Decision(NONE)

    def cancel_due(self, now: dt.datetime):
        """The window whose blackout is on (working buys are cancelled in it), or None."""
        return self.active(now) if self.s.macro_cancel_working_buys else None

    def exit(self, now: dt.datetime, cost: float, stop, last):
        """('tighten', new stop, why) | ('flatten', None, why) | None for a held long."""
        mode = self.s.macro_stop_mode
        if mode == 'hold' or not cost or last is None:
            return None
        lead = dt.timedelta(minutes=float(self.s.macro_stop_lead_min))
        for w in self.windows:
            if not (w.first - lead <= now < w.end):
                continue
            if mode == 'flatten_before':
                if now < w.first:
                    return ('flatten', None, f"macro: {w.tag()}: sold before the release (macro_stop_mode)")
                continue
            pad = float(getattr(self.s, 'resting_breakeven_pad_pct', 0) or 0)
            be = round(cost * (1 + pad / 100), 4)
            new = be if last > be else (round(stop + (last - stop) / 2, 4) if stop is not None and last > stop
                                        else None)
            if new is not None and (stop is None or new > stop + 0.005) and new < last:
                return ('tighten', new, f"macro: {w.tag()}: stop tightened to {new:.4g} (macro_stop_mode)")
        return None


def rate_sensitive(row: dict, ticker: str, s) -> bool:
    """A small cap (Market_Cap under macro_rate_sensitive_max_cap: rates move small caps most, IWM vs SPY) or a
    ticker in macro_rate_sensitive_tickers. A row without a market cap is not."""
    t = str(ticker or row.get('Ticker') or '').upper()
    names = s.macro_rate_sensitive_tickers or []
    names = names.split(',') if isinstance(names, str) else names
    if t and t in {str(x).strip().upper() for x in names if str(x).strip()}:
        return True
    try:
        cap = float(row.get('Market_Cap'))
    except (TypeError, ValueError):
        return False
    return cap == cap and 0 < cap < float(s.macro_rate_sensitive_max_cap)


def shadow_path(mode_dir, day) -> Path:
    return Path(mode_dir) / 'macro_shadow' / f"{day}.jsonl"

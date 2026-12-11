# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The macro events for the TAM / FAM hold side (the owner 11/10: "This plays in the TAM swing trades, where a multi-day
hold can get big returns"). Standard library only (the hold managers import on the system python3).

It reads the published contract only (proc/macro/events.json of the production data: OSA_CORE_MAIN_DATA, else
OSA_DATA; published.py) and gives advice a hold core may act on, per its core.json "macro" block:

    "macro": {"enabled": false, "mode": "shadow", ...}     (DEFAULTS below; off / shadow unless the owner says on)

  entry_advice  a buy-by on an event day, or within entry_window_days before one: 'wait_release' (enter after the
                release, once the reading is known) or a smaller entry (event_size_factor); after a hot / hawkish
                reading of the last reading_days: 'smaller' (reading_size_factor)
  hold_advice   a held plan with an event within hold_window_days: hold_through 'hold' | 'tighten' | 'reduce'; after a
                hot / hawkish reading (step >= watch_min_step) a 'watch' in the watch_groups (tech / growth by the
                11/10 study: QQQ -0.6 % over 5 days after hot / hawkish vs +0.3 % normally)
  score_tilt    points (never over 0) by sector group and reading direction (score_tilt {"tech_growth": {"hot": -3}})
  macro_line    the card / CSV line: "Macro: CPI 12/10 08:30 (in 2 days); last FOMC 10/28 neutral (0, reaction)"
  drift         'macro_drift' (leaders after a cool / dovish surprise): shadow only; the 11/10 study found no drift
                after day 0 (TAM pool 5 day median -0.01 % after cool / dovish vs +0.72 % on all days)

Hard bounds (the ML label policy): advice only blocks, waits, shrinks, tightens or warns; never adds size, raises a
target, lowers a stop or loosens a limit. Any error = no advice.
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

from . import published

DEFAULTS = {
    'enabled': False,
    'mode': 'shadow',                 # shadow: the hold trader logs the advice only; on: it acts on it
    'kinds': ['cpi', 'fomc'],         # the contract kinds that count (cpi, core_cpi, fomc, ppi, jobs, pce)
    'entry_timing': 'wait_release',   # off | wait_release | smaller
    'entry_window_days': 1,           # calendar days before an event a buy-by counts as "on" it
    'event_size_factor': 1.0,         # entry_timing 'smaller': x this
    'reading_days': 3,                # trading-day-ish window after a release the reading counts (calendar days)
    'reading_size_factor': 1.0,       # after a hot / hawkish reading: x this (1 = off)
    'hold_through': 'hold',           # hold | tighten | reduce
    'hold_window_days': 1,
    'watch_min_step': 1,              # a reading at or over this (hot / hawkish) gives a watch
    'watch_groups': ['tech_growth'],  # the groups the watch applies to
    'score_tilt': {},                 # {group: {"hot": -3, "cool": 0}}, each <= 0
    'macro_drift': 'off',             # off | shadow (never on: not supported by the 11/10 evidence)
}
GROUPS = ('small_caps', 'tech_growth', 'financials', 'regional_banks', 'homebuilders', 'reits', 'utilities')
ENTRY_TIMING = ('off', 'wait_release', 'smaller')
HOLD_THROUGH = ('hold', 'tighten', 'reduce')


class MacroConfigError(ValueError):
    pass


def config(manifest: dict | None) -> dict:
    """The core's macro block merged over DEFAULTS; raises MacroConfigError on a bad value."""
    block = dict((manifest or {}).get('macro') or {})
    unknown = sorted(set(block) - set(DEFAULTS))
    if unknown:
        raise MacroConfigError(f"macro: unknown keys {', '.join(unknown)}")
    cfg = {**DEFAULTS, **block}
    if cfg['mode'] not in ('off', 'shadow', 'on'):
        raise MacroConfigError("macro.mode must be off, shadow or on")
    if cfg['entry_timing'] not in ENTRY_TIMING:
        raise MacroConfigError(f"macro.entry_timing must be {', '.join(ENTRY_TIMING)}")
    if cfg['hold_through'] not in HOLD_THROUGH:
        raise MacroConfigError(f"macro.hold_through must be {', '.join(HOLD_THROUGH)}")
    if cfg['macro_drift'] not in ('off', 'shadow'):
        raise MacroConfigError("macro.macro_drift must be off or shadow")
    for k in ('event_size_factor', 'reading_size_factor'):
        if not isinstance(cfg[k], (int, float)) or not 0 < cfg[k] <= 1:
            raise MacroConfigError(f"macro.{k} must be over 0 and at most 1")
    for g, by in (cfg['score_tilt'] or {}).items():
        if g not in GROUPS or not isinstance(by, dict) or any(k not in ('hot', 'cool') or not isinstance(v, (int, float))
                                                              or v > 0 for k, v in by.items()):
            raise MacroConfigError(f"macro.score_tilt.{g}: a group of {', '.join(GROUPS)} with hot / cool points <= 0")
    bad = [g for g in cfg['watch_groups'] if g not in GROUPS]
    if bad:
        raise MacroConfigError(f"macro.watch_groups: unknown {', '.join(bad)}")
    return cfg


def active(cfg: dict) -> str:
    """'off' | 'shadow' | 'on': what the hold trader does with the advice."""
    return cfg['mode'] if cfg.get('enabled') else 'off'


def groups_of(row: dict) -> set:
    """The sector groups of a TAM / FAM row (Finviz Sector / Industry, Market_Cap)."""
    sector = str(row.get('Sector') or '').lower()
    industry = str(row.get('Industry') or '').lower()
    out = set()
    if sector == 'technology' or sector == 'communication services' or 'software' in industry:
        out.add('tech_growth')
    if sector == 'financial':
        out.add('financials')
    if 'banks - regional' in industry:
        out.add('regional_banks')
    if 'residential construction' in industry or 'home' in industry and 'build' in industry:
        out.add('homebuilders')
    if sector == 'real estate' or 'reit' in industry:
        out.add('reits')
    if sector == 'utilities':
        out.add('utilities')
    try:
        cap = float(row.get('Market_Cap'))
        if 0 < cap < 2e9:
            out.add('small_caps')
    except (TypeError, ValueError):
        pass
    return out


def default_doc() -> dict | None:
    """events.json of the production data (a dev core reads production's)."""
    root = os.environ.get('OSA_CORE_MAIN_DATA') or os.environ.get('OSA_DATA') or os.environ.get('OSAdata')
    return published.load(published.events_path(Path(root) if root else None))


def _at(e: dict) -> dt.datetime:
    h, m = (int(x) for x in str(e.get('time_et', '00:00')).split(':'))
    return dt.datetime.combine(dt.date.fromisoformat(e['date']), dt.time(h, m))


def _events(cfg, doc):
    return [e for e in (doc or {}).get('events') or [] if isinstance(e, dict) and e.get('kind') in cfg['kinds']
            and e.get('enabled', True) and e.get('date')]


def _first_per_group(evs):
    seen, out = set(), []
    for e in sorted(evs, key=_at):
        key = (e['date'], e.get('group') or e.get('event'))
        if key not in seen:
            seen.add(key)
            out.append(e)
    return out


def next_events(cfg, now: dt.datetime, days: int, doc) -> list:
    """The group's first release of each event from now through now + days (not yet released)."""
    end = now + dt.timedelta(days=days)
    return _first_per_group([e for e in _events(cfg, doc) if now < _at(e) <= end.replace(hour=23, minute=59)])


def last_reading(cfg, now: dt.datetime, days: int, doc):
    """The newest released event with a surprise step in the last `days` days, or None."""
    got = [e for e in _events(cfg, doc) if e.get('status') == 'released' and e.get('surprise') is not None
           and now - dt.timedelta(days=days) <= _at(e) <= now]
    return max(got, key=_at, default=None)


def entry_advice(cfg: dict, buy_by: dt.date, now: dt.datetime, row: dict | None = None, doc=None) -> dict:
    """{'action': 'none' | 'wait_release' | 'smaller', 'factor', 'event', 'reason'} for a plan's entry."""
    out = {'action': 'none', 'factor': 1.0, 'event': '', 'reason': ''}
    try:
        doc = default_doc() if doc is None else doc
        if cfg['entry_timing'] != 'off':
            ahead = next_events(cfg, now, int(cfg['entry_window_days']) + max(0, (buy_by - now.date()).days), doc)
            hit = [e for e in ahead if 0 <= (dt.date.fromisoformat(e['date']) - buy_by).days <= cfg['entry_window_days']
                   or dt.date.fromisoformat(e['date']) == now.date()]
            if hit:
                e = hit[0]
                if cfg['entry_timing'] == 'wait_release':
                    return {**out, 'action': 'wait_release', 'event': e['id'],
                            'reason': f"macro: {e['event']} {e['date']} {e['time_et']}: enter after the release"}
                if cfg['event_size_factor'] < 1:
                    return {**out, 'action': 'smaller', 'factor': float(cfg['event_size_factor']), 'event': e['id'],
                            'reason': f"macro: {e['event']} {e['date']}: x{cfg['event_size_factor']:g}"}
        r = last_reading(cfg, now, int(cfg['reading_days']), doc)
        if r is not None and r['surprise'] >= 1 and cfg['reading_size_factor'] < 1:
            return {**out, 'action': 'smaller', 'factor': float(cfg['reading_size_factor']), 'event': r['id'],
                    'reason': f"macro: {r['event']} {r['label']}: x{cfg['reading_size_factor']:g}"}
    except Exception:                   # noqa: BLE001 - no advice on any error
        return out
    return out


def hold_advice(cfg: dict, now: dt.datetime, row: dict | None = None, doc=None) -> dict:
    """{'action': 'none' | 'watch' | 'tighten' | 'reduce', 'event', 'reason'} for a held plan."""
    out = {'action': 'none', 'event': '', 'reason': ''}
    try:
        doc = default_doc() if doc is None else doc
        if cfg['hold_through'] != 'hold':
            ahead = next_events(cfg, now, int(cfg['hold_window_days']), doc)
            if ahead:
                e = ahead[0]
                return {'action': cfg['hold_through'], 'event': e['id'],
                        'reason': f"macro: {e['event']} {e['date']} {e['time_et']} ahead ({cfg['hold_through']})"}
        r = last_reading(cfg, now, int(cfg['reading_days']), doc)
        if r is not None and r['surprise'] >= cfg['watch_min_step'] and \
                groups_of(row or {}) & set(cfg['watch_groups']):
            return {'action': 'watch', 'event': r['id'],
                    'reason': f"macro: {r['event']} {r['date']} {r['label']}: WATCH "
                              f"({', '.join(sorted(groups_of(row or {}) & set(cfg['watch_groups'])))})"}
    except Exception:                   # noqa: BLE001
        return out
    return out


def score_tilt(cfg: dict, now: dt.datetime, row: dict, doc=None) -> float:
    """The score points (<= 0) of the last reading for the row's groups."""
    try:
        doc = default_doc() if doc is None else doc
        r = last_reading(cfg, now, int(cfg['reading_days']), doc)
        if r is None or not r['surprise']:
            return 0.0
        side = 'hot' if r['surprise'] > 0 else 'cool'
        pts = [float((cfg['score_tilt'].get(g) or {}).get(side, 0)) for g in groups_of(row)]
        return min([0.0] + [p for p in pts if p <= 0])
    except Exception:                   # noqa: BLE001
        return 0.0


def macro_line(now: dt.datetime, doc=None, days: int = 7, kinds=('cpi', 'fomc')) -> str:
    """The card / CSV line ('' when nothing is ahead or recent)."""
    try:
        doc = default_doc() if doc is None else doc
        cfg = {**DEFAULTS, 'kinds': list(kinds)}
        parts = []
        for e in next_events(cfg, now, days, doc)[:2]:
            d = dt.date.fromisoformat(e['date'])
            n = (d - now.date()).days
            parts.append(f"{e['event']} {d:%m/%d} {e['time_et']} ({'today' if n == 0 else f'in {n} days' if n > 1 else 'tomorrow'})")
        r = last_reading(cfg, now, days, doc)
        if r is not None:
            parts.append(f"last {r['event']} {dt.date.fromisoformat(r['date']):%m/%d} {r['label']} "
                         f"({r['surprise']:+d}, {r['surprise_basis']})")
        return ('Macro: ' + '; '.join(parts)) if parts else ''
    except Exception:                   # noqa: BLE001
        return ''

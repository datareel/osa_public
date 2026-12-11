# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
SIP trader regression: what the SIP trader's own execution adds to or takes from the picks, per broker
API, account mode and session, and the corrections that make the next cycles better.

Inputs: the trader ledgers ($OSA_DATA/trading/<api>/<mode>/<day>.jsonl: placed, status, refused, error,
flatten lines), and the validation's results of the same picks (learning.jsonl for the day list,
sip_session_scores.json for the pre-market / after-hours lists) to tell a missed winner from a lucky miss.

What it fits, per session (pre, regular, post):
  entries     how many entry attempts filled, and how many unfilled ones were picks the validation shows
              winning (missed winners). More than 15% missed winners raises the buy limits toward the
              market, at most 0.5% (never above the last price; the trader's band check still applies).
  results     the trader's own round trips. A losing session cuts that session's position size (down to
              x0.5) and raises its score floor (up to +10 points). Never the other way: corrections only
              make the trader more careful about size and floors.
  refusals    the broker's error codes, reported so the pre-send checks can learn them.
Shrinkage n / (n + 20) as in the SIP regression. A mode's corrections become active from 5 closed
trades; until then live takes only the risk-reducing parts of the paper fit (apply.trader_corrections).
"""

from __future__ import annotations

import collections
import datetime
import json
import logging
import re
from pathlib import Path

from .apply import TRADER_CAPS
from .store import clamp, finding, mean, num, shrink, stamp_now

log = logging.getLogger('osa_sip.regression')

K = 20.0
LOOKBACK_DAYS = 30
MIN_TRADES_ACTIVE = 5
MIN_ATTEMPTS_OFFSET = 10
MISSED_TARGET = 0.15
MODES = ('paper', 'live')
WIN = 0.002
SESSION_KEYS = {'Pre-market': 'pre', 'Day': 'regular', 'After hours': 'post'}
PHASE_WORDS = {'pre': 'pre-market', 'regular': 'day', 'post': 'after-hours'}
CODE_RE = re.compile(r'Code: ([A-Z_]+)')
# The entry types with their own rules (11/02: runner HOD / pullback, the candle core): kept out of the session
# corrections (their size and floor are not the list's), fitted and reported on their own (by_type)
OWN_RULES_TYPES = ('runner_hod', 'list_runner_hod', 'runner_pullback', 'candle')


def sip_outcomes(data_dir: Path) -> dict:
    """{(day, phase, ticker): won?} from the validation of the lists the trader traded."""
    v = Path(data_dir) / 'screeners' / 'sip' / 'validation'
    out = {}
    try:
        for line in (v / 'learning.jsonl').read_text(encoding='utf-8').splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get('entered') and r.get('net_pct') is not None:
                out[(r['session_day'], 'regular', str(r['ticker']).upper())] = r['net_pct'] > WIN
    except OSError:
        pass
    try:
        doc = json.loads((v / 'sip_session_scores.json').read_text(encoding='utf-8'))
        for day, d in (doc.get('days') or {}).items():
            for phase in ('pre', 'post'):
                for t in ((d.get('sessions') or {}).get(phase) or {}).get('trades') or []:
                    if t.get('Entered') and t.get('Net_Pct') is not None:
                        out[(day, phase, str(t.get('Ticker')).upper())] = num(t['Net_Pct']) > WIN
    except (OSError, ValueError):
        pass
    return out


def _phase_of(stamp: str | None) -> str | None:
    from ..broker.risk import session_of
    try:
        return session_of(datetime.datetime.fromisoformat(stamp)) if stamp else None
    except ValueError:
        return None


def fit_mode(mode_dir: Path, outcomes: dict) -> dict:
    from ..broker import report
    from ..broker.ledger import Ledger
    days = report.ledger_days(mode_dir)[-LOOKBACK_DAYS:]
    attempts = collections.defaultdict(list)     # phase -> [{'filled', 'missed_winner'}]
    trades = collections.defaultdict(list)       # phase -> [net_pct] (the list's entry types)
    by_type = collections.defaultdict(list)      # entry_type -> [net_pct] (every type, trader.entry_types)
    codes = collections.Counter()
    for day, path in days:
        ledger = Ledger(path)
        state = ledger.state()
        first = {}
        for o in state.orders.values():
            if o.get('purpose') != 'entry':
                continue
            t = o['ticker']
            a = first.setdefault(t, {'placed_at': o.get('placed_at'), 'filled': False})
            a['filled'] = a['filled'] or (o.get('filled_qty') or 0) > 0
            if o.get('placed_at') and (not a['placed_at'] or o['placed_at'] < a['placed_at']):
                a['placed_at'] = o['placed_at']
        for t, a in first.items():
            phase = _phase_of(a['placed_at'])
            if phase:
                won = outcomes.get((str(day), phase, t.upper()))
                attempts[phase].append({'filled': a['filled'], 'missed_winner': (not a['filled']) and won is True})
        from ..broker.trader import entry_types
        types = entry_types(ledger.records)
        rows, _ = report.day_trades(day, ledger)
        for r in rows:
            phase = SESSION_KEYS.get(r.get('Session'))
            if phase and r.get('Result') != 'Open' and r.get('Net_Pct') is not None:
                kind = types.get(r.get('Ticker'), 'plan_limit')
                by_type[kind].append(r['Net_Pct'])
                if kind not in OWN_RULES_TYPES:
                    trades[phase].append(r['Net_Pct'])
        for r in ledger.records:
            if r['event'] == 'error':
                m = CODE_RE.search(str(r.get('message', '')))
                codes[m.group(1) if m else ('connection' if 'Connection' in str(r.get('message')) else 'other')] += 1
    phases = {}
    for phase in ('pre', 'regular', 'post'):
        att, nets = attempts.get(phase, []), trades.get(phase, [])
        n_att, n_tr = len(att), len(nets)
        missed = sum(1 for a in att if a['missed_winner']) / n_att if n_att else None
        fill = sum(1 for a in att if a['filled']) / n_att if n_att else None
        avg = mean(nets)
        off = 0.0
        if n_att >= MIN_ATTEMPTS_OFFSET and missed is not None:
            off = clamp(shrink(n_att, K) * (missed - MISSED_TARGET) * 2.0, *TRADER_CAPS['entry_offset_pct'])
        size, floor = 1.0, 0.0
        if n_tr and avg is not None and avg < 0:
            w = shrink(n_tr, K)
            size = clamp(1 + w * avg * 10, *TRADER_CAPS['size_factor'])
            floor = clamp(w * 10 * min(1.0, -avg / 0.02), *TRADER_CAPS['floor_raise'])
        phases[phase] = {'attempts': n_att, 'fill_rate': fill, 'missed_winner_rate': missed, 'trades': n_tr,
                         'win_rate': mean([1.0 if x > WIN else 0.0 for x in nets]), 'avg_net_pct': avg,
                         'entry_offset_pct': round(off, 3), 'size_factor': round(size, 3),
                         'floor_raise': round(floor, 1)}
    closed = sum(p['trades'] for p in phases.values())
    types = {k: {'trades': len(v), 'win_rate': mean([1.0 if x > WIN else 0.0 for x in v]), 'avg_net_pct': mean(v),
                 'own_rules': k in OWN_RULES_TYPES} for k, v in sorted(by_type.items())}
    return {'days': len(days), 'closed_trades': closed, 'active': closed >= MIN_TRADES_ACTIVE,
            'phases': phases, 'by_type': types, 'error_codes': dict(codes.most_common(10))}


def findings(apis: dict) -> list[dict]:
    out = []
    for api, modes in apis.items():
        for mode, m in modes.items():
            area = f"SIP trader {mode} ({api})"
            if not m.get('days'):
                out.append(finding('info', area, f"No {mode} trading days yet: no corrections."))
                continue
            if not m.get('active'):
                out.append(finding('info', area, f"{m['closed_trades']} closed {mode} trades: corrections start at "
                                   f"{MIN_TRADES_ACTIVE}."))
            for phase, p in m['phases'].items():
                words = PHASE_WORDS[phase]
                if p['missed_winner_rate'] is not None and p['missed_winner_rate'] > MISSED_TARGET:
                    out.append(finding('medium', area, f"{p['missed_winner_rate']:.0%} of {words} entries went "
                                       f"unfilled on picks that won ({p['attempts']} attempts): "
                                       + (f"buy limits +{p['entry_offset_pct']:.2f}%." if p['entry_offset_pct'] else
                                          f"no change until {MIN_ATTEMPTS_OFFSET} attempts.")))
                if p['avg_net_pct'] is not None and p['avg_net_pct'] < 0:
                    out.append(finding('high' if p['avg_net_pct'] < -0.01 else 'medium', area,
                                       f"{words.capitalize()} trades average {p['avg_net_pct']:+.1%} "
                                       f"({p['trades']} closed, {p['win_rate']:.0%} won): size x{p['size_factor']:.2f}, "
                                       f"score floor +{p['floor_raise']:.0f}."))
                elif p['avg_net_pct'] is not None:
                    out.append(finding('low', area, f"{words.capitalize()} trades average {p['avg_net_pct']:+.1%} "
                                       f"({p['trades']} closed, {p['win_rate']:.0%} won)."))
            for kind, t in (m.get('by_type') or {}).items():
                if t['trades'] and t['avg_net_pct'] is not None:
                    out.append(finding('medium' if t['avg_net_pct'] < 0 else 'low', area,
                                       f"Entry type {kind}: {t['trades']} closed, {t['win_rate']:.0%} won, average "
                                       f"{t['avg_net_pct']:+.1%}" + (" (its own rules: not in the session corrections)."
                                                                     if t['own_rules'] else ".")))
            infra = m.get('error_codes', {})
            if infra:
                top = ', '.join(f"{k} x{v}" for k, v in list(infra.items())[:3])
                out.append(finding('medium' if sum(infra.values()) >= 10 else 'low', area,
                                   f"Broker errors in {m['days']} days: {top}."))
    return out


def fit(data_dir: Path, now: datetime.datetime | None = None, apis=('webull',)) -> dict:
    outcomes = sip_outcomes(data_dir)
    result = {}
    for api in apis:
        result[api] = {}
        for mode in MODES:
            mode_dir = Path(data_dir) / 'trading' / api / mode
            result[api][mode] = fit_mode(mode_dir, outcomes) if mode_dir.exists() else {
                'days': 0, 'closed_trades': 0, 'active': False, 'phases': {}, 'by_type': {}, 'error_codes': {}}
    return {'generated': stamp_now(now), 'caps': TRADER_CAPS, 'apis': result, 'findings': findings(result)}


def inputs(data_dir: Path, apis=('webull',)) -> list[Path]:
    out = []
    for api in apis:
        for mode in MODES:
            d = Path(data_dir) / 'trading' / api / mode
            out += sorted(d.glob('*.jsonl'))[-3:] if d.exists() else []
    v = Path(data_dir) / 'screeners' / 'sip' / 'validation'
    return out + [v / 'learning.jsonl', v / 'sip_session_scores.json']

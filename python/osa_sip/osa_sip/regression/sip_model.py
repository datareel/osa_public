# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
SIP regression: how far the SIP model's picks miss, by session, and the corrections that close the gap.

Inputs (all written by the validation, nothing new to collect):
  validation/learning.jsonl          the day list's picks: features, score, entered, targets hit, stopped,
                                     net result (validate.py, every weekday 05:32 and 16:35)
  validation/sip_session_scores.json the pre-market / after-hours lists' trades, final sessions only
                                     (session_scores.py, hourly)

What it fits, per session (pre, regular, post):
  score bias      the win rate the picks had against the win rate their (uncorrected) scores promise
                  (score / 100); the pre / post lists rank by Session_Score, so there the average result
                  sets it. Applied as score points, at most -10 / +5.
  feature errors  regular session: a ridge regression of the score's miss (won - score / 100) on the
                  standardized features (relative volume, ATR, runup, gain to peak, reward / risk, the
                  pre-market and after-hours change, warnings, high collapse risk). Each feature adds at
                  most 4 points either way, 8 in all, and none until 30 entered picks.
  level errors    the buy (the share of picks that never dipped to Buy_Start), the targets (how often
                  Target 1 is hit) and the stop (how often it is hit): distance factors, 0.70-1.15 for the
                  buy, 0.80-1.15 for the targets and 0.90-1.20 for the stop.
Every measured error is shrunk by n / (n + 20) before it becomes a correction, so a handful of results
moves almost nothing. Score corrections in all are capped at -12 / +5 points: the scores may be
lowered more than raised, so a correction can cut trades faster than it adds them.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
from pathlib import Path

from .store import PHASES, clamp, finding, mean, num, ridge, shrink, stamp_now

log = logging.getLogger('osa_sip.regression')

WIN = 0.002                 # net above this counts as a win (confidence.WIN)
K = 20.0                    # shrinkage: n / (n + K)
LOOKBACK_SESSIONS = 30      # the most recent sessions used
MIN_FEATURE_PICKS = 30      # entered picks before any feature correction
CAPS = {'score_down': -10.0, 'score_up': 5.0, 'feature_each': 4.0, 'feature_total': 8.0, 'total': 12.0, 'total_up': 5.0,
        'dip': (0.70, 1.15), 'target': (0.80, 1.15), 'stop': (0.90, 1.20)}
# Targets the level factors steer toward
NO_ENTRY_TARGET, T1_TARGET, STOP_TARGET = 0.35, 0.55, 0.25

FEATURES = (    # (name, how to read it from a learning record's features)
    ('RVOL', lambda f: math.log1p(max(num(f.get('RVOL')) or 0.0, 0.0))),
    ('ATR_Pct', lambda f: num(f.get('ATR_Pct'))),
    ('Runup_P70', lambda f: num(f.get('Runup_P70'))),
    ('Gain_To_Peak_Pct', lambda f: num(f.get('Gain_To_Peak_Pct'))),
    ('Reward_Risk', lambda f: num(f.get('Reward_Risk'))),
    ('PM_Change', lambda f: num(f.get('PM_Change'))),
    ('AH_Change', lambda f: num(f.get('AH_Change'))),
    ('Warning_Count', lambda f: num(f.get('Warning_Count'))),
    ('High_Collapse_Risk', lambda f: 1.0 if f.get('Collapse_Risk') == 'High' else 0.0),
)
FEATURE_WORDS = {'RVOL': 'relative volume', 'ATR_Pct': 'daily range (ATR %)', 'Runup_P70': 'typical runup',
                 'Gain_To_Peak_Pct': 'gain to the peak target', 'Reward_Risk': 'reward / risk',
                 'PM_Change': 'pre-market change', 'AH_Change': 'after-hours change',
                 'Warning_Count': 'warnings', 'High_Collapse_Risk': 'high collapse risk'}
PHASE_WORDS = {'pre': 'Pre-market', 'regular': 'Day', 'post': 'After-hours'}


def raw_score(features: dict, predicted) -> float | None:
    """The score before any correction (the list's score less the Regression_Adj it carried)."""
    score = num(predicted) if predicted is not None else num(features.get('Day_Trade_Score'))
    if score is None:
        return None
    return score - (num(features.get('Regression_Adj')) or 0.0)


def load_learning(path: Path, lookback: int = LOOKBACK_SESSIONS) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    days = sorted({r.get('session_day') for r in out if r.get('session_day')}, reverse=True)[:lookback]
    keep = set(days)
    return [r for r in out if r.get('session_day') in keep]


def load_session_trades(path: Path, lookback: int = LOOKBACK_SESSIONS) -> dict:
    """{phase: [trade]} of the final pre-market / after-hours sessions."""
    out = {'pre': [], 'post': []}
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return out
    days = sorted((doc.get('days') or {}).items(), reverse=True)[:lookback]
    for day, d in days:
        for phase in ('pre', 'post'):
            s = (d.get('sessions') or {}).get(phase) or {}
            if s.get('status') != 'final':
                continue
            for t in s.get('trades') or []:
                out[phase].append({'session_day': day, 'entered': bool(t.get('Entered')),
                                   'net_pct': num(t.get('Net_Pct')), 'targets_hit': int(t.get('Targets_Hit') or 0),
                                   'stopped': bool(t.get('Stopped')), 'ticker': t.get('Ticker')})
    return out


def level_factors(picks: list[dict]) -> dict:
    """Buy, target and stop distance factors from how the picks entered and exited."""
    entered = [p for p in picks if p.get('entered')]
    n_pick, n_ent = len(picks), len(entered)
    no_entry = 1 - n_ent / n_pick if n_pick else None
    t1 = sum(1 for p in entered if (p.get('targets_hit') or 0) >= 1) / n_ent if n_ent else None
    stopped = sum(1 for p in entered if p.get('stopped')) / n_ent if n_ent else None
    wp, we = shrink(n_pick, K), shrink(n_ent, K)
    dip = clamp(1 - wp * (no_entry - NO_ENTRY_TARGET) * 0.8, *CAPS['dip']) if no_entry is not None else 1.0
    target = clamp(1 + we * (t1 - T1_TARGET) * 0.6, *CAPS['target']) if t1 is not None else 1.0
    stop = clamp(1 + we * (stopped - STOP_TARGET) * 0.6, *CAPS['stop']) if stopped is not None else 1.0
    return {'n_picks': n_pick, 'n_entered': n_ent, 'no_entry_rate': no_entry, 't1_rate': t1,
            'stop_rate': stopped, 'dip_factor': round(dip, 4), 'target_factor': round(target, 4),
            'stop_factor': round(stop, 4)}


def fit_regular(records: list[dict]) -> dict:
    picks = [{'entered': bool(r.get('entered')), 'targets_hit': r.get('targets_hit') or 0,
              'stopped': bool(r.get('stopped')), 'net_pct': num(r.get('net_pct')),
              'raw': raw_score(r.get('features') or {}, r.get('predicted_score')),
              'features': r.get('features') or {}} for r in records]
    out = level_factors(picks)
    entered = [p for p in picks if p['entered'] and p['net_pct'] is not None and p['raw'] is not None]
    n = len(entered)
    wins = [1.0 if p['net_pct'] > WIN else 0.0 for p in entered]
    win_rate = mean(wins)
    promised = mean([p['raw'] / 100 for p in entered])
    offset = 0.0
    if n:
        offset = clamp(100 * shrink(n, K) * (win_rate - promised) * 0.5, CAPS['score_down'], CAPS['score_up'])
    out.update(win_rate=win_rate, promised_win_rate=promised, avg_net_pct=mean([p['net_pct'] for p in entered]),
               score_offset=round(offset, 2), features={})
    if n >= 3:
        cols = []
        for name, read in FEATURES:
            vals = [read(p['features']) for p in entered]
            known = [v for v in vals if v is not None]
            mu = mean(known) or 0.0
            sd = math.sqrt(mean([(v - mu) ** 2 for v in known]) or 0.0) if known else 0.0
            cols.append((name, [mu if v is None else v for v in vals], mu, sd))
        cols = [c for c in cols if c[3] > 1e-9]
        if cols:
            X = [[(c[1][i] - c[2]) / c[3] for c in cols] for i in range(n)]
            resid = [w - p['raw'] / 100 for w, p in zip(wins, entered)]
            rm = mean(resid) or 0.0
            beta = ridge(X, [r - rm for r in resid], lam=20.0 + 0.5 * n)
            use = n >= MIN_FEATURE_PICKS
            for (name, _, mu, sd), b in zip(cols, beta):
                pts = clamp(100 * 0.5 * b, -CAPS['feature_each'], CAPS['feature_each']) if use else 0.0
                out['features'][name] = {'mean': round(mu, 6), 'sd': round(sd, 6), 'coef': round(b, 5),
                                         'points_per_sd': round(pts, 3)}
            out['features_active'] = use
    return out


def fit_session(trades: list[dict]) -> dict:
    out = level_factors(trades)
    entered = [t for t in trades if t['entered'] and t['net_pct'] is not None]
    n = len(entered)
    avg = mean([t['net_pct'] for t in entered])
    offset = clamp(shrink(n, K) * avg * 250, CAPS['score_down'], CAPS['score_up']) if n else 0.0
    out.update(win_rate=mean([1.0 if t['net_pct'] > WIN else 0.0 for t in entered]), avg_net_pct=avg,
               score_offset=round(offset, 2), features={})
    return out


def findings(phases: dict) -> list[dict]:
    out = []
    for phase in PHASES:
        p = phases.get(phase) or {}
        label = PHASE_WORDS[phase]
        if not p.get('n_picks'):
            out.append(finding('info', f'SIP {label}', f"No {label.lower()} results yet: no corrections."))
            continue
        if p.get('win_rate') is not None and p.get('promised_win_rate') is not None:
            gap = p['win_rate'] - p['promised_win_rate']
            sev = 'high' if gap < -0.15 else 'medium' if gap < -0.05 else 'low'
            out.append(finding(sev, f'SIP {label}', f"{label} picks won {p['win_rate']:.0%} against the "
                               f"{p['promised_win_rate']:.0%} their scores promise ({p['n_entered']} entered): scores "
                               f"{'lowered' if p['score_offset'] < 0 else 'raised'} {abs(p['score_offset']):.1f} points.",
                               gap=round(gap, 4)))
        elif p.get('avg_net_pct') is not None:
            sev = 'high' if p['avg_net_pct'] < -0.01 else 'medium' if p['avg_net_pct'] < 0 else 'low'
            out.append(finding(sev, f'SIP {label}', f"{label} picks averaged {p['avg_net_pct']:+.1%} a trade "
                               f"({p['n_entered']} entered): session scores moved {p['score_offset']:+.1f} points."))
        if p.get('no_entry_rate') is not None and p['no_entry_rate'] > NO_ENTRY_TARGET + 0.1:
            out.append(finding('medium', f'SIP {label}', f"{p['no_entry_rate']:.0%} of {label.lower()} picks never "
                               f"dipped to the buy: buys moved {1 - p['dip_factor']:.0%} closer to the price."))
        if p.get('t1_rate') is not None and abs(p['t1_rate'] - T1_TARGET) > 0.15:
            out.append(finding('medium', f'SIP {label}', f"Target 1 was hit on {p['t1_rate']:.0%} of entered "
                               f"{label.lower()} picks: targets x{p['target_factor']:.2f} of their distance."))
        if p.get('stop_rate') is not None and p['stop_rate'] > STOP_TARGET + 0.15:
            out.append(finding('medium', f'SIP {label}', f"The stop was hit on {p['stop_rate']:.0%} of entered "
                               f"{label.lower()} picks: stops x{p['stop_factor']:.2f} of their distance."))
        feats = sorted(((name, f['points_per_sd']) for name, f in (p.get('features') or {}).items()
                        if f.get('points_per_sd')), key=lambda x: x[1])
        for name, pts in feats[:2]:
            if pts < -1:
                out.append(finding('medium', f'SIP {label}', f"Picks with more {FEATURE_WORDS[name]} did worse than "
                                   f"their scores: {pts:.1f} points per standard deviation."))
        if feats and feats[-1][1] > 1:
            name, pts = feats[-1]
            out.append(finding('low', f'SIP {label}', f"Picks with more {FEATURE_WORDS[name]} did better than "
                               f"their scores: +{pts:.1f} points per standard deviation."))
        if p.get('features') and not p.get('features_active'):
            out.append(finding('info', f'SIP {label}', f"Feature corrections wait for {MIN_FEATURE_PICKS} entered "
                               f"picks ({p['n_entered']} so far)."))
    return out


def fit(data_dir: Path, now: datetime.datetime | None = None) -> dict:
    validation = Path(data_dir) / 'screeners' / 'sip' / 'validation'
    records = load_learning(validation / 'learning.jsonl')
    sessions = load_session_trades(validation / 'sip_session_scores.json')
    phases = {'regular': fit_regular(records), 'pre': fit_session(sessions['pre']),
              'post': fit_session(sessions['post'])}
    return {'generated': stamp_now(now), 'caps': CAPS,
            'inputs': {'learning_records': len(records),
                       'learning_sessions': len({r.get('session_day') for r in records}),
                       'pre_trades': len(sessions['pre']), 'post_trades': len(sessions['post'])},
            'phases': phases, 'findings': findings(phases)}


def inputs(data_dir: Path) -> list[Path]:
    """The files a refit depends on (the manager refits when one changes)."""
    v = Path(data_dir) / 'screeners' / 'sip' / 'validation'
    return [v / 'learning.jsonl', v / 'sip_session_scores.json']

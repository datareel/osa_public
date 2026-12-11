# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Confidence model: what the validation results teach us.

It reads the learning database (validation/learning.jsonl, one line per past pick with its features
and its real result) and works out:

  - how often the day trade picks actually won, the average win and loss, and the expectancy
    (average result per pick taken), for the fixed share size
  - a confidence level 0-100 from the win rate, how many results we have, and the expectancy
  - score calibration: whether a higher day trade score really did win more often
  - win rate by condition (collapse risk, warnings, session, earnings) - the patterns we have learned
  - the planned adjustments those patterns suggest

It is rules based and fully explainable: every number comes straight from the recorded results, and
the "plans" are plain statements of what the win rates imply. Nothing here is a prediction or
financial advice.
"""

from __future__ import annotations

import json
import logging
import statistics
from pathlib import Path

log = logging.getLogger('osa_sip.confidence')

WIN = 0.002        # net above this counts as a win
SCORE_BANDS = [(0, 40, '0-40'), (40, 55, '40-55'), (55, 70, '55-70'), (70, 101, '70+')]
MIN_SAMPLE = 20    # results needed before the confidence level stops being held back


def load_records(path: Path, lookback_days: int = 0) -> list[dict]:
    """Every pick record from the learning database (newest sessions first when lookback_days > 0)."""
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if lookback_days and records:
        days = sorted({r.get('session_day') for r in records if r.get('session_day')}, reverse=True)
        keep = set(days[:lookback_days])
        records = [r for r in records if r.get('session_day') in keep]
    return records


def _rate(rows: list[dict]) -> dict:
    """Win rate and average result over the taken trades in rows."""
    taken = [r for r in rows if r.get('entered')]
    nets = [r['net_pct'] for r in taken if r.get('net_pct') is not None]
    wins = [n for n in nets if n > WIN]
    losses = [n for n in nets if n <= WIN]
    return {'picks': len(rows), 'taken': len(taken), 'wins': len(wins),
            'win_rate': round(len(wins) / len(nets), 4) if nets else None,
            'avg_win': round(statistics.mean(wins), 4) if wins else None,
            'avg_loss': round(statistics.mean(losses), 4) if losses else None,
            'expectancy': round(statistics.mean(nets), 4) if nets else None,
            'avg_dollars': round(statistics.mean([r['net_dollars'] for r in taken if r.get('net_dollars') is not None]),
                                 2) if taken else None}


def by_group(records: list[dict], key) -> list[dict]:
    """Win rate per value of a grouping function key(record), biggest group first."""
    groups: dict = {}
    for r in records:
        groups.setdefault(key(r), []).append(r)
    out = [{'group': g, **_rate(rows)} for g, rows in groups.items() if g not in (None, '')]
    return sorted(out, key=lambda d: -d['taken'])


def calibration(records: list[dict]) -> list[dict]:
    """Actual win rate for each day trade score band: does a higher score really win more?"""
    out = []
    for lo, hi, label in SCORE_BANDS:
        band = [r for r in records if r.get('predicted_score') is not None and lo <= r['predicted_score'] < hi]
        if band:
            out.append({'band': label, **_rate(band)})
    return out


def patterns(records: list[dict]) -> dict:
    """Win rate by collapse risk, by whether there was a warning, by session and by earnings timing."""
    def warn_group(r):
        return 'had a warning' if (r.get('features', {}).get('Warning_Count') or 0) else 'no warning'

    def sess_group(r):
        sessions = str(r.get('features', {}).get('Sessions') or '')
        return 'pre-market' if 'Pre-market' in sessions else 'after hours' if 'After hours' in sessions \
            else 'market hours'

    def earn_group(r):
        return 'earnings in play' if r.get('features', {}).get('Earnings_Timing') else 'no earnings'

    return {
        'collapse_risk': by_group(records, lambda r: r.get('features', {}).get('Collapse_Risk')),
        'warning': by_group(records, warn_group),
        'session': by_group(records, sess_group),
        'earnings': by_group(records, earn_group),
    }


def confidence_level(overall: dict, calib: list[dict]) -> dict:
    """
    0-100 confidence in the model, with a label:
      win rate        up to 55  (60% win rate or better scores full)
      expectancy      up to 30  (average +1.5% per trade or better scores full)
      calibration     up to 15  (top score band wins more than the bottom band)
    Scaled down while there are fewer than MIN_SAMPLE results, so a tiny sample never looks certain.
    """
    taken = overall['taken']
    if not taken:
        return {'score': 0.0, 'label': 'No data', 'basis': 'No validated trades yet',
                'sample': 0, 'provisional': True}
    win = overall['win_rate'] or 0
    exp = overall['expectancy'] or 0
    win_part = 55 * min(win / 0.60, 1.0)
    exp_part = 30 * max(0.0, min(exp / 0.015, 1.0))
    calib_part = 0.0
    if len(calib) >= 2 and calib[-1]['win_rate'] is not None and calib[0]['win_rate'] is not None:
        calib_part = 15.0 if calib[-1]['win_rate'] > calib[0]['win_rate'] else 5.0
    raw = win_part + exp_part + calib_part
    provisional = taken < MIN_SAMPLE
    score = raw * (taken / MIN_SAMPLE) if provisional else raw
    score = round(max(0.0, min(100.0, score)), 1)
    label = ('High' if score >= 70 else 'Moderate' if score >= 45 else 'Low' if score >= 20 else 'Very low')
    if provisional:
        label += ' (provisional)'
    return {'score': score, 'label': label, 'sample': taken, 'provisional': provisional,
            'basis': f"{overall['wins']} wins in {taken} trades"
                     f"{'' if not provisional else f', only {taken} of {MIN_SAMPLE} results needed for a firm read'}"}


def plans(overall: dict, pats: dict, calib: list[dict]) -> list[str]:
    """Plain statements of what the win rates suggest doing next, to grow gains and cut losses."""
    out = []
    for row in pats['collapse_risk']:
        if row['group'] == 'High' and row['taken'] >= 5 and (row['win_rate'] or 0) < 0.4:
            out.append(f"High collapse-risk picks won only {row['win_rate']:.0%} of the time "
                       f"({row['taken']} trades): raise their day trade penalty or drop them from the list.")
    for row in pats['warning']:
        if row['group'] == 'had a warning' and row['taken'] >= 5 and (row['win_rate'] or 0) < 0.4:
            out.append(f"Picks with a warning won {row['win_rate']:.0%}: treat a warning as a reason to skip, "
                       "not just to size down.")
    best = max((r for r in pats['session'] if r['taken'] >= 5), key=lambda r: r['win_rate'] or 0, default=None)
    if best:
        out.append(f"{best['group'].capitalize()} trades are the strongest at {best['win_rate']:.0%} "
                   f"({best['taken']} trades): weight the list toward them.")
    if calib and calib[-1]['win_rate'] is not None and calib[0]['win_rate'] is not None \
            and calib[-1]['win_rate'] <= calib[0]['win_rate']:
        out.append("A higher day trade score did not win more often yet: the score needs re-weighting once "
                   "there are more results.")
    if (overall['avg_loss'] or 0) < -0.02:
        out.append(f"The average loss is {overall['avg_loss']:.1%}: tighten the stop or lean more on Scale-in "
                   "entries (smaller first size, cost-per-share remediation) on the lower-conviction picks.")
    if not out:
        out.append("Keep collecting results: no pattern is strong enough yet to change the rules.")
    return out


def build(path: Path, lookback_days: int = 0) -> dict:
    """The whole confidence model from the learning database."""
    records = load_records(path, lookback_days)
    overall = _rate(records)
    calib = calibration(records)
    pats = patterns(records)
    level = confidence_level(overall, calib)
    days = sorted({r.get('session_day') for r in records if r.get('session_day')})
    return {'overall': overall, 'confidence': level, 'calibration': calib, 'patterns': pats,
            'plans': plans(overall, pats, calib), 'days': len(days),
            'first_day': days[0] if days else None, 'last_day': days[-1] if days else None,
            'records': len(records)}

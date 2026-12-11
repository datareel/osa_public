# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The pre-market list runner VWAP hold in shadow (list_runner_pre_vwap 'shadow', 11/10): the trader runs the same
detection as 'on' (trader._list_runner: runner.vwap_hold / vwap_levels) in its cycle, places nothing and keeps the old
refusal; each would-be entry is one JSON line here:

    $OSA_DATA/trading/<api>/<mode>/pre_vwap_shadow/<YYYY-MM-DD>.jsonl

Why a file of its own and not a ledger event: the day ledger (trading/<api>/<mode>/<day>.jsonl) is the trader's state
of record - every line is folded into the day state, copied into the OODB by osa_ingest (KIND_TRADE_EVENT), listed in
the cockpit's event feed and read by the journal and the learning jobs. A shadow line there is read by all of them
(the learning sources skip unknown events, osa_ingest and the cockpit do not). Here nothing reads it but the report
(python -m osa_sip.broker.pre_vwap_shadow_report --day YYYY-MM-DD), and the ledger globs (<mode>/<day>.jsonl) never see
a sub-folder, as with paper/night/.

One record per ticker per session ('entry'), then an 'update' when the setup fires again on a later bar at other
levels (at most MAX_UPDATES). Fields: time, ticker, session, bar (the last closed 5 minute bar), last, gain_pct, vwap,
session_high, pullback_low, dollars, entry, stop, target, targets, time_stop_min, shares, cost, kind, would_refuse
({gate: why}), would_place, news, toxicity.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

FOLDER = 'pre_vwap_shadow'
MAX_UPDATES = 12


def path_for(paths, mode: str, day) -> Path:
    """The day's shadow file of a trading mode (paths: settings.TradePaths)."""
    return paths.mode_dir(mode) / FOLDER / f"{str(day)[:10]}.jsonl"


def read(path, ticker: str | None = None, phase: str | None = None) -> list[dict]:
    """The day's records (one ticker's / one session's when given); [] without a file. A torn line is skipped."""
    out = []
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(r, dict):
                    continue
                if ticker is not None and r.get('ticker') != ticker:
                    continue
                if phase is not None and r.get('session') != phase:
                    continue
                out.append(r)
    except OSError:
        return []
    return out


def append(path, record: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(record, default=str) + '\n').encode()
    with open(path, 'a+b') as f:
        if f.seek(0, os.SEEK_END) > 0:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b'\n':          # a torn last line: end it so this record stays whole
                line = b'\n' + line
        f.write(line)


def kind_for(prior: list[dict], rec: dict) -> str:
    """'entry' (the ticker's first this session), 'update' (fired again on a later bar at another entry or stop) or ''
    (nothing to write: the same bar, the same levels, or MAX_UPDATES reached)."""
    if not prior:
        return 'entry'
    last = prior[-1]
    if last.get('bar') == rec.get('bar'):
        return ''
    if last.get('entry') == rec.get('entry') and last.get('stop') == rec.get('stop'):
        return ''
    if sum(1 for r in prior if r.get('kind') == 'update') >= MAX_UPDATES:
        return ''
    return 'update'


def _f(v, nd=4):
    try:
        return round(float(v), nd)
    except (TypeError, ValueError):
        return None


def make_record(ticker: str, now, phase, row: dict, read: dict, gain: float, bar: str, last, intents,
                settings) -> dict:
    """The record of one would-be entry (no kind / gates yet): the read, the plan row's levels and the size."""
    shares = int(sum(i.quantity for i in intents)) if intents else 0
    entry = _f(row.get('Buy_Start'))
    targets = [_f(row.get(k)) for k in ('Sell_Target_1', 'Sell_Target_2', 'Sell_Target_3', 'Sell_Target_4')
               if _f(row.get(k)) is not None]
    return {
        'time': now.isoformat(timespec='seconds') if hasattr(now, 'isoformat') else str(now),
        'ticker': ticker, 'session': phase, 'bar': bar, 'last': _f(last if last is not None else read.get('last')),
        'gain_pct': round(float(gain), 2), 'vwap': _f(read.get('vwap')), 'session_high': _f(read.get('high')),
        'pullback_low': _f(read.get('low')), 'dollars': round(float(read.get('dollars') or 0)),
        'entry': entry, 'stop': _f(row.get('Stop_Exit')), 'target': targets[0] if targets else None,
        'targets': targets, 'reward_risk': _f(row.get('Reward_Risk'), 2),
        'time_stop_min': float(getattr(settings, 'runner_time_stop_min', 0) or 0),
        'shares': shares, 'cost': round(shares * (entry or 0), 2),
    }


def news_state(row: dict, gate: str, strict: str, exempt: bool) -> dict:
    """The news side of a record: the list row's hot news, the news gate as the VWAP hold sees it (gate) and without
    its news-only exemption (strict)."""
    out = {'hot_rating': str(row.get('News_Hot_Rating') or '') or None,
           'hot_time': str(row.get('News_Hot_Time') or '') or None,
           'hot_title': (str(row.get('News_Hot_Title') or '')[:160] or None),
           'exempt': bool(exempt), 'gate': gate or '', 'strict_gate': strict or ''}
    return {k: v for k, v in out.items() if v not in (None, 'nan')}

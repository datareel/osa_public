# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The overnight carry (trader._carry_check / _carry_pass): what the day trader still holds or has working after its
last flatten, and the next trading day's adoption of it.

11/12 (paper): the 19:55 flatten's NTHI / MTRI sells never filled and both stayed overnight. The next day the
trader ignored them (Ledger.state() reads only today's ledger, the reconcile matched only today's osa<yymmdd> ids,
skip_account_held saw them as the account's own). Now:
  after the last flatten  an 'overnight_carry' ledger line, an ERROR, an alert and
                          trading/<api>/<mode>/carry_<YYYY-MM-DD>.json ({day, mode, stage, time, held, working})
  the next day's first    'adopted_carry' lines book the shares into that day's ledger (Ledger._fold: held, with
  cycle                   their cost kept out of the day's spending; marked at the prior close, so the day's P&L
                          and daily loss see only the day's own move), 'carry_checked' names the old osa<yymmdd>
                          prefix so the reconcile adopts (and the carry pass cancels) the old day's working orders,
                          and the carry is flattened with the sane-price ladder (broker/flatten_price.py)
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path


def carry_file(mode_dir, day) -> Path:
    return Path(mode_dir) / f"carry_{day:%Y-%m-%d}.json"


def snapshot(state, positions: dict | None, refs: dict | None = None) -> dict:
    """{'held': {ticker: {'shares', 'avg_cost', 'broker_shares', 'reference'}}, 'working': [{order}]}: the ledger's
    holdings (only the trader's own tickers; the broker's count beside them when known; the flatten's last sane
    reference, which marks the carry the next day) and its working orders (their filled shares at the check)."""
    held = {}
    for t, h in sorted(state.held().items()):
        row = {'shares': int(h.shares), 'avg_cost': round(float(h.avg_cost), 4)}
        if positions is not None:
            row['broker_shares'] = float(positions.get(t, 0) or 0)
        if refs and refs.get(t):
            row['reference'] = refs[t]
        held[t] = row
    working = [{k: o.get(k) for k in ('client_order_id', 'ticker', 'leg', 'side', 'order_type', 'quantity',
                                      'limit_price', 'status', 'purpose', 'filled_qty')}
               for o in sorted(state.open_orders(), key=lambda o: o['client_order_id'])]
    return {'held': held, 'working': working}


def describe(snap: dict) -> str:
    held = ', '.join(f"{t} {h['shares']} @ {h['avg_cost']}" for t, h in snap.get('held', {}).items())
    work = ', '.join(f"{o['ticker']} {o['leg']} {o['side']} {o['quantity']} @ {o.get('limit_price')}"
                     for o in snap.get('working', []))
    return '; '.join(x for x in (f"held {held}" if held else '', f"working {work}" if work else '') if x) or 'nothing'


def write(mode_dir, day, mode: str, stage: str, snap: dict, when: str) -> Path:
    path = carry_file(mode_dir, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps({'day': str(day), 'mode': mode, 'stage': stage, 'time': when, **snap}, indent=1))
    os.replace(tmp, path)
    return path


def read(mode_dir, day) -> dict | None:
    path = carry_file(mode_dir, day)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def previous_day(mode_dir, day, back: int = 6) -> datetime.date | None:
    """The newest weekday before `day` (up to `back` days) with a ledger or a carry file in mode_dir: the previous
    trading day the trader ran (a holiday has no ledger)."""
    for n in range(1, back + 1):
        d = day - datetime.timedelta(days=n)
        if d.weekday() >= 5:
            continue
        if (Path(mode_dir) / f"{d:%Y-%m-%d}.jsonl").exists() or carry_file(mode_dir, d).exists():
            return d
    return None


def old_prefixes(records) -> list[str]:
    """The old days' client order id prefixes an adopted carry widens the reconcile to (carry_checked lines)."""
    return sorted({r['prefix'] for r in records if r.get('event') == 'carry_checked' and r.get('prefix')})

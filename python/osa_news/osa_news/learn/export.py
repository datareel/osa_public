# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""CSV exports of the learning job's records (runners, news volume, closed-market items)."""

from __future__ import annotations

import csv
import os

from .trends import load


def _write(path: str, rows: list) -> int:
    cols = []
    for r in rows:
        for k in r:
            if k not in cols and not k.startswith('_'):
                cols.append(k)
    with open(path, 'w', newline='', encoding='utf-8') as handle:
        w = csv.DictWriter(handle, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow({k: (';'.join(map(str, v)) if isinstance(v, list) else v) for k, v in r.items()})
    return len(rows)


def export_csv(out: str, dest: str) -> str:
    os.makedirs(dest, exist_ok=True)
    rows = load(out)
    runners = [r for r in rows if r['type'] == 'runner']
    miss = {r['runner_key']: r for r in rows if r['type'] == 'miss' and r.get('stage') == 'detect'}
    tmiss = {r['runner_key']: r for r in rows if r['type'] == 'miss' and r.get('stage') == 'trade'}
    for r in runners:
        m, t = miss.get(r['key']), tmiss.get(r['key'])
        r['miss_reason'] = m['reason'] if m else ''
        r['miss_detail'] = m.get('detail', '') if m else ''
        r['trade_miss'] = t['reason'] if t else ''
    n1 = _write(os.path.join(dest, 'runners.csv'), runners)
    n2 = _write(os.path.join(dest, 'news_volume.csv'), [r for r in rows if r['type'] == 'news'])
    n3 = _write(os.path.join(dest, 'closed_market_items.csv'), [r for r in rows if r['type'] == 'closed_item'])
    return f"runners.csv {n1}, news_volume.csv {n2}, closed_market_items.csv {n3} rows in {dest}"

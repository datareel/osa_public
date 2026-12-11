# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the trader page and the fill check in C++ (cpp/osa_trader/report.h, fillcheck.h; cpp/bin/osa_trader_rules
'report.write' / 'fillcheck.run') with the Python ones (osa_sip/broker/report.py, fillcheck.py), which stay the
development versions and the reference: python3 -m unittest tests.test_trader_report_cpp (from python/osa_sip).

The real ledgers of every mode (trading/webull/<mode>/*.jsonl, read only) copied to two scratch roots; the fill check
of their days against the real cached 1 minute bars (var/osa_sip/cache/bars1m, read only) made 5 minute bars, some
symbols without bars or failing; then the page with several goal settings, kill reasons and days. Every file both
write (the page fragments, stand-alone page, CSVs, JSON, the fill CSVs and their internal twins) is compared byte
for byte, and the fill rows and summary field by field.
"""

from __future__ import annotations

import datetime
import json
import os
import random
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

import pandas as pd  # noqa: E402

from osa_sip import bar_cache, mtf_matrix  # noqa: E402
from osa_sip.broker import fillcheck, report  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

REAL = Path(os.environ.get('OSA_REPORT_REAL_DATA', Path.home() / 'osa_data'))
TRIALS = int(os.environ.get('OSA_REPORT_TRIALS', '6'))


def bars_5m(symbol: str, days: list) -> pd.DataFrame | None:
    parts = []
    for d in days:
        f = mtf_matrix._rows_frame(bar_cache.read(REAL, d, symbol))
        if f is not None and len(f):
            parts.append(f)
    if not parts:
        return None
    m1 = pd.concat(parts)
    m1 = m1[~m1.index.duplicated()]
    if m1.index.tz is None:
        idx = m1.index.tz_localize('America/New_York', ambiguous='NaT', nonexistent='NaT')
        m1 = m1[~idx.isna()].set_axis(idx[~idx.isna()])
    return m1.resample('5min').agg({'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum'}).dropna(subset=['Close'])


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file() and p.suffix != '.jsonl'}


class ReportParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_report_and_fills(self):
        src = REAL / 'trading' / 'webull'
        modes = [m.name for m in sorted(src.glob('*')) if m.is_dir() and list(m.glob('*.jsonl'))] if src.exists() else []
        if not modes:
            self.skipTest('no trader ledgers on this node')
        cache_days = sorted(p.name for p in (REAL / 'var' / 'osa_sip' / 'cache' / 'bars1m').glob('*') if p.is_dir())
        bad, n_fills, n_files = [], 0, 0
        for trial in range(TRIALS):
            r = random.Random(trial)
            mode = modes[trial % len(modes)]
            ledgers = sorted((src / mode).glob('*.jsonl'))
            keep = sorted(r.sample(ledgers, r.randint(1, len(ledgers)))) if trial % 3 else ledgers
            with tempfile.TemporaryDirectory() as tmp:
                roots = {s: Path(tmp) / s for s in ('py', 'cpp')}
                for root in roots.values():
                    (root / 'trading' / 'webull' / mode).mkdir(parents=True)
                    for f in keep:
                        shutil.copy(f, root / 'trading' / 'webull' / mode / f.name)
                days = [f.stem for f in keep if len(f.stem) == 10 and f.stem[4] == '-']     # bdate_range days only
                # the fill check: canned 5 minute bars per symbol over the days (some symbols fail, some have none)
                tickers = set()
                for f in keep:
                    for line in f.read_text().splitlines():
                        try:
                            rec = json.loads(line)
                        except ValueError:
                            continue
                        t = (rec.get('intent') or {}).get('ticker') or rec.get('ticker')
                        if t:
                            tickers.add(t)
                canned, frames = {}, {}
                for t in sorted(tickers):
                    roll = r.random()
                    if roll < 0.05:
                        canned[t] = 'canned failure'
                        continue
                    df = bars_5m(t, [d for d in days if d in cache_days]) if roll > 0.1 else None
                    if df is None:
                        continue
                    frames[t] = df
                    et = df.index.tz_convert('America/New_York')
                    canned[t] = [[ts.strftime('%Y-%m-%dT%H:%M:%S'), float(x.Open), float(x.High), float(x.Low), float(x.Close), float(x.Volume)]
                                 for ts, x in zip(et, df.itertuples())]

                def fetch(sym):
                    if isinstance(canned.get(sym), str):
                        raise RuntimeError(canned[sym])
                    return frames.get(sym)
                rdirs = {s: roots[s] / 'screeners' / 'sip' / 'trader' for s in roots}
                py_rows = fillcheck.run(roots['py'], rdirs['py'], mode, days, fetch, 'webull')
                want_fill = {'rows': jsonable(py_rows), 'summary': fillcheck.summary(py_rows)}
                got = run_cpp([('fillcheck.run', {'data_dir': str(roots['cpp']), 'report_dir': str(rdirs['cpp']),
                                                  'mode_dir': str(roots['cpp'] / 'trading' / 'webull' / mode), 'mode': mode, 'days': days,
                                                  'bars': canned})])[0]
                n_fills += len(py_rows)
                if not got['ok']:
                    bad.append((trial, mode, 'fillcheck raised', got.get('error')))
                elif canon(want_fill) != canon(got['result']):
                    gw, gg = want_fill['rows'], got['result']['rows']
                    k = next((i for i, (x, y) in enumerate(zip(gw, gg)) if canon(x) != canon(y)), min(len(gw), len(gg)))
                    bad.append((trial, mode, 'fill rows', len(gw), len(gg), gw[k] if k < len(gw) else want_fill['summary'],
                                gg[k] if k < len(gg) else got['result']['summary']))
                # the page
                st = {'goal_enabled': r.random() < 0.85, 'goal_period': r.choice(['weekly', 'daily', 'monthly', 'yearly', 'odd']),
                      'goal_amount': r.choice([1000.0, 500, 250.5])}
                today = r.choice((days or ['2026-11-17']) + ['2026-11-20'])
                generated = today + r.choice([' 10:15', ' 16:05', ' 19:59'])
                kill = r.choice([None, None, 'daily loss limit', 'OSA_TRADING_DISABLED is set'])
                os.environ['OSA_PUBLIC_FRAGMENTS'] = r.choice(['on', 'on', 'off'])
                head = report.write(rdirs['py'], mode, roots['py'] / 'trading' / 'webull' / mode, datetime.date.fromisoformat(today),
                                    types.SimpleNamespace(**st), kill, generated)
                got = run_cpp([('report.write', {'data_dir': str(roots['cpp']), 'report_dir': str(rdirs['cpp']), 'mode': mode,
                                                 'mode_dir': str(roots['cpp'] / 'trading' / 'webull' / mode), 'today': today, 'settings': st,
                                                 'kill': kill, 'generated': generated})])[0]
                os.environ.pop('OSA_PUBLIC_FRAGMENTS', None)
                if not got['ok']:
                    bad.append((trial, mode, 'report raised', got.get('error')))
                elif canon(jsonable(head)) != canon(got['result']):
                    bad.append((trial, mode, 'head', head, got['result']))
                tp, tc = tree(roots['py']), tree(roots['cpp'])
                n_files += len(tp)
                if sorted(tp) != sorted(tc):
                    bad.append((trial, mode, 'files', sorted(set(tp) ^ set(tc))))
                for name in sorted(set(tp) & set(tc)):
                    if tp[name] != tc[name]:
                        a, b = tp[name].decode('utf-8', 'replace'), tc[name].decode('utf-8', 'replace')
                        k = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
                        bad.append((trial, mode, name, a[max(0, k - 150):k + 150], b[max(0, k - 150):k + 150]))
        print(f"\ntrader page + fill check parity: {TRIALS} runs, {n_fills} fills, {n_files} files, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:3], default=str)[:5000])


if __name__ == '__main__':
    unittest.main()

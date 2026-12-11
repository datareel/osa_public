# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the toxicity score in C++ (cpp/osa_trader/toxicity.h; cpp/bin/osa_trader_rules) with the Python one
(osa_sip/toxicity.py), which stays the development version and the reference:
python3 -m unittest tests.test_trader_toxicity_cpp (from python/osa_sip).
Random list rows (every input, text and number forms, CSV-style 'nan' cells) and news texts, plus every real list
row on this node (read only): the same score, reasons, annotation, day-only rule and list lookup.
"""

from __future__ import annotations

import csv
import dataclasses
import datetime
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import toxicity as X  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

DATA = Path(os.environ.get('OSA_DATA') or Path.home() / 'osa_data')
TODAY = datetime.date(2026, 11, 17)
TEXTS = ['', 'ABC announces $5M registered direct offering', 'files chapter 11', 'receives Nasdaq deficiency notice',
         'ATM program; warrants exercised', 'FDA approval', 'S-1 filed', 'Going Concern doubt', 'reverse stock split 1:20',
         'bankruptcy court', 'Non-compliance letter', '424B5 prospectus']


def a_row(r: random.Random) -> dict:
    row = {}
    for k, vals in (('Price', [None, 0.5, 1.5, 4.0, 12.0, '0.95', 'nan']), ('Close', [None, 0.8, 3.0]),
                    ('Reference_Price', [None, 2.0]), ('Market_Cap', [None, 3.0, 45.0, 250.0, 2e9, '1,200', 'nan', 0]),
                    ('Float_Shares', [None, 1.5, 900.0, 1.5e6, 5e7]), ('Shares_Float', [None, 3e6]),
                    ('High_52W', [None, 143.0, 5.0, 0]), ('High52_Pct', [None, -0.99, -50.0, 0.2]),
                    ('EPS_TTM', [None, -7.43, -0.2, 1.1, 'x']), ('Last_Split_Date', [None, '2026-03-01', '2025-01-01', 'nan', '2026-13-01', '20260301']),
                    ('Last_Split_Factor', [None, '1:100', '1-for-20', '2:1', '1 for 10', '1.2.3:4']),
                    ('Gainer_Change', [None, 0.6, 1.2, '75%', 0.1]), ('Change', [None, 0.55, 2.0, -0.1]),
                    ('Runner_Gain_Pct', [None, 120.0, 30.0]), ('Country', [None, 'USA', 'China', 'Israel', 'nan', '-', 'United States']),
                    ('EDGAR_Business_Country', [None, 'F4']), ('Short_Percent_Of_Float', [None, '', 0.35, 45.0, '31%']),
                    ('News_Hot_Title', [None, r.choice(TEXTS)]), ('Reasons', [None, 'gap up', float('nan')]),
                    ('Tech_Reasons', [None, 'Above VWAP', 'x; toxicity 30 (y)'])):
        v = r.choice(vals)
        if v is not None:
            row[k] = v
    return row


class ToxicityParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_score(self):
        cs = []
        for seed in range(6000):
            r = random.Random(seed)
            row = a_row(r)
            text = r.choice(TEXTS)
            s = TradeSettings()
            for k in ('tox_points_china_small_cap', 'tox_points_high52', 'tox_points_eps_over_price'):
                if hasattr(s, k) and r.random() < 0.3:
                    setattr(s, k, r.choice([0, 25, 60.5]))
            pts = X.points_from(s) if r.random() < 0.6 else None
            sd = jsonable(dataclasses.asdict(s))
            cs.append(('toxicity.score', lambda row=row, text=text, pts=pts: list(X.score(row, text, TODAY, pts)),
                       {'row': row, 'text': text, 'today': str(TODAY), 'points': pts}))
            if seed % 3 == 0:
                cs.append(('toxicity.annotate', lambda row=row, text=text: X.annotate(row, text), {'row': row, 'text': text, 'today': str(datetime.date.today())}))
                s.toxicity_day_only = r.random() < 0.6
                s.toxicity_threshold = r.choice([60, 0, 45.5])
                tox = r.choice([None, 30, 60, 90])
                cs.append(('toxicity.day_only', lambda s=s, tox=tox: X.day_only(s, tox), {'settings': jsonable(dataclasses.asdict(s)), 'tox': tox}))
                cs.append(('toxicity.points_from', lambda s=s: X.points_from(s), {'settings': jsonable(dataclasses.asdict(s))}))
        # every real list row on this node (read only)
        n_real = 0
        for f in sorted((DATA / 'screeners' / 'sip' / 'reports').glob('sip_daytrade_*.csv'))[:40]:
            try:
                with open(f, newline='', encoding='utf-8') as fh:
                    for row in csv.DictReader(fh):
                        row = {k: v for k, v in row.items() if k is not None}
                        cs.append(('toxicity.score', lambda row=row: list(X.score(row, '', TODAY)), {'row': row, 'text': '', 'today': str(TODAY)}))
                        n_real += 1
            except (OSError, UnicodeDecodeError):
                continue
        got = run_cpp([(fn, a) for fn, _, a in cs])
        n = mism = 0
        rep, dist = [], {}
        for (fn, py, a), g in zip(cs, got):
            n += 1
            w = jsonable(py())
            if fn == 'toxicity.score':
                b = f"{(w[0] // 20) * 20}+"
                dist[b] = dist.get(b, 0) + 1
            if not g['ok'] or canon(w) != canon(g['result']):
                mism += 1
                if len(rep) < 6:
                    rep.append(f"{fn}: py={json.dumps(w)[:500]}\n  cpp={json.dumps(g)[:500]}\n  row={json.dumps(a.get('row'))[:500]}")
        # lookup: the list files a night pass reads
        with tempfile.TemporaryDirectory() as tmp:
            files = []
            for k in range(3):
                p = Path(tmp) / f'l{k}.csv'
                with open(p, 'w', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(['Ticker', 'Price', 'Country'])
                    for t in ('abc', ' XYZ', 'LOW', ''):
                        w.writerow([t, str(k), 'China' if k else 'USA'])
                    w.writerow(['SHORT'])
                files.append(str(p))
            files.append(str(Path(tmp) / 'missing.csv'))
            g = run_cpp([('toxicity.lookup', {'paths': files})])[0]
            n += 1
            if not g['ok'] or canon(X.lookup(files)) != canon(g['result']):
                mism += 1
                rep.append(f"lookup: py={X.lookup(files)} cpp={g}")
        print(f"\ntoxicity parity: {n} calls ({n_real} real list rows), {mism} differences; scores {dict(sorted(dist.items()))}",
              file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))


if __name__ == '__main__':
    unittest.main()

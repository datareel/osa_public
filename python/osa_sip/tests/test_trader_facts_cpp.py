# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the stock facts reader in C++ (cpp/osa_trader/facts.h; cpp/bin/osa_trader_rules) with the Python one
(osa_news/facts.py Facts and osa_sip/tox_flags.finviz_facts), which stay the development versions and the reference:
python3 -m unittest tests.test_trader_facts_cpp (from python/osa_sip).
This node's real files (read only) and scratch roots with every file kind (good, broken, wrong types): the same files
picked, the same facts and row fields for the same tickers.
"""

from __future__ import annotations

import csv
import json
import os
import random
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / 'osa_news'))

from osa_news.facts import Facts  # noqa: E402
from osa_sip import tox_flags as TF  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

DATA = Path(os.environ.get('OSA_DATA') or Path.home() / 'osa_data')


def py(data, tickers):
    f = Facts(str(data))
    out = {}
    for t in tickers:
        TF._FACTS.pop(str(Path(data) / 'news'), None)
        out[t] = {'facts': f.get(t), 'finviz': TF.finviz_facts(Path(data) / 'news', t)}
    return {'tickers': out, 'files': f.files(), 'count': len(f.all())}


class FactsParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_facts(self):
        cases = []
        if (DATA / 'news').is_dir():
            tickers = sorted(Facts(str(DATA)).all())[:300] + ['NOPE', 'aapl']
            cases.append((DATA, tickers))
        with tempfile.TemporaryDirectory() as tmp:
            for trial in range(40):
                r = random.Random(trial)
                d = Path(tmp) / f'd{trial}'
                (d / 'news' / 'facts').mkdir(parents=True)
                (d / 'screeners' / 'sip' / 'reports').mkdir(parents=True)
                md = d / r.choice(['var', 'proc']) / 'stock_market_data'
                md.mkdir(parents=True)
                syms = ['ABC', 'XYZ', 'LOW', 'é1']
                if r.random() < 0.8:
                    doc = {'symbols': {s.lower() if r.random() < 0.3 else s: {'market_cap': r.choice([None, 4.5e7, '']), 'country': 'China', 'x': 1}
                                       for s in r.sample(syms, 2)}}
                    (d / 'news' / 'facts' / 'facts.json').write_text(r.choice([json.dumps(doc), '{bad', json.dumps({'symbols': []})]))
                if r.random() < 0.8:
                    with open(d / 'screeners' / 'sip' / 'reports' / 'sip_candidates.csv', 'w', newline='') as fh:
                        w = csv.writer(fh)
                        w.writerow(['Ticker', 'Close', 'Avg_Volume_20', 'Float_Shares', 'Company'])
                        for s in syms:
                            w.writerow([r.choice([s, s.lower(), ' ' + s, '']), r.choice(['1.5', '', '-', 'nan', '2,000']), '12,345', '5%', ' Acme  Corp '])
                for name in ('overview', 'technical', 'ownership'):
                    for k in range(r.randint(0, 2)):
                        p = md / f'finvizelite_{name}_stock_table_2026111{k}.csv'
                        with open(p, 'w', newline='') as fh:
                            w = csv.writer(fh)
                            w.writerow(['No.', 'Ticker', 'Company', 'Market Cap', 'Country', 'Price', '52-Week High', 'Short Float', 'Volume'])
                            for s in syms:
                                w.writerow([1, s, 'Acme, Inc.', r.choice(['45.5', '', '1,200.25']), r.choice(['USA', 'China', '']), '3.2',
                                            r.choice(['-95.5%', '-']), '12%', '100'])
                            if r.random() < 0.2:
                                fh.write('short,row\n')
                        os.utime(p, (1e9 + trial * 10 + k, 1e9 + trial * 10 + k))
                cases.append((d, syms + ['abc']))
            want, reqs = [], []
            for data, tickers in cases:
                want.append(py(data, tickers))
                reqs.append(('facts.lookup', {'data': str(data), 'tickers': tickers}))
            got = run_cpp(reqs)
        mism, rep = 0, []
        for (data, _), w, g in zip(cases, want, got):
            if not g['ok'] or canon(jsonable(w)) != canon(g['result']):
                mism += 1
                if len(rep) < 4:
                    gg = g.get('result') or {}
                    diff = {t: (w['tickers'][t], gg.get('tickers', {}).get(t)) for t in w['tickers']
                            if canon(jsonable(w['tickers'][t])) != canon(gg.get('tickers', {}).get(t))}
                    rep.append(f"{data}: files py={w['files']} cpp={gg.get('files')} count {w['count']} {gg.get('count')}\n  {json.dumps(jsonable(diff))[:900]}")
        print(f"\nfacts parity: {len(cases)} roots ({len(cases[0][1]) if cases else 0} real tickers), {mism} differences", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))


if __name__ == '__main__':
    unittest.main()

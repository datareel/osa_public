# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the entry line's evidence fields in C++ (cpp/osa_trader/evidence.h, pickle.h; cpp/bin/osa_trader_rules)
with the Python ones (osa_sip/employees.py, osa_sip/crowdfunding.py; pickle.load of the SIP run's Yahoo profile disk
cache), which stay the development versions and the reference: python3 -m unittest tests.test_trader_evidence_cpp
(from python/osa_sip). Every real info cache pickle (read only), the real facts / crowdfunding files (read only),
scratch roots and random list rows / records: the same values.
"""

from __future__ import annotations

import json
import math
import os
import pickle
import random
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import crowdfunding as CF, employees as EM  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

REAL = Path(os.environ.get('OSA_EVIDENCE_REAL_DATA', Path.home() / 'osa_data'))


def tables(data) -> dict:
    return {'employees': EM.load_table(data), 'crowdfunding': CF.table(CF.load_cache(data))}


def cell(r):
    return r.choice([None, '', 'True', 'False', True, False, 'true', ' FALSE ', 'x', float('nan'), 12, '1,200', '0', '-3',
                     '45.6', 'nan', 49, 50, 51.0, '1e3'])


class EvidenceParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_real_pickles(self):
        files = []
        for d in EM.info_cache_dirs(REAL):
            files += sorted(str(p) for p in d.glob('*.pkl'))
        if not files:
            self.skipTest('no info cache pickles on this node')
        got = run_cpp([('pickle.load', {'files': files})])[0]['result']
        bad = []
        for f, g in zip(files, got):
            with open(f, 'rb') as fh:
                want = pickle.load(fh)
            if not g['ok'] or canon(want) != canon(g['v']):
                bad.append((f, g.get('error')))
        print(f"\npickle parity: {len(files)} real cache files, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, str(bad[:3]))

    def test_synthetic_pickles(self):
        bad, files = [], []
        with tempfile.TemporaryDirectory() as tmp:
            for n in range(300):
                r = random.Random(n)

                def val(depth=0):
                    k = r.randint(0, 9 if depth < 3 else 6)
                    if k == 0:
                        return None
                    if k == 1:
                        return r.random() < 0.5
                    if k == 2:
                        return r.randint(-2**40, 2**40)
                    if k == 3:
                        return r.random() * 1e6
                    if k == 4:
                        return 'é' * r.randint(0, 3) + 'x' * r.randint(0, 300)
                    if k in (5, 6):
                        return r.randint(-300, 300)
                    if k == 7:
                        return [val(depth + 1) for _ in range(r.randint(0, 4))]
                    if k == 8:
                        return {f"k{i}": val(depth + 1) for i in range(r.randint(0, 4))}
                    return tuple(val(depth + 1) for _ in range(r.randint(0, 3)))
                shared = [1, 2, {'a': 3}]
                doc = {'symbol': 'ABC', 'fetched': r.random() * 2e9, 'value': {'x': val(), 'shared1': shared, 'shared2': shared}}
                f = Path(tmp) / f"{n}.pkl"
                with open(f, 'wb') as fh:
                    pickle.dump(doc, fh, protocol=r.choice([2, 3, 4, 5]))
                files.append(str(f))
            got = run_cpp([('pickle.load', {'files': files})])[0]['result']
            for f, g in zip(files, got):
                with open(f, 'rb') as fh:
                    want = pickle.load(fh)
                if not g['ok'] or canon(want) != canon(g['v']):
                    bad.append((f, g.get('error')))
        self.assertEqual(len(bad), 0, str(bad[:3]))

    def test_tables(self):
        bad = []
        roots = [REAL] if (REAL / 'news' / 'facts').is_dir() else []
        with tempfile.TemporaryDirectory() as tmp:
            for n in range(60):
                r = random.Random(n + 7)
                root = Path(tmp) / str(n)
                (root / 'news' / 'facts').mkdir(parents=True)
                syms = {}
                for i in range(r.randint(0, 30)):
                    rec = {}
                    if r.random() < 0.8:
                        rec['employees'] = cell(r)
                    if r.random() < 0.5:
                        rec['employees_as_of'] = r.choice([1.7e9, '1.7e9', None, 0, 'x'])
                    if r.random() < 0.5:
                        rec['_as_of'] = r.choice([1.6e9, None])
                    if r.random() < 0.3:
                        rec['employees_from'] = r.choice(['sec', '', None])
                    syms[r.choice(['abc', 'ABC', 'xyz', f"s{i}"])] = rec if r.random() > 0.05 else 'bad'
                (root / 'news' / 'facts' / 'facts.json').write_text(json.dumps({'symbols': syms}) if r.random() > 0.05 else '[')
                ciks = {str(c): {'crowdfunded': r.choice([True, False, None, 'yes']), 'forms': r.choice([['C', '1-A'], [], 'x']),
                                 'first': r.choice(['2020-01-01', '', None]), 'last': r.choice(['2024-02-02', None]),
                                 'as_of': '2026-11-01'} for c in range(5)}
                tick = {r.choice(['abc', 'XYZ', f"t{i}"]): r.choice([0, 1, 2, 9, '3']) for i in range(8)}
                (root / 'news' / 'facts' / 'crowdfunding.json').write_text(json.dumps({'ciks': ciks, 'tickers': tick}))
                info = root / 'var' / 'osa_sip' / 'cache' / 'info'
                info.mkdir(parents=True)
                for i in range(r.randint(0, 5)):
                    with open(info / f"{r.choice(['ABC', 'q', 'S1'])}{i}.pkl", 'wb') as fh:
                        pickle.dump({'fetched': r.random() * 1.8e9, 'symbol': r.choice(['abc', None, 'S1']),
                                     'value': {'fullTimeEmployees': cell(r)}}, fh, protocol=4)
                roots.append(root)
            cs = [('evidence.table', {'data': str(d)}) for d in roots]
            want = [tables(d) for d in roots]
            got = run_cpp(cs)
        for c, w, g in zip(cs, want, got):
            if not g['ok'] or canon(w) != canon(g['result']):
                bad.append((c, canon(w)[:300], canon(g.get('result'))[:300]))
        print(f"\nevidence table parity: {len(cs)} roots, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, str(bad[:2])[:2000])

    def test_fields(self):
        r = random.Random(5)
        erec = {'symbols': {'ABC': [12, 'facts_yahoo', '2026-10-01'], 'XYZ': ['12', 'x', 3], 'Q': [], 'B': [True, 's', 'd'],
                            'F': [55.5, 'facts_sec', '']}}
        crec = {'symbols': {'ABC': [True, 'C,1-A', '2020', '2024', 'd'], 'XYZ': ['yes', 1, None], 'Q': []}}
        calls, want = [], []
        for _ in range(3000):
            row = {}
            for k in ('Employees', 'Employees_Source', 'Tiny_Staff', 'Tiny_Lab', 'Crowdfunded_Origin', 'Crowdfunding_Forms',
                      'Crowdfunding_First', 'Crowdfunding_Last', 'Sector', 'Industry', 'Ticker'):
                if r.random() < 0.3:
                    row[k] = cell(r) if k not in ('Sector', 'Industry', 'Ticker') else r.choice(
                        ['Healthcare', ' healthcare ', 'Biotechnology', 'Drug Manufacturers - General', 'Tech', None, 'ABC', 'XYZ'])
            ticker = r.choice(['', 'ABC', 'XYZ', 'Q', 'B', 'F', 'abc'])
            settings = r.choice([{}, {'tiny_staff_max_employees': 20}, {'tiny_staff_max_employees': True},
                                 {'tiny_staff_max_employees': 60.9}, {'tiny_staff_max_employees': '10'}])
            calls.append({'row': row, 'ticker': ticker, 'settings': settings})
            want.append([EM.ledger_fields(row, ticker, erec, EM.max_of(settings)), CF.ledger_fields(row, ticker, crec)])
        got = run_cpp([('evidence.fields', {'calls': calls, 'employees_record': erec, 'crowdfunding_record': crec})])[0]['result']
        bad = [(c, w, g) for c, w, g in zip(calls, want, got) if canon(w) != canon(g)]
        print(f"\nevidence fields parity: {len(calls)} rows, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, str(bad[:3])[:2000])


if __name__ == '__main__':
    unittest.main()

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The nightly fast 3x ETF list in C++ (osa_sip_run --etf-list, cpp/osa_sip_run/sip_run_etf_list.h) against
etf_policy.build_file, which stays the reference: python3 -m unittest tests.test_etf_list_cpp (from python/osa_sip).

  synthetic   seeded bars for the whole pool (thin and missing histories, zero opens and closes, string numbers,
              unsorted days), many seeds and params (floors, etf_max, lookbacks, an etf_max that splits a pair),
              names that are and are not 3x funds: every field equal
  real        $OSA_ETF_LIST_BARS (feed lines, e.g. one osa_fetch bars call over the pool): every cut-off day equal
  gate        the switch: cpp writes the C++ document on a match, the Python one on an error
"""

import datetime
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import etf_class, etf_policy, model_params, run_parity  # noqa: E402

built = unittest.skipUnless(run_parity.BINARY.exists(), 'osa_prod not built (osa_sip_run)')
NOW = datetime.datetime(2026, 11, 6, 20, 30, 5, tzinfo=datetime.timezone(datetime.timedelta(hours=-5)))


def params(**over):
    p = dict(model_params.DEFAULTS['sip'])
    p.update(over)
    return p


def synthetic(seed, pool, sessions=40):
    rng = random.Random(seed)
    out = {}
    for t in pool:
        if rng.random() < 0.08:
            continue                                        # no bars at all
        n = sessions if rng.random() > 0.1 else rng.randint(0, 12)
        px = rng.uniform(5, 150)
        vol = rng.choice([2e5, 2e6, 3e7])
        bars = []
        day = datetime.date(2026, 9, 1)
        for i in range(n):
            while day.weekday() >= 5:
                day += datetime.timedelta(days=1)
            o = round(px * (1 + rng.gauss(0, 0.02)), 2)
            c = round(o * (1 + rng.gauss(0, rng.choice([0.01, 0.04, 0.08]))), 2)
            h, low = round(max(o, c) * (1 + abs(rng.gauss(0, 0.02))), 2), round(min(o, c) * (1 - abs(rng.gauss(0, 0.02))), 2)
            b = {'k': 'd', 's': t, 'd': day.isoformat(), 'o': o, 'h': h, 'l': low, 'c': c, 'v': float(int(vol * rng.uniform(0.3, 2)))}
            r = rng.random()
            if r < 0.01:
                b['o'] = 0.0
            elif r < 0.02:
                b['c'] = 'nan'
            elif r < 0.03:
                b['v'] = str(b['v'])
            bars.append(b)
            px, day = c if c > 0 else px, day + datetime.timedelta(days=1)
        rng.shuffle(bars) if rng.random() < 0.2 else None
        out[t] = sorted(bars, key=lambda b: b['d'])
    return out


@built
class Twin(unittest.TestCase):
    def check(self, bars, p, names):
        doc = etf_policy.build_file(bars, p, NOW, names, 'test')
        other = etf_policy.cpp_doc(bars, p, names, doc['generated'], doc['generated_epoch'], 'test')
        d = etf_policy.doc_diff(json.loads(json.dumps(doc)), other)
        self.assertEqual(d, [], {k: (doc['etfs'].get(k.split('.')[1]), other['etfs'].get(k.split('.')[1]))
                                 for k in d[:2] if k.startswith('etfs.')})
        return doc

    def test_synthetic(self):
        base = params()
        pool = list(base['etf_pool_3x'])
        selected = set()
        for seed in range(30):
            rng = random.Random(seed)
            p = params(etf_max=rng.choice([1, 3, 6, 11]), etf_lookback=rng.choice([5, 10]),
                       etf_norm_lookback=rng.choice([10, 20]), etf_min_atr_pct=rng.choice([1, 4]),
                       etf_min_intraday_range_pct=rng.choice([1, 3.5]), etf_min_avg_volume=rng.choice([0, 1_000_000]),
                       etf_min_dollar_volume=rng.choice([0, 100_000_000]))
            names = {t: (f"Direxion Daily {t} Bull 3X Shares" if rng.random() < 0.7 else f"ProShares Ultra {t} 2x")
                     for t in pool if rng.random() < 0.6}
            doc = self.check(synthetic(seed, pool), p, names)
            selected.update(doc['selected'])
        self.assertGreater(len(selected), 5)

    @unittest.skipUnless(os.environ.get('OSA_ETF_LIST_BARS'), 'OSA_ETF_LIST_BARS (real pool bars) not set')
    def test_real_every_cutoff(self):
        allbars = etf_policy.bars_from_lines(Path(os.environ['OSA_ETF_LIST_BARS']).read_text().splitlines())
        days = sorted({b['d'] for v in allbars.values() for b in v})
        p = params()
        names = etf_policy.profile_names(Path(os.path.expanduser('~/osa_data')))
        n = 0
        for day in days[-(int(os.environ.get('OSA_ETF_LIST_DAYS', '30'))):]:
            cut = {t: [b for b in v if b['d'] <= day] for t, v in allbars.items()}
            self.check(cut, p, names)
            n += 1
        print(f"\nreal ETF list: {n} cut-off days equal")


@built
class Gate(unittest.TestCase):
    def test_switch_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(etf_policy.engine(root, env={})[0], 'python')
            p = params()
            bars = synthetic(99, p['etf_pool_3x'])
            doc = etf_policy.build_file(bars, p, NOW, {}, 'test')
            with mock.patch.dict(os.environ, {'OSA_SIP_ETF_LIST': 'cpp'}):
                got = etf_policy.cpp_gate(doc, bars, p, {}, root)
                self.assertEqual(etf_policy.doc_diff(json.loads(json.dumps(doc)), got), [])
                got = etf_policy.cpp_gate(doc, bars, p, {}, root, binary=root / 'missing')
                self.assertIs(got, doc)
            lines = [json.loads(x) for x in (root / etf_policy.VAR_DIR / 'etf_list_parity.jsonl').read_text().splitlines()]
            self.assertEqual([x['published'] for x in lines], ['cpp', 'python'])


if __name__ == '__main__':
    unittest.main()

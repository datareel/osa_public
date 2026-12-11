# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The ETF / leverage classifier (osa_sip/etf_class.py) and its C++ twin (cpp/osa_sip_run/sip_run_etf.h)."""
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_sip import etf_class  # noqa: E402

HERE = Path(__file__).resolve().parent
CASES = json.loads((HERE / 'data' / 'etf_class_cases.json').read_text())['cases']
from osa_sip import prod_bin  # noqa: E402
BINARY = prod_bin.prod_bin('osa_sip_run')
PROFILE_DIR = Path('~/osa_data/var/stock_market_data').expanduser()


def _cpp(cases, overrides):
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / 'cases.json'
        f.write_text(json.dumps({'cases': cases, 'overrides': overrides}))
        out = subprocess.run([str(BINARY), '--etf-classify', str(f)], capture_output=True, text=True, check=True).stdout
    return [json.loads(line) for line in out.splitlines() if line.strip()]


class ClassifyTest(unittest.TestCase):
    def setUp(self):
        self.ov = etf_class.load_overrides()

    def test_cases(self):
        for c in CASES:
            with self.subTest(ticker=c['ticker'], company=c['company']):
                r = etf_class.classify(c['ticker'], c['company'], c['industry'], self.ov)
                self.assertEqual(r['etf'], c['etf'])
                self.assertAlmostEqual(r['leverage'], c['leverage'])
                self.assertEqual(r['inverse'], c['inverse'])

    def test_2x_is_not_3x(self):
        for name in ('ProShares Ultra QQQ', 'Direxion Daily NVDA Bull 2X ETF', 'GraniteShares 2x Long COIN Daily ETF',
                     'Direxion Daily Gold Miners Index Bull 2X ETF', 'ProShares UltraShort S&P500 -2x Shares'):
            self.assertEqual(etf_class.classify('X', name, etf_class.ETF_INDUSTRY)['leverage'], 2.0, name)

    def test_factor_sign(self):
        r = etf_class.classify('X', 'MicroSectors Gold Miners -3X Inverse Leveraged ETNs', 'Exchange Traded Fund')
        self.assertEqual(r['factor'], -3.0)
        self.assertTrue(r['leveraged'])
        self.assertEqual(etf_class.classify('X', 'Vanguard Total Stock Market ETF', 'Exchange Traded Fund')['factor'], 1.0)

    def test_overrides(self):
        ov = etf_class.normalize_overrides({'_c': 'x', 'zzz': {'leverage': 2, 'inverse': True, 'note': 'n'},
                                            'BAD': {'leverage': 'x'}, 'NEG': {'leverage': -1}})
        self.assertEqual(set(ov), {'ZZZ'})
        r = etf_class.classify('zzz', 'Some Fund', '', ov)
        self.assertEqual((r['etf'], r['leverage'], r['inverse'], r['source']), (True, 2.0, True, 'override'))
        self.assertEqual(etf_class.load_overrides('/no/such/file.json'), {})
        self.assertIn('RFIX', self.ov)

    def test_model_allows(self):
        two = etf_class.classify('QLD', 'ProShares Ultra QQQ 2x Shares', 'Exchange Traded Fund')
        unk = etf_class.classify('MST', 'Defiance Leveraged Long Income MSTR ETF', 'Exchange Traded Fund')
        inv = etf_class.classify('SH', 'ProShares Short S&P500 -1x Shares', 'Exchange Traded Fund')
        self.assertTrue(etf_class.model_allows(two, 2, True)[0])
        self.assertFalse(etf_class.model_allows(two, 1, True)[0])
        self.assertFalse(etf_class.model_allows(unk, 3, True)[0])
        self.assertFalse(etf_class.model_allows(inv, 1, False)[0])
        self.assertTrue(etf_class.model_allows(etf_class.classify('AAPL', 'Apple Inc', 'Consumer Electronics'), 1, False)[0])


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class TwinTest(unittest.TestCase):
    """The C++ classifier gives the Python answers (every field)."""

    def check(self, cases, ov):
        cpp = _cpp(cases, ov)
        self.assertEqual(len(cpp), len(cases))
        for c, got in zip(cases, cpp):
            want = etf_class.classify(c['ticker'], c['company'], c['industry'], ov)
            self.assertEqual(got, want, c)

    def test_cases(self):
        self.check(CASES, etf_class.load_overrides())

    def test_saved_profile_table(self):
        files = sorted(PROFILE_DIR.glob('finvizelite_profile_stock_table_*.csv')) if PROFILE_DIR.is_dir() else []
        if not files:
            self.skipTest('no saved profile table')
        with files[-1].open(newline='', encoding='utf-8') as fh:
            rows = [{'ticker': r['Ticker'], 'company': r.get('Company', ''), 'industry': r.get('Industry', '')}
                    for r in csv.DictReader(fh)]
        self.check(rows, etf_class.load_overrides())


if __name__ == '__main__':
    unittest.main()

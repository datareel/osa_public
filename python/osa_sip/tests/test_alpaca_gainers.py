# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the Alpaca SIP gainers scan (osa_sip/alpaca_gainers.py): python3 -m unittest tests.test_alpaca_gainers
"""
import datetime
import io
import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent / 'osa_news'))

import pandas as pd  # noqa: E402

from osa_sip import alpaca_gainers as A  # noqa: E402
from osa_sip.config import Paths, Settings  # noqa: E402

TODAY = '2026-11-02'


def snap(last, prev_close, daily_day='2026-10-30', trade_day=TODAY, bid=None, ask=None, daily_close=None):
    """A snapshot before the open: the daily bar is the last session's (10/30), unless daily_day says otherwise."""
    bid = bid if bid is not None else last * 0.998
    ask = ask if ask is not None else last * 1.002
    return {'latestTrade': {'p': last, 't': f'{trade_day}T10:00:00Z'},
            'latestQuote': {'bp': bid, 'ap': ask},
            'dailyBar': {'c': daily_close if daily_close is not None else prev_close, 't': f'{daily_day}T04:00:00Z'},
            'prevDailyBar': {'c': prev_close * 0.9, 't': '2026-10-29T04:00:00Z'}}


class Opener:
    """urlopen stand-in: assets, snapshots and bars answers; counts the snapshot requests."""

    def __init__(self, assets, snaps, bars):
        self.assets, self.snaps, self.bars, self.snapshot_calls = assets, snaps, bars, 0

    def __call__(self, req, timeout=None):
        url = req.full_url
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if '/v2/assets' in url:
            body = self.assets
        elif '/snapshots' in url:
            self.snapshot_calls += 1
            body = {s: self.snaps[s] for s in q['symbols'][0].split(',') if s in self.snaps}
        else:
            body = {'bars': {s: self.bars.get(s, []) for s in q['symbols'][0].split(',') if s in self.bars},
                    'next_page_token': None}

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return Resp(json.dumps(body).encode())


class Keys:
    def get(self, name):
        return 'k' if name in ('APCA_API_KEY_ID', 'APCA_API_SECRET_KEY') else None


class MoversTest(unittest.TestCase):
    def test_reference_close_and_filters(self):
        snaps = {'INLF': snap(0.2385, 0.185),                          # sub-$1, +29% on the 10/30 close
                 'WIDE': snap(2.0, 1.0, bid=1.5, ask=2.5),             # +100% but a 50% spread
                 'OLD': snap(3.0, 1.0, trade_day='2026-10-30'),        # no trade today
                 'FLAT': snap(10.0, 9.95),                             # +0.5%
                 'DAY': snap(6.0, 5.0, daily_day=TODAY, daily_close=5.5)}   # today's bar: against prevDailyBar 4.5
        got = A.movers(snaps, TODAY, 'pre', 0.01, 5.0, 0.02)
        self.assertEqual([g[1] for g in got], ['DAY', 'INLF'])
        self.assertAlmostEqual(got[0][0], 6.0 / 4.5 - 1)
        self.assertAlmostEqual(got[1][0], 0.2385 / 0.185 - 1)
        post = A.movers({'DAY': snaps['DAY']}, TODAY, 'post', 0.01, 5.0, 0.02)     # after hours: today's close
        self.assertAlmostEqual(post[0][0], 6.0 / 5.5 - 1)
        self.assertEqual(A.movers(snaps, TODAY, 'pre', 1.0, 5.0, 0.02)[0][1], 'DAY')   # the $1 floor drops INLF
        self.assertEqual(len(A.movers(snaps, TODAY, 'pre', 0.01, 0, 0.02)), 3)        # no spread check: WIDE too
        # a symbol back after a year (11/02 CASK +2,842% on a 2025-09-19 bar): no previous close, skipped
        old = snap(17.59, 1.0, daily_day=TODAY, daily_close=17.59)
        old['prevDailyBar'] = {'c': 0.6, 't': '2025-09-19T04:00:00Z'}
        self.assertEqual(A.movers({'CASK': old}, TODAY, 'regular', 0.01, 0, 0.02), [])
        self.assertEqual(len(A.movers({'MON': snap(2.0, 1.0, daily_day='2026-10-30')}, TODAY, 'pre', 0.01, 0, 0.02)), 1)

    def test_merge_keeps_finviz_rows_and_adds_the_rest(self):
        fv = pd.DataFrame([{'Ticker': 'CLRO', 'Change': 0.44, 'Sector': 'Tech', 'Source': 'Finviz gainers'}])
        al = pd.DataFrame([{'Ticker': 'CLRO', 'Change': 0.67, 'Source': 'Alpaca SIP gainers'},
                           {'Ticker': 'INLF', 'Change': 0.29, 'Source': 'Alpaca SIP gainers'}])
        m = A.merge(fv, al)
        self.assertEqual(list(m['Ticker']), ['CLRO', 'INLF'])
        self.assertAlmostEqual(m.loc[0, 'Change'], 0.67)
        self.assertEqual(m.loc[0, 'Sector'], 'Tech')
        self.assertEqual(m.loc[1, 'Source'], 'Alpaca SIP gainers')
        self.assertIs(A.merge(fv, pd.DataFrame()), fv)
        self.assertEqual(list(A.merge(pd.DataFrame(), al)['Ticker']), ['CLRO', 'INLF'])


class PriceFloorTest(unittest.TestCase):
    def test_gainers_floor(self):
        """A session gainer is listed down to gainers_min_price (1.00 by default: as before); other rows keep
        min_price."""
        from osa_sip import daytrade
        s = Settings()
        self.assertEqual(daytrade.price_floor({'Gainer_Change': 0.29}, s), 1.0)
        s = Settings(gainers_min_price=0.01)
        self.assertEqual(daytrade.price_floor({'Gainer_Change': 0.29}, s), 0.01)
        self.assertEqual(daytrade.price_floor({}, s), 1.0)


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = Paths(Path(self.tmp.name))
        assets = [{'symbol': 'INLF', 'name': 'INLIF Ltd', 'exchange': 'NASDAQ', 'tradable': True},
                  {'symbol': 'THIN', 'name': 'Thin Co', 'exchange': 'NASDAQ', 'tradable': True},
                  {'symbol': 'OTCX', 'name': 'Otc Co', 'exchange': 'OTC', 'tradable': True},
                  {'symbol': 'ABCDW', 'name': 'ABCD Corp Warrants', 'exchange': 'NASDAQ', 'tradable': True}]
        snaps = {'INLF': snap(0.2385, 0.185), 'THIN': snap(2.0, 1.0), 'OTCX': snap(5.0, 1.0),
                 'ABCDW': snap(0.5, 0.1)}
        bars = {'INLF': [{'v': 5e6, 'vw': 0.23, 'c': 0.23}], 'THIN': [{'v': 1000, 'vw': 2.0, 'c': 2.0}]}
        self.opener = Opener(assets, snaps, bars)

    def tearDown(self):
        self.tmp.cleanup()

    def test_scan(self):
        now = datetime.datetime(2026, 11, 2, 5, 0)
        df = A.scan(Settings(alpaca_gainers=True), self.paths, now, 'pre', opener=self.opener, secrets=Keys())
        self.assertEqual(list(df['Ticker']), ['INLF'])          # OTC and warrants never scanned, THIN too thin
        self.assertEqual(df.loc[0, 'Source'], 'Alpaca SIP gainers')
        self.assertGreater(df.loc[0, 'Dollar_Volume'], 1e6)
        cache = Path(self.tmp.name) / 'var' / 'osa_sip' / 'cache' / 'alpaca_assets.json'
        self.assertEqual(sorted(a['symbol'] for a in json.loads(cache.read_text())), ['INLF', 'THIN'])
        snap = json.loads((self.paths.sip / 'gainers' / 'alpaca_gainers.json').read_text())   # the cockpit's view
        self.assertEqual(snap['phase'], 'pre')
        self.assertEqual({r['Ticker']: r['Passed'] for r in snap['rows']}, {'INLF': True, 'THIN': False})

    def test_losers_per_session(self):
        """The biggest losers of the session in their own file (and the day's history copy), the same filters."""
        snaps = {'INLF': snap(0.2385, 0.185), 'THIN': snap(2.0, 1.0), 'DROP': snap(0.5, 1.0), 'DIP': snap(9.0, 10.0),
                 'OTCX': snap(1.0, 5.0)}
        assets = [{'symbol': s, 'name': s + ' Inc', 'exchange': 'NASDAQ', 'tradable': True} for s in
                  ('INLF', 'THIN', 'DROP', 'DIP')] + [{'symbol': 'OTCX', 'name': 'Otc', 'exchange': 'OTC', 'tradable': True}]
        bars = {s: [{'v': 5e6, 'vw': 1.0, 'c': 1.0}] for s in ('INLF', 'DROP', 'DIP')}
        down = A.movers(snaps, TODAY, 'pre', 0.01, 5.0, 0.02, down=True)
        self.assertEqual([m[1] for m in down], ['OTCX', 'DROP', 'DIP'])           # the biggest drop first (-80, -50, -10 %)
        now = datetime.datetime(2026, 11, 2, 10, 0)
        A.scan(Settings(alpaca_gainers=True), self.paths, now, 'regular', opener=Opener(assets, snaps, bars),
               secrets=Keys())
        base = Path(self.tmp.name) / 'screeners' / 'sip' / 'losers'
        doc = json.loads((base / 'alpaca_losers_regular.json').read_text())
        self.assertEqual([(r['Rank'], r['Ticker'], r['Session']) for r in doc['rows']],
                         [(1, 'DROP', 'regular'), (2, 'DIP', 'regular')])              # no OTC
        self.assertIn('Toxicity', doc['rows'][0])
        self.assertTrue((base / 'history' / '2026-11-02' / 'alpaca_losers_regular.json').exists())
        self.assertTrue((Path(self.tmp.name) / 'screeners' / 'sip' / 'gainers' / 'history' / '2026-11-02' /
                         'alpaca_gainers_regular.json').exists())
        self.assertFalse(A.movers({'X': snap(9.0, 10.0)}, TODAY, 'pre', 0.01, 5.0, 0.2, down=True))   # -10 % < 20 %

    def test_off_and_failure(self):
        now = datetime.datetime(2026, 11, 2, 5, 0)
        self.assertTrue(A.scan(Settings(), self.paths, now, 'pre', opener=self.opener, secrets=Keys()).empty)

        def broken(req, timeout=None):
            raise OSError('network down')
        self.assertTrue(A.scan(Settings(alpaca_gainers=True), self.paths, now, 'pre', opener=broken,
                               secrets=Keys()).empty)


if __name__ == '__main__':
    unittest.main()

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA FAM long holds end to end on synthetic bars and company profiles: the top 10, plans, watch lists, files."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_hold'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_hold', 'tests'))

import hold_fakes as F  # noqa: E402
from osa_fam import longhold_cli  # noqa: E402
from osa_fam.longhold import FamModel, FamSettings  # noqa: E402
from osa_hold.run import Runner  # noqa: E402

# Offline: the tests never reach a live data feed, the broker or the website with the user's own keys
for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)


def settings(**kw):
    return FamSettings(pool_source='seed', split_calendar=False, min_market_cap=0, **kw)


class LongHoldTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        wl = self.root / 'profiles' / 'openstock' / 'watchlists'
        wl.mkdir(parents=True)
        (wl / 'tech.txt').write_text('# NAME:Tech Stocks\nAAPL INTC JNJ\n')
        seed = self.root / 'seed.txt'
        seed.write_text(' '.join(t for t in F.STOCKS if t not in ('SPY', 'AAPL', 'JNJ')))
        import osa_hold.universe as U
        self._seed = U.seed_table.__defaults__
        U.seed_table.__defaults__ = (seed,)
        self._token = os.environ.pop('FINVIZ_AUTH_TOKEN', None)

    def tearDown(self):
        import osa_hold.universe as U
        U.seed_table.__defaults__ = self._seed
        if self._token is not None:
            os.environ['FINVIZ_AUTH_TOKEN'] = self._token
        shutil.rmtree(self.root, ignore_errors=True)

    def reports(self):
        return self.root / 'screeners' / 'fam' / 'reports'

    def run_once(self, now=F.NOW, follow=False, **kw):
        provider = F.HoldProvider(now=now, **kw)
        runner = Runner(FamModel(settings()), self.root, provider, now)
        return (runner.follow_run() if follow else runner.run()), provider

    def test_top_list_plans_reports_and_watch_lists(self):
        res, provider = self.run_once()
        self.assertIn('PG', res.picks)
        cand = pd.read_csv(self.reports() / 'fam_candidates.csv')
        rating = dict(zip(cand['Ticker'], cand['Rating']))
        self.assertEqual(rating['INTC'], 'AVOID')                  # poor fundamentals
        self.assertEqual(rating['SMCI'], 'WATCH')                  # overheated
        self.assertNotIn('AAPL', rating)                           # a watch list stock is not in the pool
        top = pd.read_csv(self.reports() / 'fam_top10.csv')
        self.assertTrue(set(top['Rating']) <= {'BUY', 'ACCUMULATE'}, top)
        for r in top.to_dict(orient='records'):
            self.assertTrue(r['Stop'] < r['Add_2'] < r['Add_1'] < r['Entry_Low'] < r['Entry_High'] < r['Sell_1']
                            < r['Sell_2'] < r['Sell_3'], r)
            self.assertEqual(r['Stop_Rule'], 'weekly_close')
            eta = [pd.Timestamp(r[f'Sell_{i}_ETA']) for i in (1, 2, 3)]
            self.assertTrue(eta[0] < eta[1] < eta[2] <= pd.Timestamp(r['Max_Hold']))
        book = json.loads((self.reports() / 'fam_plans.json').read_text())
        self.assertEqual(len(book['active']['PG']['reviews']), 4)
        page = (self.reports() / 'fam_top10.inc.html').read_text()
        pub = (self.reports() / 'fam_top10_public.inc.html').read_text()   # the open site's copy: OSA values only
        self.assertIn('Every analyzed stock', pub)
        for r in top.to_dict(orient='records'):
            self.assertIn(r['Ticker'], pub)
            for key in ('Price', 'Market_Cap', 'Forward_PE'):
                v = r.get(key)
                if isinstance(v, float) and v == v and v >= 1:
                    self.assertNotIn(f"{v:,.2f}", pub, key)
        for text in ('Market cap', 'Fwd P/E', 'Weekly RSI', '<img', 'ticker.php', '>Price<'):
            self.assertNotIn(text, pub)
        for text in ('Long holds', 'Average down 2', 'weekly close', 'Fundamentals report', 'OSA FAM'):
            self.assertIn(text, page)
        self.assertNotIn('AAPL', page)
        # the company reports: every shown stock, the summary only the public ones
        for t in ('PG', 'AAPL', 'INTC'):
            self.assertTrue((self.root / 'fam' / t / f'{t}.html').exists(), t)
        summary = pd.read_csv(self.root / 'fam' / 'summary_reports' / 'fam_summary.csv')
        self.assertIn('PG', set(summary['Ticker']))
        self.assertFalse({'AAPL', 'INTC', 'JNJ'} & set(summary['Ticker']))
        # the watch list, under its profile
        wl = self.root / 'profiles' / 'openstock' / 'reports' / 'fam'
        html = (wl / 'tech.inc.html').read_text()
        self.assertIn('Tech Stocks', html)
        self.assertIn('../../../../fam/AAPL/AAPL.html', html)
        lists = json.loads((wl / 'watchlists.json').read_text())
        self.assertEqual(lists['lists'][0]['tickers'], ['AAPL', 'INTC', 'JNJ'])
        self.assertTrue((self.root / 'var' / 'osa_fam' / 'fundamentals' / 'PG.json').exists())
        self.assertTrue(any(c[0] == 'info' for c in provider.calls))

        # the next day: the fundamentals come from the cache, the plans are kept
        res2, provider2 = self.run_once(F.NOW + pd.Timedelta(days=3))
        self.assertFalse(any(c[0] == 'info' for c in provider2.calls))
        book2 = json.loads((self.reports() / 'fam_plans.json').read_text())
        self.assertEqual(book2['active']['PG']['issued'], book['active']['PG']['issued'])

    def test_follow_run_and_weekly_stop(self):
        self.run_once()
        plan = json.loads((self.reports() / 'fam_plans.json').read_text())['active']['PG']
        self.assertEqual(plan['status'], 'OPEN')
        # Monday: an hour trades far under the stop, but the stop needs a weekly close
        monday = pd.Timestamp('2026-10-26 15:00', tz='America/New_York')
        low = plan['current_stop'] * 0.9
        hours = F.hourly_path(pd.Timestamp('2026-10-26 09:30', tz='America/New_York'),
                              [plan['entry_high'], low, plan['entry_high']])
        res, _ = self.run_once(monday, follow=True, hourly={'PG': hours})
        plan = json.loads((self.reports() / 'fam_plans.json').read_text())['active']['PG']
        self.assertEqual(plan['status'], 'OPEN')
        self.assertEqual(pd.Timestamp(plan['checked']), monday)    # the hours were read
        self.assertTrue(plan['adds'][0]['filled'])                 # and the average-down levels filled
        summary = json.loads((self.reports() / 'fam_summary.json').read_text())
        self.assertEqual(summary['kind'], 'follow')

    def test_warnings(self):
        m = FamModel(settings())
        last = {'time': '2026-10-23T16:00:00-04:00', 'close': 100.0, 'to200': 1.5, 'weekly_rsi': 86, 'cross': 2,
                'week_time': '2026-10-23T16:00:00-04:00', 'week_close': 100.0, 'below_w50': True, 'w50': 105.0,
                'fund': 62.0, 'toxic': False}
        row = {'Product': 'X', 'Price': 100.0, '_last': last}
        plan = {'targets': [{'hit': True}], 'meta': {'fund': 90.0}}
        got = {w['code']: w['level'] for w in m.warnings(row, plan, {'spy': {'close': 90, 'sma200': 100}}, F.NOW)}
        self.assertEqual(got, {'below_w50': 'SELL', 'stretched': 'TRIM', 'weekly_rsi': 'TRIM', 'death_cross': 'WATCH',
                               'fundamentals': 'TRIM', 'market_weak': 'WATCH'})
        last.update(fund=35.0, toxic=True, below_w50=False, to200=1.0, weekly_rsi=50, cross=None)
        got = {w['code']: w['level'] for w in m.warnings(row, None, {}, F.NOW)}
        self.assertEqual(got, {'toxic': 'SELL', 'fundamentals': 'SELL'})

    def test_usage(self):
        code = longhold_cli.main(['--data-dir', str(self.root), '--follow', '--watchlists-only'],
                                 provider=F.HoldProvider())
        self.assertEqual(code, 64)
        self.assertEqual(longhold_cli.main(['--data-dir', str(self.root), 'bad!'], provider=F.HoldProvider()), 64)


if __name__ == '__main__':
    unittest.main()

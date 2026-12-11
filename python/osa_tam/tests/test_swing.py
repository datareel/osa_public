# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA TAM swing trades end to end on synthetic bars: the top 10, plans followed across runs, watch lists, files."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_hold', 'tests'))

from osa_tam import swing_cli  # noqa: E402
from osa_tam.swing import TamModel  # noqa: E402
import hold_fakes as F  # noqa: E402

# Offline: the tests never reach a live data feed, the broker or the website with the user's own keys
for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)


def run(root, now=F.NOW, args=(), **kw):
    provider = F.HoldProvider(now=now, **kw)
    return swing_cli.main(['--data-dir', str(root), '--log-level', 'ERROR', '--pool-source', 'seed', *args],
                          provider=provider, now=now), provider


class SwingTradeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        wl = self.root / 'profiles' / 'openstock' / 'watchlists'
        (wl / 'archive').mkdir(parents=True)
        (wl / 'tech.txt').write_text('# NAME:Tech Stocks\n# PROC:YES\nAAPL\nNVDA, INTC  # comment\nNOPE\nbad!one\n')
        (wl / 'old.txt').write_text('# PROC:NO\nMSFT\n')
        (wl / 'archive' / 'gone.txt').write_text('KO\n')
        seed = self.root / 'seed.txt'
        seed.write_text(' '.join(t for t in F.STOCKS if t != 'SPY'))
        import osa_hold.universe as U
        self._seed = U.SEED_FILE
        U.SEED_FILE = seed
        U.seed_table.__defaults__ = (seed,)

    def tearDown(self):
        import osa_hold.universe as U
        U.SEED_FILE = self._seed
        U.seed_table.__defaults__ = (self._seed,)
        shutil.rmtree(self.root, ignore_errors=True)

    def reports(self):
        return self.root / 'screeners' / 'tam' / 'reports'

    def test_top_list_plans_and_files(self):
        code, _ = run(self.root)
        self.assertEqual(code, 2)                                   # NEWCO has too little history
        cand = pd.read_csv(self.reports() / 'tam_candidates.csv')
        rating = dict(zip(cand['Ticker'], cand['Rating']))
        self.assertEqual(rating['INTC'], 'AVOID')                   # falling
        self.assertEqual(rating['SMCI'], 'WATCH')                   # overheated
        top = pd.read_csv(self.reports() / 'tam_top10.csv')
        self.assertTrue(set(top['Rating']) <= {'BUY', 'PULLBACK'} and len(top) >= 2, top)
        for r in top.to_dict(orient='records'):              # levels in order: stop < adds < entry < sells
            self.assertTrue(r['Stop'] < r['Add_2'] < r['Add_1'] < r['Entry_Low'] < r['Entry_High'] < r['Sell_1']
                            < r['Sell_2'] < r['Sell_3'], r)
            self.assertLessEqual(r['Entry_High'] / r['Stop'] - 1, 0.25 / 0.75 + 1e-9)
            eta = [pd.Timestamp(r[f'Sell_{i}_ETA']) for i in (1, 2, 3)]
            self.assertTrue(eta[0] < eta[1] < eta[2])
            self.assertTrue(all(t.hour == 16 and t.weekday() < 5 for t in eta))       # a 16:00 ET daily close
        book = json.loads((self.reports() / 'tam_plans.json').read_text())
        self.assertEqual(set(book['active']), set(top['Ticker']))
        page = (self.reports() / 'tam_top10.inc.html').read_text()
        for text in ('Swing trades', 'Average down 1', 'Sell 3', 'Buy by', 'SPY'):
            self.assertIn(text, page)
        self.assertNotIn('NOPE', page)                              # watch list tickers stay under the profile
        pub = (self.reports() / 'tam_top10_public.inc.html').read_text()   # the open site's copy: no prices
        self.assertIn('Average down 1', pub)
        self.assertIn('Buy by', pub)
        self.assertNotIn('NOPE', pub)
        for r in top.to_dict(orient='records'):
            self.assertIn(r['Ticker'], pub)
            for key in ('Stop', 'Add_1', 'Add_2', 'Entry_Low', 'Entry_High', 'Sell_1', 'Sell_2', 'Sell_3'):
                self.assertNotIn(f"{r[key]:,.2f}", pub, key)
        for text in ('SPY 30d', '<img', 'Plan history', 'ticker.php', '>Price<', 'RSI', '$ volume'):
            self.assertNotIn(text, pub)
        self.assertIn('Every analyzed stock', pub)                  # same sections, OSA columns only
        for r in top.to_dict(orient='records'):
            if isinstance(r.get('Price'), float):
                self.assertNotIn(f"{r['Price']:,.2f}", pub)
        self.assertTrue((self.root / 'screeners' / 'tam' / 'css' / 'osa_hold.css').exists())
        summary = json.loads((self.reports() / 'tam_summary.json').read_text())
        self.assertEqual(summary['top10'], list(top['Ticker']))
        self.assertEqual(summary['universe'], 'seed')
        # every analyzed row (news fields included) is internal: proc/internal, never the uploaded reports/
        self.assertFalse((self.reports() / 'tam_rows.json').exists())
        self.assertTrue((self.root / 'var' / 'internal' / 'screeners' / 'tam' / 'reports' / 'tam_rows.json').exists())
        wl = self.root / 'profiles' / 'openstock' / 'reports' / 'tam'
        html = (wl / 'tech.inc.html').read_text()
        self.assertIn('Tech Stocks', html)
        self.assertIn('NOPE', html)
        self.assertIn('If you hold it', html)                       # INTC: warnings with no plan
        self.assertFalse((wl / 'old.inc.html').exists())            # # PROC:NO
        self.assertFalse((wl / 'gone.inc.html').exists())           # archive folders are skipped
        lists = json.loads((wl / 'watchlists.json').read_text())
        self.assertEqual(lists['user'], 'openstock')
        self.assertEqual(lists['lists'][0]['tickers'], ['AAPL', 'NVDA', 'INTC', 'NOPE'])
        self.assertTrue((wl / 'tech_plans.json').exists() and (wl / 'tech.csv').exists())

    def test_a_plan_is_followed_hour_by_hour_across_runs(self):
        run(self.root, args=['--no-watchlists'])
        book = json.loads((self.reports() / 'tam_plans.json').read_text())
        waiting = [p for p in book['active'].values() if p['status'] == 'WAITING']
        self.assertTrue(waiting, book['active'].keys())
        plan = waiting[0]
        ticker = plan['product']
        # the next two trading days the stock dips into the entry zone, then runs through Sell 1
        later = pd.Timestamp('2026-10-27 15:45', tz='America/New_York')
        path = np.r_[np.linspace(plan['issued_price'], plan['entry_low'] * 1.001, 4),
                     np.linspace(plan['entry_low'] * 1.001, plan['targets'][0]['price'] * 1.01, 10)]
        hourly = {ticker: F.hourly_path(pd.Timestamp('2026-10-26 09:30', tz='America/New_York'), path)}
        code, provider = run(self.root, now=later, args=['--no-watchlists', '--follow'], hourly=hourly)
        self.assertIn(code, (0, 2))
        self.assertTrue(all(interval in ('1d', '60m') for _, interval, _ in provider.calls))
        book = json.loads((self.reports() / 'tam_plans.json').read_text())
        p = book['active'].get(ticker) or next(x for x in book['closed'] if x['product'] == ticker)
        self.assertIn(p['status'], ('OPEN', 'SOLD', 'CLOSED'))
        self.assertTrue(p['entered'] and pd.Timestamp(p['entered']) > F.NOW)
        self.assertIsNotNone(p['targets'][0]['hit'])
        self.assertGreater(p['current_stop'], p['stop'])                      # break-even after Sell 1
        kinds = [e['kind'] for e in p['events']]
        self.assertEqual(kinds[0], 'issued')
        self.assertLess(kinds.index('buy'), kinds.index('sell'))
        self.assertEqual(p['issued'], plan['issued'])                         # the same plan, same dates
        self.assertEqual(p['targets'][0]['eta'], plan['targets'][0]['eta'])
        summary = json.loads((self.reports() / 'tam_summary.json').read_text())
        self.assertEqual(summary['kind'], 'follow')
        self.assertEqual(summary['full_run'], F.NOW.strftime('%Y-%m-%d %H:%M:%S'))
        page = (self.reports() / 'tam_top10.inc.html').read_text()
        self.assertIn('Every analyzed stock', page)
        self.assertIn('AAPL', page)                                           # rows of the last full run

    def test_usage_errors(self):
        self.assertEqual(run(self.root, args=['--top', '0'])[0], 64)
        self.assertEqual(run(self.root, args=['bad ticker!'])[0], 64)
        self.assertEqual(run(self.root, args=['--nope'])[0], 64)
        self.assertEqual(run(self.root, args=['--follow', '--watchlists-only'])[0], 64)

    def test_rating_and_warnings_of_a_stretched_uptrend(self):
        from osa_hold.data import HoldData
        model = TamModel()
        data = HoldData(F.HoldProvider(), F.NOW)
        ctx = model.context(data)
        daily, price = data.daily('SMCI', model.history_days)
        row = model.analyze('SMCI', daily, price, {}, ctx, F.NOW)
        self.assertEqual(row['Rating'], 'WATCH')
        self.assertIn('Overheated', row['No_Plan'])
        codes = {w['code']: w['level'] for w in model.warnings(row, None, ctx, F.NOW)}
        self.assertEqual(codes.get('rsi_hot'), 'TRIM')
        self.assertEqual(codes.get('blowoff'), 'TRIM')
        row['Next_Earnings'] = '2026-10-27'
        codes = {w['code']: w['level'] for w in model.warnings(row, None, ctx, F.NOW)}
        self.assertEqual(codes.get('earnings'), 'WATCH')
        row['Next_Earnings'] = float('nan')                         # no date known: no warning, no crash
        self.assertNotIn('earnings', {w['code'] for w in model.warnings(row, None, ctx, F.NOW)})

    def test_blank_earnings_dates_in_the_summary_are_skipped(self):
        from osa_tam.swing import next_earnings
        summary = self.root / 'all_stocks' / 'summary_reports'
        summary.mkdir(parents=True)
        (summary / 'all_stocks_summary.csv').write_text('Ticker,Next_Earnings\nAAPL,2026-10-29\nUSO,\n')
        self.assertEqual(next_earnings(self.root), {'AAPL': pd.Timestamp('2026-10-29').date()})


if __name__ == '__main__':
    unittest.main()

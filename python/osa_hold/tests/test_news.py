# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM / FAM news (run.Runner.attach_news, report.news_html): each stock's headlines from the OSA news
database ($OSA_DATA/news, python/osa_news) on its row, its card and the CSV columns. Offline:
python3 -m unittest discover -s tests (run from python/osa_hold)."""

import datetime
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_news'))

from osa_hold import report  # noqa: E402
from osa_hold.run import NEWS_COLUMNS, Runner, levels_frame  # noqa: E402
from osa_news import items as I  # noqa: E402
from osa_news.store import Store  # noqa: E402


class NewsTest(unittest.TestCase):
    def test_rows_cards_and_csv(self):
        root = Path(tempfile.mkdtemp(prefix='osa_hold_news_'))
        now = datetime.datetime.now(datetime.timezone.utc)
        Store(str(root / 'news')).add([
            I.make_item('finviz', 'Mastercard raises outlook', now - datetime.timedelta(hours=5), ['MA'],
                        url='https://example.com/ma', publisher='Reuters'),
            I.make_item('sec', '8-K Mastercard: results of operations', now - datetime.timedelta(days=2), ['MA'],
                        kind='filing', tags=['Earnings']),
            I.make_item('yahoo', 'Old Mastercard news', now - datetime.timedelta(days=20), ['MA'])])
        rows = {'MA': {'Product': 'MA', 'Score': 70, 'Rating': 'BUY', 'Price': 500.0}, 'LLY': {'Product': 'LLY'}}
        fake = types.SimpleNamespace(result=types.SimpleNamespace(rows=rows), root=root,
                                     model=types.SimpleNamespace(news_days=7))
        Runner.attach_news(fake, ['MA', 'LLY', 'NOPE'])
        ma = rows['MA']
        self.assertEqual(ma['News_Count'], 2)                    # 7 days: the 20 day old story is left out
        self.assertEqual(ma['Latest_News'], 'Mastercard raises outlook')
        self.assertEqual(ma['News_Sources'], 'finviz, sec')
        self.assertIn('Earnings', ma['News_Tags'])
        self.assertEqual(rows['LLY']['News_Count'], 0)
        html = report.news_html(ma, fake.model)
        self.assertEqual(html, '')                               # public card: no news at all (desktop apps only)
        self.assertEqual(report.news_html(rows['LLY'], fake.model), '')
        frame = levels_frame([(ma, None)], None)
        for col in NEWS_COLUMNS:
            self.assertIn(col, frame.columns)
        fake.model.news_days = 30                               # FAM: a month
        Runner.attach_news(fake, ['MA'])
        self.assertEqual(ma['News_Count'], 3)


    def test_hot_warnings_on_held_plans(self):
        import pandas as pd
        fake = types.SimpleNamespace(hot=[
            {'symbol': 'MA', 'rating': 'dumped', 'rule': 'fraud / charges', 'title': 'MA charged', 'id': 'aaaaaaaaaa',
             'published': '2026-10-30T15:00:00Z'},
            {'symbol': 'MA', 'rating': 'down_lot', 'rule': 'offering', 'title': 'MA offering', 'id': 'bbbbbbbbbb',
             'published': '2026-10-30T16:00:00Z'},
            {'symbol': 'MA', 'rating': 'down_lot', 'rule': 'offering', 'title': 'before the plan', 'id': 'cccccccccc',
             'published': '2026-10-20T16:00:00Z'},
            {'symbol': 'LLY', 'rating': 'dumped', 'rule': 'x', 'title': 'other stock', 'id': 'dddddddddd',
             'published': '2026-10-30T16:00:00Z'}])
        plan = {'product': 'MA', 'issued': '2026-10-28T10:00:00-04:00'}
        w = Runner.news_warnings(fake, plan, 500.0)
        self.assertEqual([(x['level'], x['text'][:30]) for x in w],
                         [('SELL', 'Event risk: sell now'), ('TRIM', 'Event risk: take some off')])
        self.assertEqual(w[0]['time'], pd.Timestamp('2026-10-30T15:00:00Z'))

    def test_warnings_use_the_rating_after_the_check(self):
        """design rule 2026-11-01: an explode the recheck turned dumped warns SELL; a dumped the recheck turned up_lot
        does not warn."""
        fake = types.SimpleNamespace(hot=[
            {'symbol': 'MA', 'rating': 'explode', 'rating_after': 'dumped', 'rule': 'deal', 'title': 'deal off',
             'id': 'eeeeeeeeee', 'published': '2026-10-30T15:00:00Z'},
            {'symbol': 'MA', 'rating': 'dumped', 'rating_after': 'up_lot', 'rule': 'x', 'title': 'false alarm',
             'id': 'ffffffffff', 'published': '2026-10-30T16:00:00Z'},
            {'symbol': 'MA', 'rating': 'up_lot', 'rating_after': 'down_lot', 'rule': 'y', 'title': 'faded',
             'id': 'gggggggggg', 'published': '2026-10-30T17:00:00Z'}])
        plan = {'product': 'MA', 'issued': '2026-10-28T10:00:00-04:00'}
        w = Runner.news_warnings(fake, plan, 500.0)
        self.assertEqual([(x['level'], x['text'][:18]) for x in w],
                         [('SELL', 'Event risk: sell n'), ('TRIM', 'Event risk: take s')])


if __name__ == '__main__':
    unittest.main()

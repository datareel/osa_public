# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP readers of the news database after its move to $OSA_DATA/db/news (install 2026-11-02n): news_paths, the
tox flags (by_symbol, the SEC ticker list, the tox_flags cache), the news gate, the pick panel and the loss review
each read db/news/<tree> when it exists, else the old news/<tree>, else db/news/<tree> (fresh install).
Offline: python3 -m unittest tests.test_news_db_paths (python/osa_sip).
"""

import datetime
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip import loss_review, pick_tech, tox_flags  # noqa: E402
from osa_sip.broker import news_gate  # noqa: E402
from osa_sip.news_paths import news_tree, news_tree_of_data  # noqa: E402

DAY = '2026-11-02'
NOW = datetime.datetime(2026, 11, 2, 15, 0, tzinfo=datetime.timezone.utc)


def by_symbol_doc(title):
    return {'items': [{'id': 'n1', 'title': title, 'time': f"{DAY}T14:30:00+00:00", 'symbols': ['ABC'],
                       'subjects': ['ABC'], 'kind': 'halt', 'rating': 'down_lot'}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='osa_sip_newsdb_'))
        self.addCleanup(shutil.rmtree, str(self.data), True)
        (self.data / 'news').mkdir()
        p = mock.patch.dict(os.environ, {'OSA_DATA': str(self.data)})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('OSA_CORE_MAIN_DATA', None)

    def old(self, tree):
        return self.data / 'news' / tree

    def new(self, tree):
        return self.data / 'db' / 'news' / tree

    def put_by_symbol(self, root, title):
        root.mkdir(parents=True, exist_ok=True)
        (root / 'ABC.json').write_text(json.dumps(by_symbol_doc(title)))

    def put_store(self, root, title):
        (root / DAY).mkdir(parents=True, exist_ok=True)
        line = {'id': 's1', 'title': title, 'time': f"{DAY}T14:30:00+00:00", 'symbols': ['ABC'], 'api': 'alpaca'}
        (root / DAY / 'news.jsonl').write_text(json.dumps(line) + '\n')


class NewsTree(Base):
    def test_rule(self):
        for tree in ('store', 'by_symbol', 'archive', 'tox_flags', 'sec'):
            self.assertEqual(news_tree(self.data / 'news', tree), self.new(tree))          # fresh install
            self.old(tree).mkdir()
            self.assertEqual(news_tree(self.data / 'news', tree), self.old(tree))          # before the migration
            self.assertEqual(news_tree_of_data(self.data, tree), self.old(tree))
            self.new(tree).mkdir(parents=True)
            self.assertEqual(news_tree(self.data / 'news', tree), self.new(tree))          # after it

    def test_matches_osa_news_rule(self):
        sys.path.insert(0, str(HERE.parent.parent / 'osa_news'))
        from osa_news import paths
        for tree in ('store', 'by_symbol'):
            self.old(tree).mkdir()
        self.new('store').mkdir(parents=True)
        for tree in ('store', 'by_symbol', 'archive'):
            self.assertEqual(str(news_tree(self.data / 'news', tree)), paths.news_tree(str(self.data / 'news'), tree))


class Readers(Base):
    """Each reader reads the old tree before the migration and db/news after it (old and new hold different
    titles here, so the test sees which one was read)."""

    def both(self, put, tree):
        put(self.old(tree), 'OLD')
        return lambda: put(self.new(tree), 'NEW')

    def test_tox_local_headlines_and_halt(self):
        migrate = self.both(self.put_by_symbol, 'by_symbol')
        self.assertEqual([h['title'] for h in tox_flags.local_headlines(self.data / 'news', 'ABC')], ['OLD'])
        self.assertTrue(tox_flags.halt_today(self.data / 'news', 'ABC', DAY))
        migrate()
        self.assertEqual([h['title'] for h in tox_flags.local_headlines(self.data / 'news', 'ABC')], ['NEW'])

    def test_tox_sec_ticker_list(self):
        for root, cik in ((self.old('sec'), 1), (self.new('sec'), 2)):
            root.mkdir(parents=True)
            (root / 'company_tickers.json').write_text(json.dumps({'0': {'cik_str': cik, 'ticker': 'ABC'}}))
            self.assertEqual(tox_flags.SecClient('x@y').cik('ABC', self.data / 'news'), cik)

    def test_tox_cache_dir(self):
        c = tox_flags.Checker(self.data / 'news', sources={})
        self.addCleanup(c._pool.shutdown, False)
        self.assertEqual(c.cache_dir, self.new('tox_flags'))                       # fresh install
        self.old('tox_flags').mkdir()
        (self.old('tox_flags') / 'docs.json').write_text(json.dumps({'acc1': {'v': 1}}))
        c2 = tox_flags.Checker(self.data / 'news', sources={})
        self.addCleanup(c2._pool.shutdown, False)
        self.assertEqual(c2.cache_dir, self.old('tox_flags'))                      # before the migration
        self.assertIn('acc1', c2.docs())
        c2.save_docs()                                                            # written where it was read
        self.assertFalse(self.new('tox_flags').exists())

    def test_news_gate(self):
        migrate = self.both(self.put_by_symbol, 'by_symbol')
        settings = types.SimpleNamespace(news_gate_hours=6.0)
        with mock.patch.dict(os.environ, {'OSA_NEWS_GATE_TABLE': 'off'}):
            self.assertEqual([i['title'] for i in news_gate.NewsGate(self.data, settings, NOW).fresh('ABC')], ['OLD'])
            migrate()
            self.assertEqual([i['title'] for i in news_gate.NewsGate(self.data, settings, NOW).fresh('ABC')], ['NEW'])

    def test_pick_tech(self):
        self.assertEqual(pick_tech.news_store_dir(self.data), self.new('store'))
        self.old('store').mkdir()
        self.assertEqual(pick_tech.news_store_dir(self.data), self.old('store'))
        old = self.old('by_symbol')
        old.mkdir()
        (old / 'ABC.json').write_text(json.dumps([{'title': 'OLD', 'time': DAY}]))
        self.assertEqual([h['title'] for h in pick_tech.store_headlines(self.data, 'ABC')], ['OLD'])
        new = self.new('by_symbol')
        new.mkdir(parents=True)
        (new / 'ABC.json').write_text(json.dumps([{'title': 'NEW', 'time': DAY}]))
        self.assertEqual([h['title'] for h in pick_tech.store_headlines(self.data, 'ABC')], ['NEW'])

    def test_loss_review_news(self):
        migrate = self.both(self.put_store, 'store')
        since, until = pd.Timestamp(f"{DAY} 00:00", tz='US/Eastern'), pd.Timestamp(f"{DAY} 23:00", tz='US/Eastern')
        self.assertEqual([n['headline'] for n in loss_review.news_for(self.data, 'ABC', DAY, since, until)], ['OLD'])
        migrate()
        self.assertEqual([n['headline'] for n in loss_review.news_for(self.data, 'ABC', DAY, since, until)], ['NEW'])


if __name__ == '__main__':
    unittest.main()

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news database's move to $OSA_DATA/db/news (install 2026-11-02n): each tree (store, by_symbol, archive,
tox_flags, sec) is db/news/<tree> when that exists, else the old news/<tree> (until the migration copied it), else
db/news/<tree> on a fresh install; the writer (Store) and every reader resolve the same folder.
Offline: python3 -m unittest tests.test_news_db_paths (python/osa_news).
"""

import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import HERE  # noqa: F401  (puts python/osa_news on sys.path)

from osa_news import calibrate, facts, paths, reader
from osa_news.learn import sources
from osa_news.store import Store

TREES = ('store', 'by_symbol', 'archive', 'tox_flags', 'sec')
DAY = '2026-11-02'


def item(i, sym='ABC', title='Headline'):
    return {'id': f"id{i}", 'title': f"{sym} shares jump: {title} {i}", 'time': f"{DAY}T14:{10 + i:02d}:00+00:00", 'symbols': [sym],
            'api': 'alpaca', 'publisher': 'Wire', 'kind': 'news', 'rating': 'up_lot', 'subjects': [sym]}


class Base(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp(prefix='osa_news_dbpaths_')
        self.addCleanup(shutil.rmtree, self.data, True)
        os.makedirs(os.path.join(self.data, 'news'))
        env = {k: v for k, v in os.environ.items() if k not in ('OSA_CORE_MAIN_DATA', 'OSAdb', 'OSAvar')}
        env['OSA_DATA'] = self.data
        # the main (production) data root is a scratch folder of its own: self.data is a test data folder, which
        # osa_devdb lets osa_public write (it guards the main root's db/ only). Before, the result hung on the
        # shell: with OSAdata unset the main root was self.data and every Store write was refused.
        self.main = tempfile.mkdtemp(prefix='osa_news_dbpaths_mainroot_')
        self.addCleanup(shutil.rmtree, self.main, True)
        env['OSAdata'] = self.main
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def old(self, tree):
        return os.path.join(self.data, 'news', tree)

    def new(self, tree):
        return os.path.join(self.data, 'db', 'news', tree)

    def write_day(self, root, items):
        os.makedirs(os.path.join(root, DAY), exist_ok=True)
        with open(os.path.join(root, DAY, 'news.jsonl'), 'w') as fh:
            for it in items:
                fh.write(json.dumps(it) + '\n')


class Roots(Base):
    FUNCS = {'store': paths.store_root, 'by_symbol': paths.by_symbol_root, 'archive': paths.archive_root,
             'tox_flags': paths.tox_flags_root, 'sec': paths.sec_root}

    def test_fresh_install_is_db(self):
        for tree, fn in self.FUNCS.items():
            self.assertEqual(fn(), self.new(tree), tree)
            self.assertEqual(paths.news_tree(paths.news_root(), tree), self.new(tree))

    def test_old_only_falls_back(self):
        for tree, fn in self.FUNCS.items():
            os.makedirs(self.old(tree))
            self.assertEqual(fn(), self.old(tree), tree)

    def test_new_wins_once_copied(self):
        for tree, fn in self.FUNCS.items():
            os.makedirs(self.old(tree))
            os.makedirs(self.new(tree))
            self.assertEqual(fn(), self.new(tree), tree)

    def test_explicit_data_and_dev_core_main(self):
        other = tempfile.mkdtemp(prefix='osa_news_dbpaths_main_')
        self.addCleanup(shutil.rmtree, other, True)
        os.makedirs(os.path.join(other, 'db', 'news', 'store'))
        self.assertEqual(paths.store_root(other), os.path.join(other, 'db', 'news', 'store'))
        with mock.patch.dict(os.environ, {'OSA_CORE_MAIN_DATA': other}):     # a dev core reads the main news
            self.assertEqual(paths.store_root(), os.path.join(other, 'db', 'news', 'store'))

    def test_sec_api_settings_stay_in_the_api_folder(self):
        os.makedirs(self.new('sec'))
        self.assertEqual(paths.api_settings_file('sec'), os.path.join(self.data, 'news', 'sec', 'api_settings.json'))
        from osa_news.apis.sec import SecCurrent
        api = SecCurrent.__new__(SecCurrent)
        api.data = self.data
        self.assertEqual(api.tickers_file(), os.path.join(self.new('sec'), 'company_tickers.json'))


class WriterAndReaders(Base):
    """Store writes where the readers read: before the migration (old trees) and after (db/news). The writer is
    production's news collector: osa_public itself never writes a main root's db/ (osa_devdb.py, the dev database
    rule, tested in osa_sip tests/test_devdb.py), so these round trips run as osa_prod."""

    def setUp(self):
        super().setUp()
        os.environ['OSA_DATA_UPDATER'] = 'osa_prod'

    def check_round_trip(self, expect_root):
        st = Store(paths.news_root())
        self.assertEqual(st.store_dir, os.path.join(expect_root, 'store'))
        self.assertEqual(st.index_dir, os.path.join(expect_root, 'by_symbol'))
        self.assertEqual(st.archive_dir, os.path.join(expect_root, 'archive'))
        st.add([item(1)])
        self.assertTrue(os.path.exists(os.path.join(expect_root, 'store', DAY, 'news.jsonl')))
        self.assertEqual([i['id'] for i in reader.news_for('ABC', data=self.data)], ['id1'])
        self.assertEqual(sources.news_days(self.data), [DAY])
        self.assertEqual([j['id'] for j in map(json.loads, sources._day_lines(self.data, DAY))], ['id1'])
        self.assertEqual([i['id'] for i in calibrate.load_items(self.data, DAY, DAY)], ['id1'])
        return st

    def test_before_migration_uses_old_trees(self):
        for tree in ('store', 'by_symbol', 'archive'):
            os.makedirs(self.old(tree))
        self.check_round_trip(os.path.join(self.data, 'news'))
        self.assertFalse(os.path.exists(os.path.join(self.data, 'db')))

    def test_after_migration_uses_db(self):
        for tree in ('store', 'by_symbol', 'archive'):
            os.makedirs(self.old(tree))
            os.makedirs(self.new(tree))
        self.check_round_trip(os.path.join(self.data, 'db', 'news'))
        self.assertEqual(os.listdir(self.old('store')), [])        # nothing written to the old tree

    def test_fresh_install_writes_db(self):
        self.check_round_trip(os.path.join(self.data, 'db', 'news'))

    def test_main_root_db_is_read_only_here(self):
        # the same writer on the main root's db/ is refused in osa_public (python/osa_devdb.py)
        import osa_devdb
        if not osa_devdb.is_dev():
            self.skipTest(f'not an osa_public checkout ({osa_devdb.repo_name()})')
        os.environ['OSAdata'] = self.data
        st = Store(paths.news_root())
        with self.assertRaises(osa_devdb.ReadOnlyDatabase):
            st.add([item(1)])

    def test_archive_reader_falls_back(self):
        os.makedirs(self.old('archive'))
        with gzip.open(os.path.join(self.old('archive'), '2026-08-01.news.jsonl.gz'), 'wt') as fh:
            fh.write(json.dumps(item(1)) + '\n')
        self.assertEqual(sources.news_days(self.data), ['2026-08-01'])
        self.assertEqual(len(list(sources._day_lines(self.data, '2026-08-01'))), 1)

    def test_facts_sec_names_falls_back(self):
        os.makedirs(self.old('sec'))
        doc = {'0': {'cik_str': 1, 'ticker': 'ABC', 'title': 'Abc Corp'}}
        with open(os.path.join(self.old('sec'), 'company_tickers.json'), 'w') as fh:
            json.dump(doc, fh)
        f = facts.Facts(self.data)
        self.assertIn('ABC', json.dumps(f.sec_names()))
        os.makedirs(self.new('sec'))                                 # after the copy: db/news/sec
        shutil.copy(os.path.join(self.old('sec'), 'company_tickers.json'), self.new('sec'))
        self.assertIn('ABC', json.dumps(facts.Facts(self.data).sec_names()))


if __name__ == '__main__':
    unittest.main()

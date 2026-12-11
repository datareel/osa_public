# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The data trees that moved out of proc/ into var/ (install 2026-11-02n, personal: "proc is for process states"): for each
tree, the new var/ path when it exists, the old proc/ path while only that exists (until migrate_paths.py copied it),
and the new path on a fresh data root; plus the public / internal split of storage.is_public for var/ folders and the
bash fallback in set_vars.sh. Synthetic folders in a temp dir only.
Offline: python3 -m unittest tests.test_paths_proc_to_var (python/osa_sip).
"""

from __future__ import annotations

import datetime
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
PY = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(PY / 'osa_news'))
for _pkg in ('osa_fam', 'osa_hold', 'osa_tam'):
    sys.path.insert(0, str(PY / _pkg))

from osa_sip import (alpaca_gainers, bar_cache, datacache, mtf_matrix, night_list, pick_tech,  # noqa: E402,F401
                     storage, var_paths)
from osa_sip.broker import news_slots  # noqa: E402
from osa_sip.config import Paths  # noqa: E402

REPO = PY.parent

# (tree name, new relative path, old relative path)
TREES = [(name, new, old) for name, (new, old) in var_paths.TREES.items()]


class TreeFallbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_each_tree(self):
        for name, new, old in TREES:
            with self.subTest(tree=name):
                root = self.root / name
                root.mkdir()
                self.assertEqual(var_paths.tree(name, root), root / new, 'fresh root: the new var/ path')
                (root / old).mkdir(parents=True)
                self.assertEqual(var_paths.tree(name, root), root / old, 'only the old proc/ path: read it')
                (root / new).mkdir(parents=True)
                self.assertEqual(var_paths.tree(name, root), root / new, 'both: the new path wins')

    def test_new_trees_are_under_var(self):
        for name, new, old in TREES:
            self.assertTrue(new.startswith('var/'), name)
            self.assertTrue(old.startswith('proc/'), name)


class ModuleFallbackTest(unittest.TestCase):
    """Each module's own path function follows the tree's fallback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = SimpleNamespace(root=self.root, data_dir=self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def old(self, rel):
        (self.root / rel).mkdir(parents=True, exist_ok=True)

    def check(self, fn, new, old):
        self.assertEqual(Path(fn()), self.root / new)
        self.old(old)
        self.assertEqual(Path(fn()), self.root / old)
        (self.root / new).mkdir(parents=True, exist_ok=True)
        self.assertEqual(Path(fn()), self.root / new)

    def test_sip_cache(self):
        self.check(lambda: datacache.cache_dir(self.paths), 'var/osa_sip/cache', 'proc/osa_sip/cache')

    def test_bar_cache(self):
        self.check(lambda: bar_cache.root(self.root), 'var/osa_sip/cache/bars1m', 'proc/osa_sip/cache/bars1m')

    def test_slot_bars(self):
        self.check(lambda: news_slots._cache_dir(self.root), 'var/osa_sip/cache/slot_bars',
                   'proc/osa_sip/cache/slot_bars')

    def test_mtf_cache_read_from_old(self):
        f = self.root / 'proc/osa_sip/cache/mtf/2026-11-02/ABC.json'
        f.parent.mkdir(parents=True)
        f.write_text('[{"t": 1}]')
        self.assertEqual(mtf_matrix.prior_m1('ABC', '2026-11-02', self.root), [{'t': 1}])

    def test_night_files(self):
        p = Paths(root=self.root)
        self.check(lambda: night_list.internal_file(p).parent, 'var/osa_sip/night', 'proc/osa_sip/night')
        self.assertEqual(night_list.history_file(p, datetime.date(2026, 11, 1)).name, '2026-11-01.jsonl')

    def test_pick_tech_overnight_old(self):
        f = self.root / 'proc/osa_sip/night/sip_daytrade_top10_night_full.csv'
        f.parent.mkdir(parents=True)
        f.write_text('Ticker\nAAA\n')
        self.assertEqual(pick_tech.list_file(self.root, 'overnight', Path('x.csv')), f)

    def test_market_data(self):
        p = Paths(root=self.root)
        self.check(lambda: p.market_data, 'var/stock_market_data', 'proc/stock_market_data')

    def test_market_data_news_facts(self):
        from osa_news import facts
        self.check(lambda: facts.market_data_dir(str(self.root)), 'var/stock_market_data', 'proc/stock_market_data')

    def test_fam_fundamentals_news(self):
        from osa_news import check
        self.check(lambda: check.fam_dir(str(self.root)), 'var/osa_fam/fundamentals', 'proc/osa_fam/fundamentals')

    def test_fam_fundamentals_longhold(self):
        from osa_fam import longhold
        obj = SimpleNamespace(root=self.root)
        self.check(lambda: longhold.FamModel.cache_dir(obj), 'var/osa_fam/fundamentals', 'proc/osa_fam/fundamentals')

    def test_internal_twin_all_packages(self):
        import importlib
        public = self.root / 'screeners/sip/reports/sip_daytrade_top10.csv'
        for pkg in ('osa_sip', 'osa_fam', 'osa_hold', 'osa_tam'):
            with self.subTest(pkg=pkg):
                st = storage if pkg == 'osa_sip' else importlib.import_module(f'{pkg}.storage')
                root = self.root / pkg
                pub = root / public.relative_to(self.root)
                self.assertEqual(st.internal_twin(pub), root / 'var/internal' / public.relative_to(self.root))
                (root / 'proc/internal').mkdir(parents=True)
                self.assertEqual(st.internal_twin(pub), root / 'proc/internal' / public.relative_to(self.root))
                (root / 'var/internal').mkdir(parents=True)
                self.assertEqual(st.internal_twin(pub), root / 'var/internal' / public.relative_to(self.root))

    def test_is_public(self):
        import importlib
        for pkg in ('osa_sip', 'osa_fam', 'osa_hold', 'osa_tam'):
            with self.subTest(pkg=pkg):
                st = storage if pkg == 'osa_sip' else importlib.import_module(f'{pkg}.storage')
                self.assertFalse(st.is_public('/home/u/osa_data/var/internal/screeners/sip/reports/a.csv'))
                self.assertFalse(st.is_public('/home/u/osa_data/var/osa_sip/night/a_full.csv'))
                self.assertFalse(st.is_public('/home/u/osa_data/proc/internal/screeners/a.csv'))
                self.assertFalse(st.is_public('var/internal/a.csv'))
                self.assertTrue(st.is_public('/home/u/osa_data/screeners/sip/reports/a.csv'))
                self.assertTrue(st.is_public('/var/www/html/openstock/a.csv'))      # the system's /var is not OSA's

    def test_finviz_gainers_archive(self):
        import pandas as pd
        from osa_sip import universe
        self.old('proc/osa_sip/finviz_gainers')
        when = datetime.datetime(2026, 11, 2, 9, 30, 0)
        universe._archive_gainers(pd.DataFrame({'Ticker': ['A']}), 'gainers', Paths(root=self.root), when)
        self.assertTrue((self.root / 'proc/osa_sip/finviz_gainers/2026-11-02/gainers_093000.csv').exists())
        self.assertFalse((self.root / 'var/osa_sip/finviz_gainers').exists())
        (self.root / 'var/osa_sip/finviz_gainers').mkdir(parents=True)
        universe._archive_gainers(pd.DataFrame({'Ticker': ['A']}), 'gainers', Paths(root=self.root), when)
        self.assertTrue((self.root / 'var/osa_sip/finviz_gainers/2026-11-02/gainers_093000.csv').exists())


class BashFallbackTest(unittest.TestCase):
    """set_vars.sh: OSAmarket_data / OSAtam_work follow the same rule; OSAdb defaults to <data>/db."""

    def run_env(self, root):
        env = {k: v for k, v in os.environ.items() if not k.startswith('OSA')}
        env.update(OSAdata=str(root), OSA_PUBLIC_REPO=str(REPO), HOME=str(root))
        out = subprocess.run(['bash', '-c', f'source {REPO}/bash/env/set_vars.sh >/dev/null; '
                              'echo "$OSAdb|$OSAmarket_data|$OSAtam_work"'],
                             env=env, capture_output=True, text=True, check=True)
        return out.stdout.strip().split('|')

    def test_set_vars(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'proc/osa_tam').mkdir(parents=True)
            (root / 'proc/stock_market_data').mkdir(parents=True)
            db, market, tam = self.run_env(root)
            self.assertEqual(db, f'{root}/db')
            self.assertEqual(market, f'{root}/proc/stock_market_data')     # old only: make_osa_dirs keeps it
            self.assertEqual(tam, f'{root}/proc/osa_tam')
            self.assertFalse((root / 'var/stock_market_data').exists())
            (root / 'var/stock_market_data').mkdir(parents=True)
            (root / 'var/osa_tam').mkdir(parents=True)
            db, market, tam = self.run_env(root)
            self.assertEqual((market, tam), (f'{root}/var/stock_market_data', f'{root}/var/osa_tam'))

    def test_fresh_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _db, market, tam = self.run_env(root)
            self.assertEqual((market, tam), (f'{root}/var/stock_market_data', f'{root}/var/osa_tam'))
            self.assertTrue((root / 'var/stock_market_data').is_dir())
            self.assertFalse((root / 'proc/stock_market_data').exists())


if __name__ == '__main__':
    unittest.main()

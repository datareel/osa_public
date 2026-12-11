# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""python/osa_devdb.py: osa_public reads production's databases read only, and writes only a standalone copy."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, PY)
sys.path.insert(0, os.path.join(PY, 'osa_sip'))
sys.path.insert(0, os.path.join(PY, 'osa_news'))

import osa_devdb as D  # noqa: E402


class DevDbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.main, self.dev = t / 'osa_data', t / 'osa_public_data'
        (self.main / 'db' / 'news' / 'store').mkdir(parents=True)
        (self.main / 'db' / 'news' / 'store' / 'x.jsonl').write_text('{}\n')
        (self.main / 'flags').mkdir()
        self.env = mock.patch.dict(os.environ, {'OSAdata': str(self.main), 'OSA_DEV_DATA': str(self.dev),
                                                'OSA_DATA_UPDATER': 'osa_public'})
        self.env.start()
        for k in ('OSA_CORE_MAIN_DATA', 'OSA_FLAGS_DIR'):
            os.environ.pop(k, None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def flags(self, text):
        (self.main / 'flags' / 'dev_databases').write_text(text)

    def test_readonly_refuses_production_writes(self):
        self.flags('readonly\n')
        with self.assertRaises(D.ReadOnlyDatabase):
            D.check_write(self.main / 'db' / 'news' / 'store' / 'x.jsonl')
        with self.assertRaises(D.ReadOnlyDatabase):
            D.check_write(self.main / 'db' / 'brand_new_db')          # a new database in production's db/ too
        D.check_write(self.main / 'cores' / 'candles' / 'db' / 'news')   # a dev core's own root
        D.check_write(self.main / 'var' / 'x')                          # not a database
        D.check_write(self.dev / 'db' / 'news' / 'x')                   # osa_public's own root

    def test_no_flag_file_is_readonly(self):
        self.assertEqual(D.policy(), ('readonly', set()))
        with self.assertRaises(D.ReadOnlyDatabase):
            D.check_write(self.main / 'db' / 'news' / 'x')

    def test_other_repos_are_not_held(self):
        os.environ['OSA_DATA_UPDATER'] = 'osa_prod'
        D.check_write(self.main / 'db' / 'news' / 'x')
        self.flags('standalone news\n')
        self.assertEqual(D.db_dir('news', self.main / 'db' / 'news'), self.main / 'db' / 'news')

    def test_standalone_redirects_and_init_copies(self):
        self.flags('readonly\n# a test copy\nstandalone news, journal\n')
        self.assertEqual(D.policy()[1], {'news', 'journal'})
        self.assertEqual(D.db_dir('news', self.main / 'db' / 'news'), self.dev / 'db' / 'news')
        self.assertEqual(D.db_dir('patterns', self.main / 'db' / 'patterns'), self.main / 'db' / 'patterns')
        dest = D.init('news')
        self.assertEqual((dest / 'store' / 'x.jsonl').read_text(), '{}\n')
        (dest / 'store' / 'new_part').mkdir()                           # dev adds or removes parts of its copy
        D.check_write(dest / 'store' / 'new_part' / 'y')
        with self.assertRaises(FileExistsError):
            D.init('news')
        self.assertEqual(D.init('news', force=True), dest)
        self.assertFalse((dest / 'store' / 'new_part').exists())
        with self.assertRaises(ValueError):
            D.init('../x')

    def test_news_store_and_paths(self):
        from osa_news import paths as P, store as S
        with self.assertRaises(D.ReadOnlyDatabase):
            S.write_json(str(self.main / 'db' / 'news' / 'by_symbol.json'), {})
        self.assertEqual(P.news_tree(str(self.main / 'news'), 'store'), str(self.main / 'db' / 'news' / 'store'))
        self.flags('standalone news\n')
        self.assertEqual(P.news_tree(str(self.main / 'news'), 'store'), str(self.dev / 'db' / 'news' / 'store'))
        core = self.main / 'cores' / 'candles'
        self.assertEqual(P.news_tree(str(core / 'news'), 'store'), str(core / 'db' / 'news' / 'store'))
        out = self.dev / 'db' / 'news' / 'y.json'
        out.parent.mkdir(parents=True)
        S.write_json(str(out), {'a': 1})
        self.assertEqual(json.loads(out.read_text()), {'a': 1})

    def test_journal_and_settings(self):
        from osa_sip import journal as J, settings_store as SS
        os.environ.pop('OSAdb', None)
        with self.assertRaises(D.ReadOnlyDatabase):
            J.write_json(self.main / 'db' / 'journal' / 'day.json', {})
        with self.assertRaises(D.ReadOnlyDatabase):
            with SS.ChangeStore(self.main / 'db' / 'settings').locked():
                pass
        self.flags('standalone journal settings\n')
        self.assertEqual(J.db_journal_dir({'OSA_DATA': str(self.main)}), self.dev / 'db' / 'journal')
        self.assertEqual(SS.default_store_dir(), self.dev / 'db' / 'settings')
        with SS.ChangeStore(SS.default_store_dir()).locked():
            pass


if __name__ == '__main__':
    unittest.main()

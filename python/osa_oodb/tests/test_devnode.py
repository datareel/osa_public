# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_oodb.devnode offline: the index spec without the hub's prefixes, the DEV certificates check, the write refusal
inside production's db/. No node is opened (the live run is `python3 -m osa_oodb dev-sync NAME`).

    cd python && python3 -m unittest discover -s osa_oodb/tests
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from osa_oodb import devnode  # noqa: E402


class Fake:
    def __init__(self, name, spec, hub):
        self.name, self.spec, self.hub = name, spec, hub


class DevNode(unittest.TestCase):
    def test_spec_without_hub_prefixes(self):
        f = Fake('news', 'news_day_objects:news-objects:B:8:4,news_vec_market:news-story_market:V:40:111', True)
        self.assertEqual(devnode.dev_spec(f), 'day_objects:objects:B:8:4,vec_market:story_market:V:40:111')
        g = Fake('realtime', 'rt_day:records:B:8:4', False)
        self.assertEqual(devnode.dev_spec(g), 'rt_day:records:B:8:4')
        self.assertEqual(devnode.dev_spec(Fake('x', '', True)), '')

    def test_settings_need_dev_certificates(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {'OSA_DEV_DATA': t}):
            with self.assertRaises(FileNotFoundError):
                devnode._settings('')
            pki = Path(t) / 'pki'
            pki.mkdir()
            for f in ('ca.pem', 'primary.pem', 'primary.key'):
                (pki / f).write_text('x')
            s = devnode._settings('rt_day:records:B:8:4')
            self.assertEqual(s['copy'], '127.0.0.1:1')               # nobody: a DEV node never sends anywhere
            self.assertEqual(s['index'], 'rt_day:records:B:8:4')
            self.assertEqual(devnode.dev_root('news'), Path(t) / 'db' / 'objrepl' / 'news')

    def test_never_inside_production_db(self):
        with tempfile.TemporaryDirectory() as t:
            main = os.path.join(t, 'osa_data')
            env = {'OSA_DEV_DATA': main, 'OSA_CORE_MAIN_DATA': main, 'OSA_DATA_UPDATER': 'osa_public'}
            with mock.patch.dict(os.environ, env):
                with self.assertRaises(PermissionError):
                    devnode.node.osa_devdb.check_write(os.path.join(main, 'db', 'objrepl', 'news'))

    # review dev.md 7: a standalone NAME reads production explicitly, never its own DEV node
    def env(self, t, standalone=True):
        main = os.path.join(t, 'osa_data')
        dev = os.path.join(t, 'osa_public_data')
        os.makedirs(os.path.join(main, 'flags'))
        if standalone:
            Path(main, 'flags', 'dev_databases').write_text('readonly\nstandalone news\n')
        return {'OSA_DEV_DATA': dev, 'OSA_CORE_MAIN_DATA': main, 'OSA_DATA_UPDATER': 'osa_public'}, main, dev

    def test_standalone_reads_production(self):
        with tempfile.TemporaryDirectory() as t:
            env, main, dev = self.env(t)
            with mock.patch.dict(os.environ, env):
                if not devnode.node.osa_devdb.is_standalone('news'):
                    self.skipTest('osa_devdb policy format differs')
                self.assertEqual(devnode.node.objrepl_root('news'), devnode.dev_root('news'))   # the trap
                self.assertEqual(devnode.production_root('news'), Path(main) / 'db' / 'objrepl' / 'news')
                hub = Path(main) / 'db' / 'objrepl' / 'hub'
                hub.mkdir(parents=True)
                (hub / 'objrepl.conf').write_text('x')
                (hub / 'news-objects.gxd').write_text('x')
                self.assertEqual(devnode.production_root('news'), hub)
                self.assertIsNone(devnode.production_root('other'))        # not standalone: open_db's own choice

    def test_sync_refuses_the_same_node(self):
        with tempfile.TemporaryDirectory() as t:
            env, main, dev = self.env(t)
            with mock.patch.dict(os.environ, env), mock.patch.dict(sys.modules, {'datareel': mock.MagicMock()}), \
                    mock.patch.object(devnode, 'production_root', side_effect=lambda n: devnode.dev_root(n)), \
                    mock.patch.object(devnode.node, 'open_db', side_effect=AssertionError('opened')):
                with self.assertRaisesRegex(ValueError, 'the same node'):
                    devnode.sync('news')

    # review dev.md 8: the node's lock, and an empty node fails cleanly
    def test_node_lock_busy(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {'OSA_DEV_DATA': t}):
            with devnode.node_lock('news'):
                with self.assertRaises(devnode.NodeBusy):
                    with devnode.node_lock('news', wait=False):
                        pass
            with devnode.node_lock('news', wait=False):                 # free again
                pass

    def test_copytest_busy_and_empty(self):
        from osa_oodb import copytest
        fake = mock.MagicMock()
        fake.Reader.return_value.__enter__.return_value.databases.return_value = []
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {'OSA_DEV_DATA': t}), \
                mock.patch.dict(sys.modules, {'datareel': fake}):
            src = devnode.dev_root('news')
            src.mkdir(parents=True)
            (src / 'objrepl.conf').write_text('x')
            lines = []
            with devnode.node_lock('news'):
                self.assertEqual(copytest.run('news', log=lines.append), 1)
            self.assertTrue(any(x.startswith('FAIL ') and 'in use' in x for x in lines), lines)
            lines = []
            self.assertEqual(copytest.run('news', log=lines.append), 1)      # no IndexError on dbs[0]
            self.assertTrue(any(x.startswith('FAIL ') and 'has databases' in x for x in lines), lines)
            self.assertEqual([p.name for p in Path(t).iterdir() if p.name.startswith('osa_dev_copy_')], [])


if __name__ == '__main__':
    unittest.main()

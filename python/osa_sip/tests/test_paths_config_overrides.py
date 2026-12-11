# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the owner's files that left var/ (install 2026-11-02n): the managers' config.json in etc/, the
settings change history in db/settings, the regression overrides in db/regression and the monitors' override record
in db/monitor - each new path, the read fallback to the old var/ path, and a fresh root.
python3 -m unittest tests.test_paths_config_overrides (from python/osa_sip)
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
PY = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(PY / 'osa_news'))

for _name in ('OSA_DATA', 'OSAdata', 'OSAvar', 'OSAetc', 'OSAdb', 'OSAproc', 'OSA_SETTINGS_DIR',
              'OSA_SIP_MANAGER_DIR', 'OSA_NEWS_MANAGER_DIR', 'OSA_REGRESSION_CONFIG', 'OSA_CORE_MAIN_DATA'):
    os.environ.pop(_name, None)

from osa_sip import list_alarm, manager as sipm, settings_store  # noqa: E402
from osa_sip.broker import night_hours  # noqa: E402
from osa_sip.regression import human, manager as regm, store  # noqa: E402
from osa_news import config_paths, manager as news_manager  # noqa: E402
from osa_news.learn import calendar  # noqa: E402


def write(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc) if not isinstance(doc, str) else doc, encoding='utf-8')
    return path


class Root(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'osa_data'
        self.var = self.root / 'var'
        self.etc = self.root / 'etc'
        self.db = self.root / 'db'
        self.env = mock.patch.dict(os.environ, {'OSA_DATA': str(self.root), 'OSAdata': str(self.root),
                                                'OSAvar': str(self.var), 'OSAetc': str(self.etc)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


class ManagerConfigTests(Root):
    def test_etc_twin(self):
        self.assertEqual(sipm.etc_twin(self.var / 'osa_sip_manager'), str(self.etc / 'osa_sip_manager'))
        self.assertEqual(sipm.etc_twin(self.var / 'osa_sip_trader_manager' / 'paper'),
                         str(self.etc / 'osa_sip_trader_manager' / 'paper'))
        self.assertEqual(sipm.etc_twin(self.root / 'cores' / 'personal' / 'var' / 'osa_sip_manager'),
                         str(self.root / 'cores' / 'personal' / 'etc' / 'osa_sip_manager'))
        self.assertIsNone(sipm.etc_twin(Path(self.tmp.name) / 'mgr'))           # a test's own folder
        self.assertEqual(config_paths.etc_twin(self.var / 'osa_news_manager'), self.etc / 'osa_news_manager')

    def test_sip_manager_config_fresh_old_new(self):
        files = sipm.Files(str(self.var / 'osa_sip_manager'))
        new = self.etc / 'osa_sip_manager' / 'config.json'
        old = self.var / 'osa_sip_manager' / 'config.json'
        self.assertEqual(files.config, str(new))                                # fresh root: the new place
        write(old, {'holidays': ['2026-11-26']})
        self.assertEqual(files.config, str(old))                                # before the migration
        self.assertEqual(sipm.load_config(files.config)['holidays'], ['2026-11-26'])
        write(new, {'holidays': ['2026-12-25']})
        self.assertEqual(files.config, str(new))                                # after it
        self.assertEqual(sipm.load_config(files.config)['holidays'], ['2026-12-25'])

    def test_dir_elsewhere_keeps_its_config(self):
        d = Path(self.tmp.name) / 'state'
        self.assertEqual(sipm.Files(str(d)).config, str(d / 'config.json'))

    def test_trader_manager_config(self):
        files = sipm.Files(str(self.var / 'osa_sip_trader_manager' / 'paper'))
        write(self.var / 'osa_sip_trader_manager' / 'paper' / 'config.json', {})
        self.assertTrue(files.config.startswith(str(self.var)))
        write(self.etc / 'osa_sip_trader_manager' / 'paper' / 'config.json', {})
        self.assertEqual(files.config, str(self.etc / 'osa_sip_trader_manager' / 'paper' / 'config.json'))

    def test_regression_config(self):
        old = self.var / 'osa_regression' / 'config.json'
        new = self.etc / 'osa_regression' / 'config.json'
        self.assertEqual(regm.config_file(), str(new))
        write(old, {'placement': 'backup'})
        self.assertEqual(regm.config_file(), str(old))
        write(new, {'placement': 'primary'})
        self.assertEqual(regm.config_file(), str(new))

    def test_news_manager_config(self):
        files = sipm.Files(str(self.var / 'osa_news_manager'))
        write(self.var / 'osa_news_manager' / 'config.json', {})
        self.assertEqual(files.config, str(self.var / 'osa_news_manager' / 'config.json'))
        write(self.etc / 'osa_news_manager' / 'config.json', {})
        self.assertEqual(files.config, str(self.etc / 'osa_news_manager' / 'config.json'))

    def test_holiday_readers_follow_the_config(self):
        old = write(self.var / 'osa_sip_manager' / 'config.json', {'holidays': ['2026-11-26']})
        self.assertIn('2026-11-26', list_alarm._holidays(self.root))
        self.assertEqual(night_hours.holidays_from(self.var), ['2026-11-26'])
        self.assertIn('2026-11-26', news_manager.holidays({}))
        self.assertIn('2026-11-26', calendar.holidays(str(self.root)))
        write(self.etc / 'osa_sip_manager' / 'config.json', {'holidays': ['2026-12-31']})
        old.unlink()
        self.assertIn('2026-12-31', list_alarm._holidays(self.root))
        self.assertEqual(night_hours.holidays_from(self.var), ['2026-12-31'])
        self.assertIn('2026-12-31', news_manager.holidays({}))
        self.assertIn('2026-12-31', calendar.holidays(str(self.root)))
        write(self.etc / 'osa_news_manager' / 'config.json', {'holidays': ['2026-12-24']})
        self.assertIn('2026-12-24', calendar.holidays(str(self.root)))

    def test_settings_targets(self):
        self.assertEqual(settings_store.ManagerTarget.default_path(self.var / 'osa_sip_manager'),
                         self.etc / 'osa_sip_manager' / 'config.json')
        write(self.var / 'osa_news_manager' / 'config.json', {})
        self.assertEqual(settings_store.NewsQueueTarget.default_path(self.var),
                         self.var / 'osa_news_manager' / 'config.json')


class SettingsHistoryTests(Root):
    def test_store_dir(self):
        self.assertEqual(settings_store.default_store_dir(), self.db / 'settings')          # fresh root
        (self.var / 'osa_settings').mkdir(parents=True)
        self.assertEqual(settings_store.default_store_dir(), self.var / 'osa_settings')     # before the migration
        (self.db / 'settings').mkdir(parents=True)
        self.assertEqual(settings_store.default_store_dir(), self.db / 'settings')          # after it
        self.assertEqual(config_paths.settings_history_dir(), self.db / 'settings')
        with mock.patch.dict(os.environ, {'OSA_SETTINGS_DIR': str(Path(self.tmp.name) / 's')}):
            self.assertEqual(settings_store.default_store_dir(), Path(self.tmp.name) / 's')


class RegressionOverrideTests(Root):
    def test_override_file_and_human_load(self):
        old = self.var / 'osa_regression' / 'sip' / 'human.json'
        new = self.db / 'regression' / 'sip' / 'human.json'
        self.assertEqual(store.override_file('sip', 'human.json', self.root), new)
        self.assertFalse(human.load('sip', self.root).present)
        write(old, {'apply': False, 'reason': 'old'})
        self.assertEqual(store.override_file('sip', 'human.json', self.root), old)
        self.assertEqual(human.load('sip', self.root).reason, 'old')
        write(new, {'strength': 0.5, 'reason': 'new'})
        o = human.load('sip', self.root)
        self.assertEqual((o.reason, o.strength, o.apply), ('new', 0.5, True))
        self.assertEqual(config_paths.regression_override('sip', 'human.json'), new)

    def test_frozen_fit_from_db(self):
        doc = {'generated': store.stamp_now(), 'phases': {}}
        write(self.db / 'regression' / 'sip' / 'human.json', {'freeze': True})
        write(self.db / 'regression' / 'sip' / 'frozen.json', dict(doc, schema=store.SCHEMA, model='sip'))
        got, why, o = human.read('sip', self.root)
        self.assertEqual(why, '')
        self.assertTrue(o.freeze)
        self.assertEqual(got['generated'], doc['generated'])


class HumanActionsTests(Root):
    def test_human_actions_file(self):
        old = self.var / 'osa_monitor' / 'human_actions.jsonl'
        new = self.db / 'monitor' / 'human_actions.jsonl'
        self.assertEqual(config_paths.human_actions_file(), new)
        write(old, '{}\n')
        self.assertEqual(config_paths.human_actions_file(), old)
        write(new, '{}\n')
        self.assertEqual(config_paths.human_actions_file(), new)


if __name__ == '__main__':
    unittest.main()

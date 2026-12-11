# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""max_orders_per_day: virtual / replay cores have their own range (paper and live keep 500)."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from osa_sip import hot_reload as hr  # noqa: E402
from osa_sip import settings_store as store  # noqa: E402


class VirtualOrdersPerDayTests(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        self.tmp = tempfile.TemporaryDirectory()
        self.main = self.tmp.name
        patcher = mock.patch.dict(os.environ, {'OSA_DEV_DATA': self.main})     # DEV's cores ($OSA_DEV_DATA/cores since 12/04/2026): the scratch main root here
        patcher.start()
        self.addCleanup(patcher.stop)
        for core, mode in (('virt', 'virtual'), ('rep', 'replay'), ('pap', 'paper')):
            os.makedirs(os.path.join(self.main, 'cores', core, 'trading'))
            with open(os.path.join(self.main, 'cores', core, 'core.json'), 'w') as f:
                json.dump({'name': core, 'run_mode': mode}, f)

    def tearDown(self):
        self.tmp.cleanup()

    def path(self, core):
        return os.path.join(self.main, 'cores', core, 'trading', 'trade_settings_paper.json')

    def errs(self, mode, n):
        return [e for e in hr.catalog_errors('/x/trade_settings_paper.json', {'max_orders_per_day': n}, mode)
                if e.startswith('max_orders_per_day')]

    def test_paper_keeps_500(self):
        self.assertEqual(self.errs('paper', 500), [])
        self.assertTrue(self.errs('paper', 5000))

    def test_virtual_and_replay_allow_5000(self):
        self.assertEqual(self.errs('virtual', 5000), [])
        self.assertEqual(self.errs('replay', 5000), [])
        self.assertTrue(self.errs('virtual', 20000))

    def test_live_target_ignores_virtual_flag(self):
        t = store.AccountTarget('/x/trade_settings_live.json', 'live', virtual=True)
        self.assertFalse(t.virtual)

    def test_validate_reads_the_core_run_mode(self):
        for core, ok in (('virt', True), ('rep', True), ('pap', False)):
            errors = [e for e in hr.validate('trade_settings', self.path(core), {'max_orders_per_day': 5000},
                                             self.main, core) if 'max_orders_per_day' in e]
            self.assertEqual(errors == [], ok, (core, errors))
        errors = hr.validate('trade_settings', os.path.join(self.main, 'trading', 'trade_settings_paper.json'),
                             {'max_orders_per_day': 5000}, self.main, '')
        self.assertTrue(any('max_orders_per_day' in e for e in errors))


class RegularSessionOrderTests(unittest.TestCase):
    def errs(self, **kw):
        return [e for e in hr.catalog_errors('/x/trade_settings_paper.json', kw, 'virtual')
                if e.startswith('Regular session')]

    def test_entry_end_may_equal_manage_end(self):
        self.assertEqual(self.errs(entry_start='09:35', entry_end='15:50', manage_end='15:50', flatten_at='15:55'), [])

    def test_bad_orders_still_refused(self):
        self.assertTrue(self.errs(entry_start='09:35', entry_end='15:52', manage_end='15:50', flatten_at='15:55'))
        self.assertTrue(self.errs(entry_start='09:35', entry_end='15:50', manage_end='15:55', flatten_at='15:55'))
        self.assertTrue(self.errs(entry_start='15:50', entry_end='15:50', manage_end='15:50', flatten_at='15:55'))


if __name__ == '__main__':
    unittest.main()

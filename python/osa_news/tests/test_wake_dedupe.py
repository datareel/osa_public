# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The trader wake / SIP run ask dedupe (manager.NewsManager.wake): one wake per (symbol, rule, trading day) unless
the rating escalates. JHX 11/09: one "uplisting / index add" story (re-added to the hot list twice after aging off,
then a second publisher's item) asked SIP for 3 runs (11:08:57, 14:10:03, 18:03:31). The C++ news manager runs the
same code in its Python hot worker (cpp_worker.Worker -> NewsManager subclass), tested here too."""

import datetime
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import HERE

sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_sip'))

from osa_news import hot as H  # noqa: E402
from osa_news import manager as M  # noqa: E402

UTC = datetime.timezone.utc
MON = datetime.datetime(2026, 11, 9, 16, 8, 57, tzinfo=UTC)          # Monday 11:08:57 ET
T2 = datetime.datetime(2026, 11, 9, 19, 10, 3, tzinfo=UTC)           # 14:10:03 ET
T3 = datetime.datetime(2026, 11, 9, 23, 3, 31, tzinfo=UTC)           # 18:03:31 ET
TUE = datetime.datetime(2026, 11, 10, 14, 0, 0, tzinfo=UTC)          # Tuesday 09:00 ET


def entry(key, sym='JHX', rating='up_lot', rule='uplisting / index add', after=None):
    return {'key': f"{key}:{sym}", 'symbol': sym, 'rating': rating, 'rating_after': after or rating, 'rule': rule,
            'title': f"{sym} to join the index"}


class WakeDedupeTest(unittest.TestCase):
    def manager(self, now=MON):
        import test_manager as T
        case = T.ManagerTest('test_fast_and_slow_windows')
        m = case.make([T.FakeApi('a', 'market_wide')], now=now.timestamp())
        self.data = case.data
        os.makedirs(H.hot_dir(self.data), exist_ok=True)
        return m

    def wakes(self, m, items):
        """Calls wake for each (entry, time); returns the SIP 'run' asks and the trader_wake writes."""
        asks, wakes = [], []
        path = os.path.join(H.hot_dir(self.data), 'trader_wake')
        with mock.patch.object(M.sipm, 'manager_pid', return_value=123), \
                mock.patch.object(M.sipm, 'send', side_effect=lambda f, cmd, **kw: asks.append(kw.get('why'))):
            for e, t in items:
                if os.path.exists(path):
                    os.remove(path)
                m.wake(e, t.timestamp())
                if os.path.exists(path):
                    with open(path) as h:
                        wakes.append(json.load(h)['key'])
        return asks, wakes

    def test_jhx_one_wake_a_day(self):
        m = self.manager()
        asks, wakes = self.wakes(m, [(entry('c17a'), MON), (entry('c17a'), T2), (entry('0f5d'), T3)])
        self.assertEqual(len(asks), 1)
        self.assertEqual(wakes, ['c17a:JHX'])
        with open(os.path.join(H.hot_dir(self.data), 'wake_dedupe.json')) as h:
            st = json.load(h)
        self.assertEqual(st, {'day': '2026-11-09', 'woken': {'JHX|uplisting / index add': 2}})

    def test_escalation_wakes_again_once(self):
        m = self.manager()
        asks, wakes = self.wakes(m, [(entry('a'), MON), (entry('b', after='explode'), T2),
                                     (entry('c', after='explode'), T3), (entry('d'), T3 + datetime.timedelta(minutes=10))])
        self.assertEqual(wakes, ['a:JHX', 'b:JHX'])
        self.assertEqual(len(asks), 2)

    def test_other_rule_other_symbol_next_day(self):
        m = self.manager()
        asks, wakes = self.wakes(m, [(entry('a'), MON), (entry('b', rule='acquisition'), T2),
                                     (entry('c', sym='ACME'), T3), (entry('d'), TUE)])
        self.assertEqual(wakes, ['a:JHX', 'b:JHX', 'c:ACME', 'd:JHX'])
        self.assertEqual(len(asks), 4)

    def test_gap_still_applies_and_does_not_mark(self):
        m = self.manager()
        _, wakes = self.wakes(m, [(entry('a'), MON), (entry('b', sym='ACME'), MON + datetime.timedelta(seconds=30)),
                                  (entry('c', sym='ACME'), MON + datetime.timedelta(seconds=400))])
        self.assertEqual(wakes, ['a:JHX', 'c:ACME'])                 # ACME inside the 300 s gap: not woken, not marked

    def test_wake_inside_gap_is_deferred(self):
        """PROD 16ab43c: a wake inside the gap is kept (the newest) and sent when the gap ends."""
        m = self.manager()
        t0 = MON.timestamp()
        self.wakes(m, [(entry('a'), MON)])
        m.wake(entry('b', sym='ACME'), t0 + 30)
        m.wake(entry('c', sym='BETA'), t0 + 60)                       # the newest one is kept
        self.assertEqual(m.deferred_wake['key'], 'c:BETA')
        path = os.path.join(H.hot_dir(self.data), 'trader_wake')
        os.remove(path)
        with mock.patch.object(M.sipm, 'manager_pid', return_value=0):
            m.send_deferred_wake(t0 + 200)                            # still inside the gap: nothing
            self.assertFalse(os.path.exists(path))
            m.send_deferred_wake(t0 + 300)
        with open(path) as h:
            self.assertEqual(json.load(h)['key'], 'c:BETA')
        self.assertIsNone(m.deferred_wake)

    def test_survives_a_restart(self):
        m = self.manager()
        self.wakes(m, [(entry('a'), MON)])
        m2 = M.NewsManager(m.files, m.config_path, data=self.data)
        asks, wakes = self.wakes(m2, [(entry('a'), T2)])
        self.assertEqual((asks, wakes), ([], []))

    def test_shadow_records_nothing(self):
        m = self.manager()
        m.config['wake_trader'] = m.config['wake_sip'] = False
        self.wakes(m, [(entry('a'), MON)])
        self.assertFalse(os.path.exists(os.path.join(H.hot_dir(self.data), 'wake_dedupe.json')))
        m.config['wake_trader'] = m.config['wake_sip'] = True
        _, wakes = self.wakes(m, [(entry('a'), T2)])
        self.assertEqual(wakes, ['a:JHX'])

    def test_queue_wake_counts(self):
        m = self.manager()
        m.wake_queue(MON.timestamp() - 3600 * 7, [entry('a')], 'open')   # 04:08 ET queue pass woke for JHX
        asks, wakes = self.wakes(m, [(entry('a'), MON)])
        self.assertEqual((asks, wakes), ([], []))

    def test_cpp_manager_hot_worker_same(self):
        """The C++ manager's Python hot worker (cpp_worker.Worker) is a NewsManager: the same dedupe."""
        m = self.manager()
        from osa_news import cpp_worker
        w = cpp_worker.Worker({'op': 'init', 'dir': os.path.join(self.data, 'var', 'osa_news_manager_cpp'),
                               'config': m.config_path, 'data': self.data, 'shadow': False})
        try:
            asks, wakes = self.wakes(w.mgr, [(entry('c17a'), MON), (entry('c17a'), T2), (entry('0f5d'), T3),
                                             (entry('x', after='explode'), T3 + datetime.timedelta(minutes=6))])
            self.assertEqual(wakes, ['c17a:JHX', 'x:JHX'])
            self.assertEqual(len(asks), 2)
        finally:
            w.quit()


if __name__ == '__main__':
    unittest.main()

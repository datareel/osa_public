# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
US market early closes (osa_sip/market_calendar.py and its C++ twin cpp/osa_managers/market_calendar.h): the list,
the config override, the time shifts, and what moves on 2026-11-27 / 2026-12-24 in the SIP manager, the trader
manager, the trader's settings and session, and the SIP list phase; a normal day stays the same.
python3 -m unittest tests.test_market_calendar (from python/osa_sip).
"""

import datetime
import json
import os
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ['TZ'] = 'America/New_York'
time.tzset()

from osa_sip import manager as m  # noqa: E402
from osa_sip import market_calendar as mc  # noqa: E402
from osa_sip import report_movers  # noqa: E402
from osa_sip import trader_manager as tm  # noqa: E402
from osa_sip.broker import risk  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402

THANKS_FRI, XMAS_EVE, NORMAL = datetime.date(2026, 11, 27), datetime.date(2026, 12, 24), datetime.date(2026, 11, 25)
HALF_DAYS = (THANKS_FRI, XMAS_EVE)


def hm(ts):
    return datetime.datetime.fromtimestamp(ts).strftime('%H:%M')


class CalendarTests(unittest.TestCase):
    def test_builtin_list_is_the_nyse_one(self):
        t = mc.merge(None)
        for d in ('2026-11-27', '2026-12-24', '2027-11-26', '2028-07-03', '2028-11-24'):
            self.assertEqual(t[d], 13 * 60, d)
        for d in ('2027-07-02', '2027-12-24', '2026-11-25', '2026-07-02'):     # not NYSE early closes
            self.assertNotIn(d, t)

    def test_config_override(self):
        t = mc.merge({'2026-11-27': None, '2026-12-31': '13:00', '_about': 'x', '2026-12-24': 'bad'})
        self.assertNotIn('2026-11-27', t)
        self.assertNotIn('2026-12-24', t)
        self.assertEqual(t['2026-12-31'], 780)
        self.assertIn('2027-11-26', t)

    def test_reads_the_sip_manager_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            var = Path(tmp) / 'var'
            (var / 'osa_sip_manager').mkdir(parents=True)
            (var / 'osa_sip_manager' / 'config.json').write_text(json.dumps(
                {'holidays': ['2026-11-26'], 'early_closes': {'2026-12-24': None, '2026-12-31': '12:00'}}))
            t = mc.early_closes_from(var)
            self.assertEqual((t.get('2026-11-27'), t.get('2026-12-24'), t.get('2026-12-31')), (780, None, 720))
            (var / 'osa_sip_manager' / 'config.json').write_text('{"early_closes": ')       # unreadable
            self.assertEqual(mc.early_closes_from(var), mc.merge(None))

    def test_shifts(self):
        c = 780
        cases = {'04:00': '04:00', '09:30': '09:30', '10:30': '10:30', '12:00': '12:00', '12:30': '12:00',
                 '14:00': '12:00', '15:00': '12:00', '15:30': '12:30', '15:55': '12:55', '16:00': '13:00',
                 '16:05': '13:05', '16:35': '13:35', '19:00': '16:00', '19:50': '16:50', '19:55': '16:55',
                 '20:00': '17:00', '20:15': '20:15', '03:40': '03:40'}
        for a, b in cases.items():
            self.assertEqual(mc.shift_hhmm(a, c), b, a)
            self.assertEqual(mc.shift_hhmm(a, 960), a, a)            # a normal day: unchanged
        self.assertEqual(mc.shift_hhmm('not a time', c), 'not a time')

    def test_close_and_extended_end(self):
        for d in HALF_DAYS:
            self.assertEqual((mc.close_minute(d), mc.extended_end_minute(d)), (780, 1020))
        self.assertEqual((mc.close_minute(NORMAL), mc.extended_end_minute(NORMAL)), (960, 1200))

    def test_cpp_header_has_the_same_list(self):
        from osa_sip import prod_bin
        header = prod_bin.prod_repo() / 'cpp' / 'osa_managers' / 'market_calendar.h'     # osa_prod's C++ managers
        if not header.exists():
            self.skipTest(f'no osa_prod checkout ({header})')
        text = header.read_text()
        for d, t in mc.EARLY_CLOSES.items():
            h, mm = t.split(':')
            self.assertIn(f'{{"{d}", {int(h) * 60 + int(mm)}}}', text, d)


class SessionTests(unittest.TestCase):
    def at(self, d, t):
        return datetime.datetime.combine(d, datetime.time(*map(int, t.split(':'))))

    def test_trader_session_of(self):
        for d in HALF_DAYS:
            self.assertEqual(risk.session_of(self.at(d, '12:59')), 'regular')
            self.assertEqual(risk.session_of(self.at(d, '13:00')), 'post')
            self.assertEqual(risk.session_of(self.at(d, '16:59')), 'post')
            self.assertIsNone(risk.session_of(self.at(d, '17:00')))
            self.assertEqual(risk.session_of(self.at(d, '09:00')), 'pre')
        self.assertEqual(risk.session_of(self.at(NORMAL, '13:00')), 'regular')
        self.assertEqual(risk.session_of(self.at(NORMAL, '16:00')), 'post')
        self.assertEqual(risk.session_of(self.at(NORMAL, '19:59')), 'post')
        self.assertIsNone(risk.session_of(self.at(NORMAL, '20:00')))

    def test_sip_list_phase(self):
        for d in HALF_DAYS:
            self.assertEqual(report_movers.session_phase(self.at(d, '12:55')), 'regular')
            self.assertEqual(report_movers.session_phase(self.at(d, '13:05')), 'post')
        self.assertEqual(report_movers.session_phase(self.at(NORMAL, '13:05')), 'regular')
        self.assertEqual(report_movers.session_phase(self.at(NORMAL, '16:05')), 'post')

    def test_trader_settings(self):
        s = TradeSettings()
        for d in HALF_DAYS:
            t = mc.shift_settings(s, d)
            self.assertEqual((t.entry_end, t.manage_end, t.flatten_at), ('12:30', '12:50', '12:55'))
            self.assertEqual((t.post_entry_start, t.post_entry_end, t.ext_manage_end, t.ext_flatten_at),
                             ('13:05', '16:00', '16:45', '16:50'))       # the 19:50 flatten (11/13)
            self.assertEqual((t.entry_start, t.pre_entry_start, t.news_night_flatten), (s.entry_start, '04:00',
                                                                                       s.news_night_flatten))
            self.assertEqual(risk.end_times(t), ('12:50', '12:55') if not t.extended_hours else ('16:45', '16:50'))
        self.assertIs(mc.shift_settings(s, NORMAL), s)


class ManagerTests(unittest.TestCase):
    def test_sip_planner_anchors_and_windows(self):
        cfg = m.load_config(None)
        p = m.Planner(cfg, m.Estimator(cfg, []))
        for d in HALF_DAYS:
            self.assertEqual([(hm(t), a['name']) for t, a in p.anchors(d)],
                             [('09:30', 'open'), ('13:00', 'close'), ('17:00', 'after-hours close')])
            self.assertEqual(hm(p.next_slot(m.at_time(d, '12:01'))), '12:05')     # the five minute close window
            self.assertIsNone(p.latest_slot(m.at_time(d, '17:00')))               # no cadence after 17:00
            self.assertEqual(hm(p.latest_slot(m.at_time(d, '16:59'))), '16:30')
            D, t, a = p.deadline(m.at_time(d, '12:00'))
            self.assertEqual((hm(t), a['name']), ('13:00', 'close'))
        self.assertEqual([hm(t) for t, _ in p.anchors(NORMAL)], ['09:30', '16:00', '20:00'])
        self.assertEqual(hm(p.next_slot(m.at_time(NORMAL, '12:01'))), '12:15')
        off = m.Planner(dict(cfg, early_closes={'2026-11-27': None}), m.Estimator(cfg, []))
        self.assertEqual([hm(t) for t, _ in off.anchors(THANKS_FRI)], ['09:30', '16:00', '20:00'])

    def test_trader_manager_schedule(self):
        s = tm.Schedule(dict(tm.DEFAULT_CONFIG))
        for d in HALF_DAYS:
            self.assertEqual([hm(t) for t in s.flatten_slots(d)], ['12:55', '16:50'])
            self.assertIsNone(s.next_cycle(m.at_time(d, '16:45') + 30))
            self.assertTrue(s.fast_window(m.at_time(d, '16:49')))
            self.assertFalse(s.fast_window(m.at_time(d, '16:50')))
            self.assertEqual(hm(s.next_cycle(m.at_time(d, '12:51'))), '13:00')      # 12:55 is the flatten's minute
        self.assertEqual([hm(t) for t in s.flatten_slots(NORMAL)], ['15:55', '19:50'])
        self.assertTrue(s.fast_window(m.at_time(NORMAL, '19:49')))
        off = tm.Schedule(dict(tm.DEFAULT_CONFIG), early_closes=lambda: mc.merge({'2026-11-27': None}))
        self.assertEqual([hm(t) for t in off.flatten_slots(THANKS_FRI)], ['15:55', '19:50'])



class NoSwitchWindows(unittest.TestCase):
    """The no-switch windows move with an early close (osa_prod osacal::no_switch_windows, osa_calendar no-switch)."""
    TABLE = {'2026-11-27': 13 * 60}

    def test_normal_and_early_days(self):
        self.assertEqual(mc.no_switch_windows('2026-11-30', self.TABLE),
                         [('03:50', '04:15'), ('09:25', '09:35'), ('15:50', '16:05'), ('19:45', '20:05')])
        self.assertEqual(mc.no_switch_windows('2026-11-27', self.TABLE),
                         [('03:50', '04:15'), ('09:25', '09:35'), ('12:50', '13:05'), ('16:45', '17:05')])
        self.assertEqual(mc.in_no_switch('2026-11-27', '12:55', self.TABLE), '12:50-13:05')
        self.assertEqual(mc.in_no_switch('2026-11-27', '15:55', self.TABLE), '')
        self.assertEqual(mc.in_no_switch('2026-11-30', '15:55', self.TABLE), '15:50-16:05')
        self.assertEqual(mc.in_no_switch('2026-11-30', '20:05', self.TABLE), '')    # end exclusive

    def test_cli_and_steps(self):
        import io
        from contextlib import redirect_stdout
        from osa_sip import scheduled_steps as ss
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.dict(os.environ, {'OSAvar': d}):
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(mc.main(['no-switch', '2026-12-24']), 0)
            self.assertEqual(buf.getvalue().split(), ['0350-0415', '0925-0935', '1250-1305', '1645-1705'])
            ts = time.mktime((2026, 11, 27, 16, 50, 0, 0, 0, -1))
            self.assertEqual(ss.in_no_switch(ts, self.TABLE), '16:45-17:05')
            self.assertEqual(ss.in_no_switch(time.mktime((2026, 11, 27, 19, 50, 0, 0, 0, -1)), self.TABLE), '')
            self.assertEqual(ss.in_no_switch(time.mktime((2026, 11, 30, 19, 46, 0, 0, 0, -1)), self.TABLE),
                             '19:45-20:05')


if __name__ == '__main__':
    unittest.main()

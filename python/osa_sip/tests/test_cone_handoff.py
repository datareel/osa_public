# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP run's forecast cone hand-off (osa_sip/forecast/handoff.py, the port of osa_prod's cpp/osa_sip_run/
sip_run_cone.h): the switch, the two input files, the detached cone and its log line, the run's wiring, and the
parity with osa_prod's C++ run (osa_sip_run with OSA_SIP_CONE=on, which starts osa_prod's osa_sip_cone) on a
recorded run snapshot (run_parity.py stage cone; skipped without osa_prod's build or a snapshot).
"""

from __future__ import annotations

import datetime
import json
import os
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import pandas as pd  # noqa: E402

from fakes import END  # noqa: E402
from osa_sip.forecast import handoff  # noqa: E402

os.environ.setdefault('TZ', 'America/New_York')
time.tzset()

ET = 'America/New_York'


def et(s: str) -> int:
    return int(pd.Timestamp(s, tz=ET).timestamp())


def line(sym, ts, period='5d', interval='5m', o=1.0, h=2.0, lo=0.5, c=1.5, v=100.0, k='m'):
    return json.dumps({'k': k, 's': sym, 'ts': ts, 'o': o, 'h': h, 'l': lo, 'c': c, 'v': v, 'f': 1, 'p': period,
                       'i': interval})


class SwitchTests(unittest.TestCase):
    def test_env_wins_else_the_flag_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(handoff.enabled(d, {}))
            self.assertTrue(handoff.enabled(d, {'OSA_SIP_CONE': 'on'}))
            self.assertTrue(handoff.enabled(d, {'OSA_SIP_CONE': 'YES'}))
            flag = Path(d, 'var', 'osa_sip_run_cpp', 'cone.on')
            flag.parent.mkdir(parents=True)
            flag.touch()
            self.assertTrue(handoff.enabled(d, {}))
            self.assertTrue(handoff.enabled(d, {'OSA_SIP_CONE': 'maybe'}))      # not a word: the file decides
            self.assertFalse(handoff.enabled(d, {'OSA_SIP_CONE': 'off'}))
            self.assertFalse(handoff.enabled(d, {'OSA_SIP_CONE': '0'}))

    def test_off_writes_and_starts_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(handoff.forecast_cone(d, '20261118_103001', 'regular', [], [], '5m', 0, env={}))
            self.assertFalse(Path(d, 'proc').exists())


class InputFileTests(unittest.TestCase):
    NOW = et('2026-11-18 10:30:01')

    def test_bars_today_from_4am_closed_bars_and_the_prior_session(self):
        lines = [
            line('AAA', et('2026-11-17 09:25')),             # prior day pre-market: not in the prior session
            line('AAA', et('2026-11-17 09:30')),
            line('AAA', et('2026-11-17 15:55')),
            line('AAA', et('2026-11-17 16:00')),             # after hours: no
            line('AAA', et('2026-11-16 10:00')),             # an older session: no
            line('AAA', et('2026-11-18 03:55')),             # before 04:00: no
            line('AAA', et('2026-11-18 04:00')),
            line('AAA', et('2026-11-18 10:25')),             # closes at 10:30:00 <= now: yes
            line('AAA', et('2026-11-18 10:30')),             # still open: no
            line('ZZZ', et('2026-11-18 10:00')),             # not a pick: no
            line('SPY', et('2026-11-18 10:00'), c=float('nan')),
            line('AAA', et('2026-11-18 10:00'), interval='1m'),     # another interval: no
            json.dumps({'k': 'd', 's': 'AAA', 'd': '2026-11-18', 'o': 1, 'h': 1, 'l': 1, 'c': 1, 'v': 1, 'f': 1,
                        'p': '1y', 'i': '1d'}),
        ]
        csv = handoff.bars_csv(handoff.minute_bars(lines), ['AAA'], '5m', self.NOW).splitlines()
        self.assertEqual(csv[0], 'symbol,time_et,open,high,low,close,volume,final')
        self.assertEqual([r.split(',')[1] for r in csv[1:]],
                         ['2026-11-17 09:30', '2026-11-17 15:55', '2026-11-18 04:00', '2026-11-18 10:25',
                          '2026-11-18 10:00'])
        self.assertEqual(csv[1], 'AAA,2026-11-17 09:30,1,2,0.5,1.5,100,1')
        self.assertEqual(csv[-1], 'SPY,2026-11-18 10:00,1,2,0.5,,100,1')       # NaN: an empty cell

    def test_later_key_wins_a_bar_and_printf_g(self):
        ts = et('2026-11-18 10:00')
        lines = [line('AAA', ts, period='5d', c=1.23456789012345),
                 line('AAA', ts, period='finviz', c=2.5),          # "AAA|finviz|5m" sorts after "AAA|5d|5m"
                 line('AAA', ts, period='1d', c=9.0)]
        csv = handoff.bars_csv(handoff.minute_bars(lines), ['AAA'], '5m', self.NOW).splitlines()
        self.assertEqual(csv[1:], ['AAA,2026-11-18 10:00,1,2,0.5,2.5,100,1'])
        lines = [line('AAA', ts, c=1.23456789012345, v=123456789.0)]
        self.assertEqual(handoff.bars_csv(handoff.minute_bars(lines), ['AAA'], '5m', self.NOW).splitlines()[1],
                         'AAA,2026-11-18 10:00,1,2,0.5,1.23456789,123456789,1')

    def test_us_eastern_whatever_the_process_tz(self):
        lines = [line('AAA', et('2026-11-17 15:55')), line('AAA', et('2026-11-18 04:00')),
                 line('AAA', et('2026-11-18 10:25'))]
        want = handoff.bars_csv(handoff.minute_bars(lines), ['AAA'], '5m', self.NOW)
        with unittest.mock.patch.dict(os.environ, {'TZ': 'UTC'}):
            time.tzset()
            try:
                got = handoff.bars_csv(handoff.minute_bars(lines), ['AAA'], '5m', self.NOW)
            finally:
                os.environ['TZ'] = 'America/New_York'
            time.tzset()
        self.assertEqual(got, want)
        self.assertEqual(len(want.splitlines()), 4)

    def test_windows_keys_in_order_tuples_lists_missing_null(self):
        import numpy as np
        row = {'Ticker': 'AAA', 'Entry_Window_Min': (600.0, 630.0), 'Peak_Window_Min': [np.float64(700.5), None],
               'Bounce_Window_Min': (float('nan'), float('nan')), 'Runup_P50': np.float64(0.05),
               'Profile_Days': np.int64(14), 'Session_Phase': 'regular', 'Dip_P40': float('nan'), 'Other': 1}
        doc = handoff.windows_json([('day', row), ('pre', {'Ticker': 'BBB'})])
        self.assertTrue(doc.endswith('\n'))
        got = json.loads(doc)
        self.assertEqual(list(got[0]), ['Ticker', 'List'] + list(handoff.KEYS))
        self.assertEqual(got[0]['Entry_Window_Min'], [600.0, 630.0])
        self.assertEqual(got[0]['Peak_Window_Min'], [700.5, None])
        self.assertEqual(got[0]['Bounce_Window_Min'], [None, None])
        self.assertIsNone(got[0]['Dip_P40'])
        self.assertIsNone(got[0]['Runup_P95'])
        self.assertEqual(got[0]['Profile_Days'], 14)
        self.assertEqual(got[1], {'Ticker': 'BBB', 'List': 'pre', **{k: None for k in handoff.KEYS}})
        self.assertIn('\n {\n  "Ticker": "AAA",\n  "List": "day",\n  "Entry_Window_Min": [\n   600.0,', doc)


class SpawnTests(unittest.TestCase):
    def wait_log(self, d, n=1):
        log = Path(d, 'logs', 'osa_sip_cone.log')
        for _ in range(200):
            if log.exists() and len(log.read_text().splitlines()) >= n:
                return log.read_text().splitlines()
            time.sleep(0.05)
        self.fail('no cone log line')

    def test_waiter_logs_the_exit_code_and_a_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            p = handoff.spawn('20261118_103001', 'regular', d, ['/bin/sh', '-c', 'echo cone says hi; exit 3'])
            self.assertIsNotNone(p)
            p.wait(30)
            self.assertEqual(self.wait_log(d), ['20261118_103001 regular exit 3'])
            self.assertIn('cone says hi', Path(d, 'logs', 'osa_sip_cone.out').read_text())
            handoff.spawn('20261118_103002', 'pre', d, ['/bin/sh', '-c', 'exit 124']).wait(30)
            self.assertEqual(self.wait_log(d, 2)[1], '20261118_103002 pre exit 124 (timed out at 20 s)')

    def test_cone_command_is_the_python_cone_with_osa_sip_cone_arguments(self):
        cmd = handoff.cone_command('20261118_103001', 'post', '/data')
        self.assertEqual(cmd[1:], ['-m', 'osa_sip.forecast.cone', '--stamp', '20261118_103001', '--phase', 'post',
                                   '--data', '/data'])

    def test_hand_off_writes_both_files_then_starts_the_cone(self):
        with tempfile.TemporaryDirectory() as d:
            ts = et('2026-11-18 10:00')
            p = handoff.forecast_cone(d, '20261118_103001', 'regular', [('day', {'Ticker': 'AAA'})],
                                      [line('AAA', ts)], '5m', InputFileTests.NOW, env={'OSA_SIP_CONE': 'on'},
                                      command=['/bin/sh', '-c', 'test -f "$0"', str(Path(d, 'proc', 'osa_forecast',
                                               'inputs', '20261118_103001', 'windows.json'))])
            p.wait(30)
            self.assertEqual(self.wait_log(d), ['20261118_103001 regular exit 0'])     # the inputs were there first
            folder = Path(d, 'proc', 'osa_forecast', 'inputs', '20261118_103001')
            self.assertEqual(sorted(x.name for x in folder.iterdir()), ['bars_5m.csv', 'windows.json'])
            self.assertEqual(oct(Path(d, 'proc', 'osa_forecast').stat().st_mode & 0o777), '0o700')


class RunWiringTests(unittest.TestCase):
    """pipeline.run hands its lists to the cone after its outputs, only when the cone is on and only for a run that
    publishes (not a shadow run on a snapshot)."""

    @classmethod
    def setUpClass(cls):
        from osa_sip import model_params
        cls.tier = model_params.SIP_DEFAULTS['price_tier_max']
        model_params.SIP_DEFAULTS['price_tier_max'] = 0.0

    @classmethod
    def tearDownClass(cls):
        from osa_sip import model_params
        model_params.SIP_DEFAULTS['price_tier_max'] = cls.tier

    def run_once(self, env):
        from fakes import FakeProvider
        from osa_sip import pipeline
        from osa_sip.config import Paths, Settings
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = Paths(Path(tmp.name))
        settings = Settings(tech_gate=False, source='none', request_delay=0, charts=False, intraday_timing=False)
        started = []
        with unittest.mock.patch.dict(os.environ, {'OSA_UPLOAD': '0', **env}), \
                unittest.mock.patch.object(handoff, 'spawn', lambda *a, **k: started.append(a) or 'proc'):
            result = pipeline.run(['RUN', 'QUIET'], settings, paths, FakeProvider(),
                                  now=(END + pd.offsets.BDay(1)).to_pydatetime().replace(hour=10, minute=30))
        # the fakes' bars end on the business day before today: the run is the next business day (a weekday) at 10:30
        return paths, result, started

    def test_off_by_default(self):
        paths, result, started = self.run_once({'OSA_SNAPSHOTS': 'off'})
        self.assertFalse(result.results.empty)
        self.assertEqual(started, [])
        self.assertFalse((paths.root / 'proc' / 'osa_forecast').exists())

    def test_on_writes_the_inputs_of_the_lists_and_starts_the_cone(self):
        paths, result, started = self.run_once({'OSA_SIP_CONE': 'on', 'OSA_SNAPSHOTS': 'off'})
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0][:3], (result.stamp, 'regular', paths.root))
        folder = paths.root / 'proc' / 'osa_forecast' / 'inputs' / result.stamp
        win = json.loads((folder / 'windows.json').read_text())
        self.assertEqual([(w['List'], w['Ticker']) for w in win],
                         [('day', r['Ticker']) for r in result.daytrade] +
                         [('regular', r['Ticker']) for r in result.daytrade])     # regular: the session list = the day list
        self.assertTrue(win)
        bars = (folder / 'bars_5m.csv').read_text().splitlines()
        self.assertEqual(bars[0], 'symbol,time_et,open,high,low,close,volume,final')
        self.assertTrue(len(bars) > 1)                  # the recorder kept the bars with the snapshots off
        self.assertTrue(all(r.split(',')[1][:10] == str(END.date()) for r in bars[1:]), bars[:3])   # the prior session
        self.assertFalse(list((paths.archive / 'inputs').glob('*/READY')) if (paths.archive / 'inputs').exists() else [])
        self.assertEqual(result.cone, 'proc')

    def test_a_failed_hand_off_never_fails_the_run(self):
        with unittest.mock.patch.object(handoff, 'write_inputs', side_effect=OSError('disk full')):
            paths, result, started = self.run_once({'OSA_SIP_CONE': 'on', 'OSA_SNAPSHOTS': 'off'})
        self.assertFalse(result.results.empty)
        self.assertEqual(started, [])


class RecordedRunParityTests(unittest.TestCase):
    """osa_prod's C++ run and cone against the Python run and cone on one recorded production snapshot (read only):
    $OSA_CONE_PARITY_SNAPSHOT (a folder), else the newest ready snapshot of $OSA_DATA (~/osa_data)."""

    def test_recorded_run(self):
        from osa_sip import prod_bin, run_parity, snapshot
        from osa_sip.config import Paths
        if not (prod_bin.built('osa_sip_run') and prod_bin.built('osa_sip_cone')):
            self.skipTest("osa_prod's osa_sip_run / osa_sip_cone not built")
        paths = Paths(Path(os.environ.get('OSA_DATA') or Path.home() / 'osa_data'))
        folder = os.environ.get('OSA_CONE_PARITY_SNAPSHOT')
        ready = [Path(folder)] if folder else snapshot.ready(paths)
        if not ready:
            self.skipTest(f"no recorded run snapshot in {snapshot.inputs_dir(paths)}")
        with tempfile.TemporaryDirectory() as work:
            res = run_parity.check(ready[-1], Path(work), run_parity.BINARY, paths, ('select', 'lists', 'cone'))
        self.assertTrue(res.get('stages'), res)
        cone = [s for s in res['stages'] if s['stage'].startswith('cone:')]
        self.assertEqual([s['stage'] for s in cone], ['cone:bars_5m.csv', 'cone:windows.json', 'cone:log',
                                                      'cone:document', 'cone:jsonl', 'cone:charts'])
        bad = [s for s in res['stages'] if not s['match']]
        self.assertEqual(bad, [], json.dumps(res)[:2000])


if __name__ == '__main__':
    unittest.main()

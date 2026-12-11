# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP screeners, one primary (12/02, DEV twin of osa_prod e8bfd8f multi-screener): the SIP manager's primary
screener (Manager.refresh_screener), the every_min / all_days daily jobs (the screener AI tick), and the screener
tool's AI limits, option merge and schedule (python/osa_screener/osa_screener.py). Offline: no feed, no AI call.

    cd python/osa_sip && python3 -m unittest tests.test_multi_screener
"""

import datetime
import json
import logging
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE.parents[2] / 'osa_screener'))

from osa_sip import manager as sipm  # noqa: E402
import osa_screener as scr  # noqa: E402


def at(day, h, m):
    return time.mktime(datetime.datetime.combine(day, datetime.time(h, m)).timetuple())


def bare_manager(data_dir, extra=(), production_root=None):
    """A Manager with only what refresh_screener uses (no lock, no files, no registry)."""
    m = object.__new__(sipm.Manager)
    m.production_root = production_root
    m.data_dir = data_dir
    m.config = {'extra_args': list(extra)}
    m.config_extra = list(extra)
    m.screener_name = m.screener_err = ''
    m.fast_gainers = None
    return m


def write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj))


class PrimaryScreenerTests(unittest.TestCase):
    """PROD sip_manager.cpp Manager::refresh_screener."""

    def setUp(self):
        logging.disable(logging.CRITICAL)

    def tearDown(self):
        logging.disable(logging.NOTSET)

    def test_no_primary_keeps_extra_args(self):
        with tempfile.TemporaryDirectory() as t:
            m = bare_manager(t, ['--no-tech-gate'])
            m.refresh_screener()
            self.assertEqual(m.config['extra_args'], ['--no-tech-gate'])
            self.assertEqual(m.screener_name, '')

    def test_primary_args_replace_extra_args_and_follow_changes(self):
        with tempfile.TemporaryDirectory() as t:
            etc = os.path.join(t, 'etc', 'osa_screeners')
            write(os.path.join(etc, 'liquid.json'), {'args': ['--gainers-min-price', '3']})
            write(os.path.join(etc, 'primary.json'), {'primary': 'liquid'})
            m = bare_manager(t, ['--no-tech-gate'])
            m.refresh_screener()
            self.assertEqual((m.screener_name, m.config['extra_args']), ('liquid', ['--gainers-min-price', '3']))
            write(os.path.join(etc, 'liquid.json'), {'args': ['--gainers-min-price', '5']})     # re-read each tick
            m.refresh_screener()
            self.assertEqual(m.config['extra_args'], ['--gainers-min-price', '5'])
            os.remove(os.path.join(etc, 'primary.json'))                                       # back to extra_args
            m.refresh_screener()
            self.assertEqual((m.screener_name, m.config['extra_args']), ('', ['--no-tech-gate']))

    def test_bad_primary_keeps_the_last_good_one(self):
        with tempfile.TemporaryDirectory() as t:
            etc = os.path.join(t, 'etc', 'osa_screeners')
            write(os.path.join(etc, 'good.json'), {'args': ['--include-etfs']})
            write(os.path.join(etc, 'primary.json'), {'primary': 'good'})
            m = bare_manager(t, ['--no-tech-gate'])
            m.refresh_screener()
            for bad in ({'primary': 'missing'}, {'primary': '../x'}, {'primary': 'primary'}, {'nothing': 1}, '{broken'):
                write(os.path.join(etc, 'primary.json'), bad)
                m.refresh_screener()
                self.assertEqual((m.screener_name, m.config['extra_args']), ('good', ['--include-etfs']), bad)
                self.assertTrue(m.screener_err)
            write(os.path.join(etc, 'nums.json'), {'args': ['--gainers-min-price', 3]})       # args must be strings
            write(os.path.join(etc, 'primary.json'), {'primary': 'nums'})
            m.refresh_screener()
            self.assertEqual(m.config['extra_args'], ['--include-etfs'])
            self.assertIn('every arg must be a string', m.screener_err)

    def test_dev_core_never_uses_the_primary(self):
        with tempfile.TemporaryDirectory() as t:
            etc = os.path.join(t, 'etc', 'osa_screeners')
            write(os.path.join(etc, 'liquid.json'), {'args': ['--gainers-min-price', '3']})
            write(os.path.join(etc, 'primary.json'), {'primary': 'liquid'})
            m = bare_manager(t, ['--no-tech-gate'], production_root='/main')
            m.refresh_screener()
            self.assertEqual(m.config['extra_args'], ['--no-tech-gate'])

    def test_default_config_has_the_screener_tick(self):
        jobs = {j['name']: j for j in sipm.DEFAULT_CONFIG['daily_jobs']}
        self.assertEqual(jobs['screener_ai']['every_min'], 5)
        self.assertIs(jobs['screener_ai']['all_days'], True)
        self.assertEqual(jobs['screener_ai']['args'], ['ai-tick'])


class EveryMinDailyJobTests(unittest.TestCase):
    """PROD sip_manager.cpp DailyJobs: every_min and all_days (the screener AI tick)."""

    def test_every_min_and_all_days(self):
        with tempfile.TemporaryDirectory() as t:
            started = []
            jobs = sipm.DailyJobs({'daily_jobs': [
                {'name': 'tick', 'every_min': 5, 'all_days': True, 'script': '{repo}/s.sh', 'args': ['ai-tick']},
                {'name': 'mkt', 'every_min': 5, 'script': '{repo}/m.sh'},
                {'name': 'zero', 'every_min': 0, 'script': 'z'},           # neither every_min > 0 nor "at"
            ]}, '/repo', t, os.path.join(t, 'state'),
                runner=lambda a, out: started.append(a) or types.SimpleNamespace(poll=lambda: 0, pid=1))
            self.assertEqual([j['name'] for j in jobs.jobs], ['tick', 'mkt'])
            sat = datetime.date(2026, 12, 5)
            closed = lambda d: False            # noqa: E731 - not a market day
            jobs.tick(at(sat, 3, 0), closed)
            self.assertEqual(started, [['/repo/s.sh', 'ai-tick']])          # all_days: on a Saturday too
            jobs.tick(at(sat, 3, 3), closed)                                # done, but not 5 minutes yet
            self.assertEqual(len(started), 1)
            jobs.tick(at(sat, 3, 5), closed)
            self.assertEqual(len(started), 2)
            jobs.tick(at(sat, 3, 10), lambda d: True)                       # a market day: both
            self.assertEqual(started[2:], [['/repo/s.sh', 'ai-tick'], ['/repo/m.sh']])


class ScreenerToolTests(unittest.TestCase):
    """python/osa_screener/osa_screener.py: the AI limits, the option merge, the schedule, the DEV roots."""

    @classmethod
    def setUpClass(cls):
        cls.opts = scr.Options()

    def test_ai_may_set_only_screen_filters(self):
        clean, bad = scr.check_ai_changes(self.opts, {'gainers_min_price': 3, 'candidates': 99, 'tech_gate': 'yes',
                                                      'gainers_avg_volume': 'Over 1M', 'min_price': -1})
        self.assertEqual(clean, {'gainers_min_price': 3.0, 'gainers_avg_volume': 'Over 1M'})
        self.assertEqual(len(bad), 3)
        self.assertTrue(any('the SIP manager owns it' in b for b in bad))

    def test_merge_drops_the_changed_options(self):
        base = ['--no-tech-gate', '--alpaca-gainers', '--gainers-min-price', '0.01']
        out = scr.merge_args(self.opts, base, {'gainers_min_price': 3.0, 'min_avg_volume': 500000.0})
        self.assertEqual(out, ['--no-tech-gate', '--alpaca-gainers', '--gainers-min-price', '3',
                               '--min-avg-volume', '500000'])
        with self.assertRaises(ValueError):
            self.opts.parse(['--no-such-option'])

    def test_schedule(self):
        tz = datetime.datetime.now().astimezone().tzinfo
        ai = {'times': ['08:00'], 'hold': [['09:30', '16:00']]}
        w = lambda h, m, st=None, a=ai, d=2: scr.due_slot(a, st or {}, datetime.datetime(2026, 12, d, h, m, tzinfo=tz))  # noqa: E731
        self.assertEqual(w(8, 5), 'time 08:00')
        self.assertEqual(w(8, 5, {'slots': {'time 08:00': '2026-12-02'}}), '')
        a2 = {'windows': [['00:00', '24:00', 60]], 'hold': [['09:30', '16:00']]}
        self.assertEqual(w(11, 0, a=a2, d=5), 'window 00:00-24:00')        # Saturday: no hold
        self.assertEqual(w(11, 0, a=a2, d=2), '')                           # a weekday session: hold

    def test_dev_roots(self):
        with tempfile.TemporaryDirectory() as t:
            env = {'OSA_DATA_UPDATER': 'osa_public', 'OSAdata': os.path.join(t, 'main'),
                   'OSA_DEV_DATA': os.path.join(t, 'dev'), 'OSA_FLAGS_DIR': os.path.join(t, 'main', 'flags')}
            old = {k: os.environ.get(k) for k in list(env) + ['OSA_CORE_MAIN_DATA']}
            os.environ.update(env)
            os.environ.pop('OSA_CORE_MAIN_DATA', None)
            try:
                main, dev = Path(env['OSAdata']), Path(env['OSA_DEV_DATA'])
                self.assertEqual(scr.default_roots(None, None), (dev, main))       # DEV writes its own root
                self.assertTrue(scr.write_refusal(main))
                self.assertEqual(scr.write_refusal(dev), '')
                write(os.path.join(env['OSA_FLAGS_DIR'], 'writers', 'osa_screeners'), '# owner\nosa_public\n')
                self.assertEqual(scr.default_roots(None, None), (main, main))
                self.assertEqual(scr.write_refusal(main), '')
                os.environ['OSA_DATA_UPDATER'] = 'osa_prod'                         # not held to the DEV rule
                os.remove(os.path.join(env['OSA_FLAGS_DIR'], 'writers', 'osa_screeners'))
                self.assertEqual(scr.default_roots(None, None), (main, main))
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


if __name__ == '__main__':
    unittest.main()

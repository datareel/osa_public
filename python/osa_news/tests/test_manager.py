# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news manager: watch list tiers, which symbols each API polls, fast / slow cadence, failures and
backoff, market-wide tickers joining the watch list, the node gate, commands and state.json."""

import concurrent.futures
import datetime
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import HERE, NOW, temp_data

sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_sip'))

from osa_news import items as I  # noqa: E402
from osa_news import manager as M  # noqa: E402
from osa_news import watch  # noqa: E402
from osa_news.apis.framework import ApiError, NewsApi, Result  # noqa: E402
from osa_sip import manager as sipm  # noqa: E402

# Friday 2026-10-30 10:00 ET (fast window) and Saturday 10:00 ET (slow)
FRI = datetime.datetime(2026, 10, 30, 14, 0, tzinfo=datetime.timezone.utc).timestamp()
SAT = FRI + 86400


class Sync:
    """An executor that runs a poll at once (the future is done when submit returns)."""

    def submit(self, fn, *args):
        f = concurrent.futures.Future()
        f.set_result(fn(*args))
        return f


class FakeApi(NewsApi):
    def __init__(self, name, kind, settings=None, fail=False, items=None):
        self.NAME, self.KIND, self.TITLE = name, kind, name
        super().__init__(settings={'enabled': True, 'poll_sec': 60, 'slow_poll_sec': 600, 'max_symbols': 3,
                                   'lookback_hours': 72, **(settings or {})}, secrets=None, http=object())
        self.fail, self.items, self.calls = fail, items or {}, []

    def fetch(self, symbols=(), since=None):
        self.calls.append(list(symbols))
        if self.fail:
            raise ApiError(f"{self.NAME} down")
        res = Result()
        res.symbols = list(symbols)
        for s in symbols or ['_market']:
            for it in self.items.get(s, []):
                res.add(it)
        res.requests = max(1, len(symbols))
        return res


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as handle:
        handle.write(text)


def make_data():
    d = temp_data()
    sip = os.path.join(d, 'screeners', 'sip', 'reports')
    write(os.path.join(sip, 'sip_daytrade_top10_pre.csv'), 'Rank,Ticker\n1,LIST1\n2,LIST2\n')
    write(os.path.join(sip, 'sip_movers_regular.csv'), 'Rank,Ticker\n1,MOVE1\n')
    write(os.path.join(sip, 'sip_candidates.csv'), 'Ticker,SIP_Score\nCAND1,50\nCAND2,40\nLIST1,90\n')
    write(os.path.join(d, 'screeners', 'tam', 'reports', 'tam_summary.json'), json.dumps({'top10': ['TAM1']}))
    write(os.path.join(d, 'screeners', 'fam', 'reports', 'fam_plans.json'), json.dumps({'active': {'FAM1': {}}}))
    write(os.path.join(d, 'profiles', 'u', 'watchlists', 'a.txt'), '# NAME:x\nWL1  # mine\nwl2\n')
    write(os.path.join(d, 'trading', 'webull', 'paper', '2026-10-30.jsonl'),
          '{"event": "order", "ticker": "HELD1"}\n{"event": "cash"}\n')
    return d


class WatchTest(unittest.TestCase):
    def test_tiers(self):
        d = make_data()
        w = watch.build(d, datetime.datetime(2026, 10, 30, 10, 0), named={'NAMED1': FRI})
        tiers = {s: r['tier'] for s, r in w.items()}
        self.assertEqual(tiers, {'HELD1': 0, 'LIST1': 1, 'LIST2': 1, 'MOVE1': 2, 'TAM1': 3, 'FAM1': 3, 'WL1': 3,
                                 'WL2': 3, 'CAND1': 4, 'CAND2': 4, 'NAMED1': 5})
        self.assertEqual(w['LIST1']['sources'], ['SIP lists', 'SIP candidates'])


class ManagerTest(unittest.TestCase):
    def make(self, apis, gate_rc=0, now=FRI):
        self.data = make_data()
        files = sipm.Files(os.path.join(self.data, 'var', 'osa_news_manager'))
        files.create()
        self.clock = [now]
        self.gate_calls = []

        def gate(argv):
            self.gate_calls.append(argv)
            return gate_rc
        by = {a.NAME: a for a in apis}
        cfg = os.path.join(self.data, 'cfg.json')
        write(cfg, json.dumps({'apis': list(by), 'gate': '/bin/gate', 'runner_detector': False, 'ingest': False, 'news_db_enabled': False,
                               'check_quote': False}))          # no quote requests from a test
        m = M.NewsManager(files, cfg, data=self.data, clock=lambda: self.clock[0], gate_runner=gate,
                          api_factory=lambda n: by[n], executor=Sync())
        return m

    def test_fast_and_slow_windows(self):
        cfg = M.load_config()
        self.assertTrue(M.in_fast_window(cfg, FRI))
        self.assertFalse(M.in_fast_window(cfg, SAT))
        self.assertFalse(M.in_fast_window(cfg, FRI - 7 * 3600))     # 3:00 ET

    def test_fast_window_ends_early_on_an_early_close_day(self):
        """PROD Calendar::in_fast_window: fast_to moves back with an early close (20:00 -> 17:00 on a 13:00 close),
        from the built-in NYSE half days or the SIP config's early_closes."""
        def et(day, hh, mm):
            return datetime.datetime(*day, hh, mm, tzinfo=datetime.timezone(datetime.timedelta(hours=-5))).timestamp()
        cfg = M.load_config()
        cfg['_early_closes'] = {'2026-11-27': 13 * 60}           # the built-in day after Thanksgiving
        self.assertEqual(M.fast_to(cfg, et((2026, 11, 27), 12, 0)), '17:00')
        self.assertTrue(M.in_fast_window(cfg, et((2026, 11, 27), 16, 59)))
        self.assertFalse(M.in_fast_window(cfg, et((2026, 11, 27), 17, 0)))
        self.assertFalse(M.in_fast_window(cfg, et((2026, 11, 27), 19, 59)))
        self.assertTrue(M.in_fast_window(cfg, et((2026, 11, 27), 4, 0)))         # fast_from stays
        self.assertEqual(M.fast_to(cfg, et((2026, 11, 30), 12, 0)), '20:00')    # a regular day
        self.assertTrue(M.in_fast_window(cfg, et((2026, 11, 30), 19, 59)))
        cfg = M.load_config()
        cfg['fast_to'] = '18:00'
        cfg['_early_closes'] = {'2026-11-30': 14 * 60}           # a config's own early close (14:00): 18:00 -> 16:00
        self.assertEqual(M.fast_to(cfg, et((2026, 11, 30), 12, 0)), '16:00')

    def test_early_closes_come_from_the_sip_config(self):
        data = make_data()
        sip = os.path.join(data, 'etc', 'osa_sip_manager')
        os.makedirs(sip, exist_ok=True)
        write(os.path.join(sip, 'config.json'), json.dumps({'early_closes': {'2026-11-30': '13:00'}}))
        old = {k: os.environ.get(k) for k in ('OSAvar', 'OSAetc', 'OSAdata', 'OSA_DATA')}
        os.environ.update(OSAvar=os.path.join(data, 'var'), OSAetc=os.path.join(data, 'etc'), OSAdata=data,
                          OSA_DATA=data)
        try:
            cfg = M.load_config()
            closes = M.early_closes(cfg)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(closes.get('2026-11-30'), 13 * 60)
        self.assertEqual(closes.get('2026-12-24'), 13 * 60)     # the built-in list stays under it

    def test_symbols_by_tier_and_rotation(self):
        a = FakeApi('a', 'per_symbol')
        m = self.make([a])
        m.tick(FRI)
        self.assertEqual(a.calls[0], ['HELD1', 'LIST1', 'LIST2'])     # max_symbols 3, most urgent first
        m.tick(FRI + 61)
        self.assertEqual(a.calls[1], ['MOVE1', 'FAM1', 'TAM1'])        # never polled first: no tier starves
        m.tick(FRI + 122)
        self.assertEqual(a.calls[2], ['WL1', 'WL2', 'CAND1'])
        m.polled['a'] = {s: FRI + 150 for s in m.watch}
        m.polled['a']['HELD1'] = FRI + 60
        m.polled['a']['CAND2'] = FRI + 10
        m.tick(FRI + 183)
        self.assertEqual(a.calls[3], ['HELD1'])                       # due: 123 s for 60 s; CAND2 needs 180 s

    def test_slow_window_cadence(self):
        a = FakeApi('a', 'market_wide')
        m = self.make([a], now=SAT)
        m.tick(SAT)
        m.tick(SAT + 120)
        self.assertEqual(len(a.calls), 1)                  # slow_poll_sec 600
        m.tick(SAT + 601)
        self.assertEqual(len(a.calls), 2)

    def test_store_written_and_named_tickers_watched(self):
        it = I.make_item('m', '8-K Newco: results', datetime.datetime.fromtimestamp(FRI, datetime.timezone.utc),
                         ['NEWCO'], kind='filing')
        a = FakeApi('m', 'market_wide', items={'_market': [it]})
        m = self.make([a])
        m.tick(FRI)
        self.assertIn('NEWCO', m.named)
        self.assertEqual(m.st['m']['last_new'], 1)
        m.next_watch = 0
        m.tick(FRI + 1)
        self.assertEqual(m.watch['NEWCO']['tier'], 5)
        from osa_news.reader import news_for
        self.assertEqual(news_for('NEWCO', data=self.data)[0]['kind'], 'filing')
        hist = sipm.read_history(m.files.history)
        self.assertEqual(hist[0]['api'], 'm')
        self.assertEqual(hist[0]['new'], 1)

    def test_hot_item_goes_on_the_hot_list_at_tier_0(self):
        when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=3)
        it = I.make_item('m', 'Hotco (HOTCO) to be acquired by Bigco for $30 per share in cash', when, ['HOTCO'])
        a = FakeApi('m', 'market_wide', items={'_market': [it]})
        m = self.make([a])
        m.tick(FRI)
        self.assertEqual(m.watch['HOTCO']['tier'], 0)
        self.assertIn('news hot list', m.watch['HOTCO']['sources'])
        self.assertEqual(m.hot_today['count'], 1)
        self.assertEqual(sipm.read_json(m.files.state)['hot']['last']['symbol'], 'HOTCO')
        from osa_news.hot import read_hot
        self.assertEqual(read_hot(self.data)[0]['rating'], 'explode')
        m.next_watch = 0
        m.tick(FRI + 1)
        self.assertEqual(m.watch['HOTCO']['tier'], 0)          # still, after the watch list is rebuilt

    def test_failure_backoff(self):
        a = FakeApi('a', 'market_wide', fail=True)
        m = self.make([a])
        m.tick(FRI)
        self.assertEqual(m.st['a']['failures'], 1)
        self.assertEqual(m.st['a']['next_due'], FRI + 120)    # 60 x 2
        m.tick(FRI + 119)
        self.assertEqual(len(a.calls), 1)
        m.tick(FRI + 120)
        self.assertEqual(m.st['a']['next_due'], FRI + 120 + 240)
        a.fail = False
        m.tick(FRI + 360)
        self.assertEqual(m.st['a']['failures'], 0)
        self.assertEqual(m.st['a']['next_due'], FRI + 420)

    def test_unavailable_api_waits(self):
        a = FakeApi('a', 'market_wide', settings={'enabled': False})
        m = self.make([a])
        m.tick(FRI)
        self.assertEqual(a.calls, [])
        self.assertIn('disabled', m.st['a']['available'])

    def test_gate_refusal_polls_nothing(self):
        a = FakeApi('a', 'market_wide')
        m = self.make([a], gate_rc=1)
        m.tick(FRI)
        self.assertEqual(a.calls, [])
        self.assertFalse(m.active)
        self.assertIn('node gate', m.reason)
        self.assertEqual(self.gate_calls[0], ['/bin/gate', 'osa_news_manager.sh'])
        m.tick(FRI + 30)
        self.assertEqual(len(self.gate_calls), 1)         # asked again only after gate_check_sec

    def test_commands_and_state(self):
        a = FakeApi('a', 'market_wide')
        m = self.make([a])
        m.tick(FRI)
        sipm.send(m.files, 'pause')
        m.tick(FRI + 61)
        self.assertEqual(len(a.calls), 1)
        sipm.send(m.files, 'resume')
        sipm.send(m.files, 'run', api='a')
        m.tick(FRI + 62)
        self.assertEqual(len(a.calls), 2)
        state = sipm.read_json(m.files.state)
        self.assertTrue(state['fast_window'])
        self.assertEqual(state['apis']['a']['polls_today'], 2)
        self.assertIn('LIST1', sipm.read_json(os.path.join(self.data, 'news', 'watch.json'))['symbols'])
        text = M.describe_status(state, 123, 124, now=FRI + 62)
        self.assertIn('News manager on', text)
        self.assertIn('a ', text)

    def test_google_only_uncovered(self):
        from osa_news.store import Store
        Store(os.path.join(self.data if hasattr(self, 'data') else temp_data(), 'news'))
        g = FakeApi('google', 'per_symbol', settings={'only_uncovered_hours': 72, 'max_symbols': 50})
        m = self.make([g])
        now_dt = datetime.datetime.now(datetime.timezone.utc)
        Store(os.path.join(self.data, 'news')).add([I.make_item('x', 'Held news', now_dt, ['HELD1'])])
        m.tick(FRI)
        self.assertNotIn('HELD1', g.calls[0])
        self.assertIn('LIST1', g.calls[0])

    def test_stuck_poll_reported(self):
        a = FakeApi('a', 'market_wide')
        m = self.make([a])

        class Never:
            def submit(self, fn, *args):
                return concurrent.futures.Future()
        m.executor = Never()
        m.tick(FRI)
        m.tick(FRI + 901)
        self.assertIn('stuck', m.st['a']['last_error'])
        self.assertTrue(sipm.read_json(m.files.state)['apis']['a']['running'])

    def test_stop_does_not_wait_for_a_long_poll(self):
        a = FakeApi('a', 'market_wide')
        m = self.make([a])
        m.config['stop_grace_sec'] = 0

        class Never:
            def submit(self, fn, *args):
                return concurrent.futures.Future()
        m.executor = Never()
        m.tick(FRI)
        self.assertIn('a', m.running)
        m.stop_requested = True
        import time
        t0 = time.time()
        m.serve()
        self.assertLess(time.time() - t0, 5)
        self.assertTrue(a.cancel)
        self.assertTrue(sipm.read_json(m.files.state)['stopped'])



class EnsureHungTest(unittest.TestCase):
    """PROD mgr_core ensure_or_start: cron `ensure` restarting a hung news manager stops its children, records
    'hung (ensure)' and sends one alert once the new manager is up; `stop` stops the children it left running."""

    def test_ensure_restart_records_and_alerts(self):
        import contextlib
        import io
        from unittest import mock
        data = make_data()
        root = os.path.join(data, 'var', 'osa_news_manager')
        files = sipm.Files(root)
        files.create()
        sent = []
        pids = {'sup': 4242, 'mgr': 4343}
        calls = []

        def kill(pid, sig):
            calls.append((pid, sig))

        def kill_hung(pid, f):
            pids['mgr'] = None
            return True

        def daemonize():
            pids['mgr'] = 5151                 # the new manager (the parent's wait loop sees it)
            pids['sup'] = 5050
            return False
        old = sipm.ALERT_SENDER
        sipm.ALERT_SENDER = lambda subject, body, short: sent.append(short)
        out = io.StringIO()
        try:
            with mock.patch.object(sipm, 'supervisor_pid', lambda f: pids['sup']), \
                    mock.patch.object(sipm, 'manager_pid', lambda f: pids['mgr']), \
                    mock.patch.object(sipm, 'heartbeat_age', lambda f: 5000.0), \
                    mock.patch.object(sipm, 'kill_hung', kill_hung), \
                    mock.patch.object(sipm, 'daemonize', daemonize), \
                    mock.patch.object(sipm, 'log_dir_from_env', lambda: os.path.join(data, 'logs')), \
                    mock.patch.object(M.os, 'kill', kill), \
                    mock.patch.object(M.time, 'sleep', lambda s: None), \
                    contextlib.redirect_stdout(out):
                rc = M.main(['--dir', root, 'ensure'])
        finally:
            sipm.ALERT_SENDER = old
            import logging
            logging.getLogger().handlers.clear()
        self.assertEqual(rc, 0)
        self.assertIn('The news manager is hung (no heartbeat for 5000s) - restarting it', out.getvalue())
        self.assertEqual(calls[0][0], 4242)                    # the stuck supervisor
        self.assertEqual([h['how'] for h in sipm.read_history(os.path.join(root, 'exits.jsonl'))], ['hung (ensure)'])
        self.assertEqual(len(sent), 1)
        self.assertIn('process check: the news manager had no heartbeat for 5000s: restarted', sent[0])


if __name__ == '__main__':
    unittest.main()

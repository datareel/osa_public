# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The weekend / holiday / overnight queue (hot.requeue, manager.open_queue): hot items read while the market was
closed count as fresh from the next 4:00 open, after a fresh instant check."""

import datetime
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import HERE, temp_data

sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_sip'))

from osa_news import hot as H  # noqa: E402
from osa_news import items as I  # noqa: E402
from osa_news import manager as M  # noqa: E402

UTC = datetime.timezone.utc
SAT = datetime.datetime(2026, 10, 31, 14, 0, tzinfo=UTC)            # Saturday 10:00 ET
MON_OPEN = datetime.datetime(2026, 11, 2, 9, 0, 30, tzinfo=UTC)      # Monday 4:00:30 ET (EST from 11/1)
FRI_DAY = datetime.datetime(2026, 10, 30, 15, 0, tzinfo=UTC)          # Friday 11:00 ET


class FakeFacts:
    def get(self, s):
        return {}

    def company(self, s):
        return ''


def hot_item(title, sym, when):
    it = I.make_item('finviz', title, when - datetime.timedelta(minutes=5), [sym], fetched=when)
    return it


def open_now(ts):
    return M.in_fast_window(M.load_config(), ts)


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.d = temp_data()
        H.HotList(self.d, facts=FakeFacts(), clock=lambda: SAT).add(
            [hot_item('Acme (ACME) to be acquired for $9 per share in cash', 'ACME', SAT)])
        H.HotList(self.d, facts=FakeFacts(), clock=lambda: FRI_DAY).add(
            [hot_item('Bigco (BIG) to be acquired for $9 per share in cash', 'BIG', FRI_DAY)])

    def test_weekend_items_fresh_at_the_open(self):
        self.assertEqual(H.read_hot(self.d, max_age_min=240, now=MON_OPEN), [])        # stale by Monday
        done = H.requeue(self.d, MON_OPEN.timestamp(), open_now)
        self.assertEqual([e['symbol'] for e in done], ['ACME'])                         # BIG was read Friday, open
        fresh = H.read_hot(self.d, max_age_min=240, now=MON_OPEN)
        self.assertEqual([e['symbol'] for e in fresh], ['ACME'])
        self.assertEqual(fresh[0]['fresh_at'], '2026-11-02T09:00:30Z')
        self.assertEqual(H.requeue(self.d, MON_OPEN.timestamp() + 60, open_now), [])  # once
        with open(os.path.join(H.hot_dir(self.d), 'events.jsonl')) as h:
            self.assertEqual(json.loads(h.readlines()[-1])['event'], 'requeued')

    def test_fresh_check_can_drop_it(self):
        class Down:
            def check(self, e):
                return {'verdict': 'downgrade', 'rating_after': 'up_little', 'reasons': ['already run']}
        self.assertEqual(H.requeue(self.d, MON_OPEN.timestamp(), open_now, checker=Down()), [])
        self.assertEqual(H.read_hot(self.d, max_age_min=240, now=MON_OPEN), [])

    def test_queued_items_outlive_keep_hours(self):
        later = SAT + datetime.timedelta(hours=40)                                     # Monday 02:00 ET
        H.HotList(self.d, facts=FakeFacts(), clock=lambda: later).add(
            [hot_item('Zed (ZED) to be acquired for $1 per share in cash', 'ZED', later)])
        syms = {e['symbol'] for e in H.read_hot(self.d, now=later)}
        self.assertIn('ACME', syms)                                                     # kept: still queued

    def test_holiday_is_not_open(self):
        cfg = M.load_config()
        cfg['holidays'] = ['2026-11-02']
        self.assertFalse(M.in_fast_window(cfg, MON_OPEN.timestamp() + 3600))
        self.assertTrue(M.in_fast_window(M.load_config(), MON_OPEN.timestamp() + 3600))


class ManagerOpenTest(unittest.TestCase):
    def test_open_queue_once_a_day(self):
        import test_manager as T
        case = T.ManagerTest('test_fast_and_slow_windows')
        m = case.make([T.FakeApi('a', 'market_wide')], now=MON_OPEN.timestamp())
        m.config['check'] = False
        H.HotList(case.data, facts=FakeFacts(), clock=lambda: SAT).add(
            [hot_item('Acme (ACME) to be acquired for $9 per share in cash', 'ACME', SAT)])
        m.tick(MON_OPEN.timestamp())
        self.assertEqual(m.opened_day, '2026-11-02')
        self.assertTrue(H.read_hot(case.data, max_age_min=60, now=MON_OPEN))
        m.open_queue(MON_OPEN.timestamp() + 30)                                       # nothing again today
        sat = M.NewsManager.__new__(M.NewsManager)
        self.assertFalse(M.in_fast_window(m.config, SAT.timestamp()))


class EarlyQueueTest(unittest.TestCase):
    """The queue opens at 03:58 with fresh_at 4:00:00, so SIP's 4:00:00 run finds the list written; a second pass
    at 4:00 takes what came in between and asks SIP for a run."""
    EARLY = datetime.datetime(2026, 11, 2, 8, 58, 0, tzinfo=UTC)       # Monday 03:58:00 ET
    OPEN = datetime.datetime(2026, 11, 2, 9, 0, 0, tzinfo=UTC)         # Monday 04:00:00 ET

    def manager(self):
        import test_manager as T
        case = T.ManagerTest('test_fast_and_slow_windows')
        m = case.make([T.FakeApi('a', 'market_wide')], now=self.EARLY.timestamp())
        m.config['check'] = False
        self.data = case.data
        H.HotList(case.data, facts=FakeFacts(), clock=lambda: SAT).add(
            [hot_item('Acme (ACME) to be acquired for $9 per share in cash', 'ACME', SAT)])
        return m

    def test_written_at_0358_fresh_from_0400(self):
        from unittest import mock
        m = self.manager()
        with mock.patch.object(M.sipm, 'manager_pid', return_value=123), mock.patch.object(M.sipm, 'send') as send:
            m.open_queue(self.EARLY.timestamp() - 60)                   # 03:57: not yet
            self.assertEqual(H.read_hot(self.data, now=self.EARLY)[0].get('fresh_at'), None)
            m.open_queue(self.EARLY.timestamp())
            send.assert_not_called()                                    # written before 4:00: SIP's run reads it
        e = H.read_hot(self.data, now=self.EARLY)[0]
        self.assertEqual(e['fresh_at'], '2026-11-02T09:00:00Z')
        self.assertEqual(e['requeued_at'], '2026-11-02T08:58:00Z')
        for sec in (1, 90, 119):                                        # not fresh before the open
            self.assertEqual(H.read_hot(self.data, max_age_min=240, now=self.EARLY + datetime.timedelta(seconds=sec)), [])
        # SIP's 4:00:00 run: the pipeline reads the hot list (news_hot_max_age_min 240) and adds the up picks
        from osa_sip.pipeline import add_news_hot
        entries = H.read_hot(self.data, max_age_min=240, now=self.OPEN)
        self.assertEqual([x['symbol'] for x in entries], ['ACME'])
        screened, symbols = {}, []
        H.HotList(self.data, facts=FakeFacts(), clock=lambda: SAT)       # (the same file)
        entries[0]['rating'] = entries[0]['rating_after'] = 'up_lot'
        self.assertEqual(add_news_hot(entries, screened, symbols, None), ['ACME'])
        self.assertTrue(H.read_hot(self.data, max_age_min=240, now=self.OPEN + datetime.timedelta(hours=3, minutes=59)))
        self.assertFalse(H.read_hot(self.data, max_age_min=240, now=self.OPEN + datetime.timedelta(hours=4, minutes=1)))

    def test_open_pass_takes_the_rest_and_asks_sip(self):
        from unittest import mock
        m = self.manager()
        m.open_queue(self.EARLY.timestamp())
        late = self.EARLY + datetime.timedelta(minutes=1)              # 03:59: read after the early pass
        H.HotList(self.data, facts=FakeFacts(), clock=lambda: late).add(
            [hot_item('Late (LATE) to be acquired for $5 per share in cash', 'LATE', late)])
        with mock.patch.object(M.sipm, 'manager_pid', return_value=123), mock.patch.object(M.sipm, 'send') as send:
            m.open_queue(self.OPEN.timestamp() + 2)
            send.assert_called_once()
            self.assertEqual(send.call_args[0][1], 'run')
            m.open_queue(self.OPEN.timestamp() + 60)                   # once a day
            send.assert_called_once()
        self.assertEqual(m.opened_day, '2026-11-02')
        late_e = [e for e in H.read_hot(self.data, now=self.OPEN) if e['symbol'] == 'LATE'][0]
        self.assertEqual(late_e['fresh_at'], '2026-11-02T09:00:02Z')
        acme = [e for e in H.read_hot(self.data, now=self.OPEN) if e['symbol'] == 'ACME'][0]
        self.assertEqual(acme['fresh_at'], '2026-11-02T09:00:00Z')      # not requeued twice

    def test_queue_off_and_queue_ratings(self):
        m = self.manager()
        m.config['queue_enabled'] = False
        m.open_queue(self.EARLY.timestamp())
        self.assertEqual(m.queue_passes, set())
        self.assertIsNone(H.read_hot(self.data, now=self.EARLY)[0].get('requeued_at'))
        m.config.update(queue_enabled=True, queue_ratings=['dumped'])          # ACME is not dumped: dropped
        m.open_queue(self.EARLY.timestamp())
        e = H.read_hot(self.data, now=self.EARLY)[0]
        self.assertTrue(e.get('requeued_at'))
        self.assertIsNone(e.get('fresh_at'))

    def test_reload_reads_the_hot_settings_again(self):
        m = self.manager()
        m.hot = H.HotList(self.data, facts=FakeFacts())
        with open(os.path.join(H.hot_dir(self.data), 'settings.json'), 'w') as h:
            json.dump({'min_conf': 0.7}, h)
        m.files and M.sipm.send(m.files, 'reload')
        m._open_checker = lambda: None              # the reloaded config checks again: no network in a test
        m.tick(self.EARLY.timestamp())
        self.assertEqual(m.hot.settings['min_conf'], 0.7)

    def test_no_pass_on_a_weekend_or_after_hours(self):
        m = self.manager()
        m.open_queue((SAT + datetime.timedelta(hours=-5)).timestamp())  # Saturday 05:00 ET
        m.open_queue(datetime.datetime(2026, 11, 3, 1, 30, tzinfo=UTC).timestamp())   # Monday 20:30 ET
        self.assertEqual(m.queue_passes, set())


class ReadHotRatingTest(unittest.TestCase):
    def test_filters_use_the_rating_after_the_check(self):
        d = temp_data()
        H.HotList(d, facts=FakeFacts(), clock=lambda: SAT).add(
            [hot_item('Acme (ACME) to be acquired for $9 per share in cash', 'ACME', SAT)])
        path = os.path.join(H.hot_dir(d), 'hot_list.json')
        doc = json.load(open(path))
        doc['items'][0]['rating'], doc['items'][0]['rating_after'] = 'explode', 'down_lot'
        json.dump(doc, open(path, 'w'))
        self.assertEqual(H.read_hot(d, now=SAT, up_only=True), [])
        self.assertEqual(len(H.read_hot(d, now=SAT, ratings=['down_lot'])), 1)
        self.assertEqual(H.read_hot(d, now=SAT, ratings=['explode']), [])


class GateQueueTest(unittest.TestCase):
    def test_gate_sees_requeued_items_from_the_open(self):
        from osa_sip.broker.news_gate import NewsGate
        from osa_sip.broker.settings import TradeSettings
        d = temp_data()
        H.HotList(d, facts=FakeFacts(), clock=lambda: SAT).add(
            [hot_item('Dud (DUD) files for Chapter 11 bankruptcy', 'DUD', SAT)])
        gate = NewsGate(d, TradeSettings(), MON_OPEN)
        self.assertEqual(gate.reason('DUD', 'long', 'pre'), '')                        # Saturday's: stale
        H.requeue(d, MON_OPEN.timestamp(), open_now)
        gate = NewsGate(d, TradeSettings(), MON_OPEN + datetime.timedelta(minutes=10))
        self.assertIn('dumped news', gate.reason('DUD', 'long', 'pre'))               # fresh from the open


if __name__ == '__main__':
    unittest.main()


class NightPollTest(unittest.TestCase):
    """Overnight polls at poll_sec while the SIP trader trades overnight (night_poll; Webull's NIGHT session)."""

    def test_night_poll(self):
        d = temp_data()
        cfg = M.load_config()
        sun_night = datetime.datetime(2026, 11, 2, 3, 0, tzinfo=UTC).timestamp()     # Sunday 22:00 ET
        fri_night = datetime.datetime(2026, 11, 7, 3, 0, tzinfo=UTC).timestamp()     # Friday 22:00 ET
        self.assertTrue(M.in_night(cfg, sun_night))
        self.assertFalse(M.in_night(cfg, fri_night))
        self.assertFalse(M.in_night(cfg, SAT.timestamp()))
        self.assertFalse(M.poll_fast(cfg, sun_night, d))                    # no trade settings: off
        os.makedirs(os.path.join(d, 'trading'))
        with open(os.path.join(d, 'trading', 'trade_settings_paper.json'), 'w') as h:
            json.dump({'news_overnight': True}, h)
        cfg = M.load_config()
        self.assertTrue(M.poll_fast(cfg, sun_night, d))
        self.assertFalse(M.poll_fast(cfg, fri_night, d))
        self.assertFalse(M.poll_fast(dict(cfg, night_poll=False), sun_night, d))

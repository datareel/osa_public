# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""News 24x7: the bars source (Alpaca SIP first, Yahoo when Alpaca fails), the volume after the news, provisional
checks without the session's bars and their recheck, the queue's 20:00 refresh for the night session (then the
open's), the wake after a refresh, and the closed-market polling pace."""

import datetime
import json
import os
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import HERE, temp_data

sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_sip'))

from osa_news import bars as B  # noqa: E402
from osa_news import check as C  # noqa: E402
from osa_news import hot as H  # noqa: E402
from osa_news import items as I  # noqa: E402
from osa_news import manager as M  # noqa: E402

UTC = datetime.timezone.utc
SAT = datetime.datetime(2026, 10, 31, 14, 0, tzinfo=UTC)            # Saturday 10:00 ET
SUN_2000 = datetime.datetime(2026, 11, 2, 1, 0, 5, tzinfo=UTC)       # Sunday 20:00:05 ET (EST)
MON_0358 = datetime.datetime(2026, 11, 2, 8, 58, 0, tzinfo=UTC)      # Monday 03:58 ET
MON_0400 = datetime.datetime(2026, 11, 2, 9, 0, 0, tzinfo=UTC)


def bar(t, c, v, n=10):
    return {'t': I.iso(t), 'o': c, 'h': c, 'l': c, 'c': c, 'v': v, 'n': n}


class Secrets:
    def __init__(self, keys=True):
        self.keys = keys

    def get(self, name):
        return 'k' if self.keys else ''


class BarsTest(unittest.TestCase):
    def setUp(self):
        B._alpaca_paused.update(until=0.0, why='')
        self.addCleanup(B._alpaca_paused.update, until=0.0, why='')

    def test_alpaca_first(self):
        res = B.minute_bars('X', now=MON_0400, alpaca=lambda *a, **k: [bar(MON_0400, 5, 100)],
                            yahoo=lambda s, t: self.fail('no fallback when Alpaca answers'))
        self.assertEqual((res['source'], res['fallback']), ('alpaca_sip', ''))

    def test_falls_back_to_yahoo(self):
        y = [bar(MON_0400, 5, 100)]
        for why, alpaca in (('HTTP 403', mock.Mock(side_effect=B.BarsError('HTTP 403: subscription does not permit'))),
                            ('no bars', lambda *a, **k: []),
                            ('RuntimeError', mock.Mock(side_effect=RuntimeError('boom')))):
            B._alpaca_paused.update(until=0.0, why='')
            res = B.minute_bars('X', now=MON_0400, alpaca=alpaca, yahoo=lambda s, t: y)
            self.assertEqual(res['source'], 'yahoo', why)
            self.assertIn(why, res['fallback'])
            self.assertEqual(res['bars'], y)
        res = B.minute_bars('X', now=MON_0400, alpaca=lambda *a, **k: [],
                            yahoo=mock.Mock(side_effect=OSError('down')))
        self.assertEqual((res['source'], res['bars']), ('none', []))

    def test_a_refusal_pauses_alpaca(self):
        """A refusal or a timeout: Alpaca is skipped for ALPACA_PAUSE_SEC (a slow pass doesn't wait twice)."""
        t = [100.0]
        calls = []

        def refuse(*a, **k):
            calls.append(1)
            raise B.BarsError('timeout')
        y = lambda s, tm: [bar(MON_0400, 5, 100)]
        for _ in range(3):
            res = B.minute_bars('X', now=MON_0400, alpaca=refuse, yahoo=y, clock=lambda: t[0])
        self.assertEqual(len(calls), 1)
        self.assertIn('alpaca paused: timeout', res['fallback'])
        t[0] += B.ALPACA_PAUSE_SEC + 1
        B.minute_bars('X', now=MON_0400, alpaca=refuse, yahoo=y, clock=lambda: t[0])
        self.assertEqual(len(calls), 2)                                  # tried again after the pause

    def test_alpaca_without_keys_or_with_a_refusal(self):
        with self.assertRaisesRegex(B.BarsError, 'no Alpaca keys'):
            B.alpaca_bars('X', MON_0400, secrets=Secrets(False))

        def refuse(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 403, 'Forbidden', {}, None)
        with self.assertRaisesRegex(B.BarsError, 'HTTP 403'):
            B.alpaca_bars('X', MON_0400, secrets=Secrets(), opener=refuse)

    def test_quote_records_the_source(self):
        q = B.quote_from_bars({'bars': [bar(MON_0400, 5, 100), bar(MON_0400, 6, 300)], 'source': 'yahoo',
                               'fallback': 'alpaca: HTTP 403'})
        self.assertEqual((q['source'], q['last'], q['volume'], q['trades']), ('yahoo', 6.0, 400.0, 20))
        self.assertAlmostEqual(q['vwap'], (5 * 100 + 6 * 300) / 400)

    def test_volume_after_the_news(self):
        at = MON_0400 + datetime.timedelta(minutes=30)
        rows = [bar(MON_0400 + datetime.timedelta(minutes=i), 5.0, 1000) for i in range(30)]          # 1k a minute
        rows += [bar(at + datetime.timedelta(minutes=i), 5.5, 10000) for i in range(6)]                 # 10k a minute
        v = B.volume_after(rows, at)
        self.assertEqual(sorted(v), ['1', '5'])                            # 15 / 30 not covered yet
        self.assertEqual(v['5']['volume'], 50000)
        self.assertEqual(v['5']['ratio'], 10.0)
        self.assertAlmostEqual(v['5']['move'], 0.1)
        thin = [bar(at + datetime.timedelta(minutes=i), 5.5, 300) for i in range(5)]                    # no baseline
        self.assertEqual(B.volume_after(thin, at)['5']['ratio'], 0.75)    # 1,500 / the 2,000 share floor


class ProvisionalTest(unittest.TestCase):
    def checker(self, quote, now):
        return C.Checker(temp_data(), {}, facts=type('F', (), {'get': lambda self, s: {'avg_volume': 1e5}})(),
                         quote=lambda s, t: quote, clock=lambda: now)

    def entry(self, published):
        return {'key': 'x:SYM', 'id': 'x', 'symbol': 'SYM', 'rating': 'up_lot', 'published': I.iso(published)}

    def test_no_session_bars_is_provisional(self):
        friday = SAT - datetime.timedelta(hours=22)                       # Friday's last bar, read on Saturday
        q = {'last': 5.0, 'vwap': 4.0, 'volume': 1e6, 'time': I.iso(friday)}
        r = self.checker(q, SAT).check(self.entry(SAT))
        self.assertTrue(r['provisional'])
        self.assertIn('no bars of this session', r['provisional_why'])
        self.assertNotIn('VWAP', ' '.join(r['reasons']))                  # stale VWAP / volume score nothing
        r = self.checker({}, SAT).check(self.entry(SAT))
        self.assertEqual((r['provisional'], r['provisional_why']), (True, 'no quote'))

    def test_session_bars_are_not(self):
        now = MON_0400 + datetime.timedelta(minutes=40)
        rows = [bar(MON_0400 + datetime.timedelta(minutes=i), 5.0, 1000) for i in range(40)]
        q = B.quote_from_bars({'bars': rows, 'source': 'alpaca_sip'})
        q['_bars'] = rows
        r = self.checker(q, now).check(self.entry(MON_0400 + datetime.timedelta(minutes=30)))
        self.assertFalse(r['provisional'])
        self.assertEqual(r['quote']['source'], 'alpaca_sip')
        self.assertIn('5', r['volume_after'])
        self.assertIn('volume after the news', ' '.join(r['reasons']))


class KeptRatingTest(unittest.TestCase):
    def test_provisional_never_strengthens_a_real_check(self):
        real = {'check': {'provisional': False, 'rating_after': 'up_little'}}
        self.assertEqual(C.kept_rating(real, {'provisional': True, 'rating_after': 'up_lot'}), 'up_little')
        self.assertEqual(C.kept_rating(real, {'provisional': False, 'rating_after': 'up_lot'}), 'up_lot')
        down = {'check': {'provisional': False, 'rating_after': 'down_little'}}
        self.assertEqual(C.kept_rating(down, {'provisional': True, 'rating_after': 'dumped'}), 'down_little')
        self.assertEqual(C.kept_rating({}, {'provisional': True, 'rating_after': 'explode'}), 'explode')

    def test_two_provisional_checks_after_a_real_downgrade(self):
        """The 20:00 refresh and then the 03:58 pass, both provisional, after a real downgrade: still downgraded;
        the next real check (the session's bars) decides again."""
        e = {'rating': 'up_lot'}
        C.store(e, {'provisional': False, 'rating_after': 'up_little'})          # Sunday's real check
        C.store(e, {'provisional': True, 'rating_after': 'up_lot'})              # 20:00
        self.assertEqual((e['rating_after'], e['real_rating']), ('up_little', 'up_little'))
        C.store(e, {'provisional': True, 'rating_after': 'up_lot'})              # 03:58
        self.assertEqual(e['rating_after'], 'up_little')
        C.store(e, {'provisional': False, 'rating_after': 'up_lot'})             # 04:05 with bars
        self.assertEqual(e['rating_after'], 'up_lot')
        self.assertNotIn('real_rating', e)


class OptionsTest(unittest.TestCase):
    TODAY = datetime.date(2026, 11, 2)

    def setUp(self):                    # every test starts with Yahoo and OPRA not paused (and leaves them so)
        from osa_news import options as O
        for d, v in ((O._yahoo, {'until': 0.0, 'running': 0}), (O._opra_paused, {'until': 0.0, 'why': ''})):
            d.update(v)
            self.addCleanup(d.update, dict(v))

    def contracts(self):
        d = self.TODAY
        return [{'type': 'C', 'expiry': d + datetime.timedelta(days=4), 'strike': 5.0, 'volume': 900, 'oi': 300},
                {'type': 'C', 'expiry': d + datetime.timedelta(days=4), 'strike': 8.0, 'volume': 100, 'oi': 100},
                {'type': 'C', 'expiry': d + datetime.timedelta(days=25), 'strike': 5.0, 'volume': 50, 'oi': 600},
                {'type': 'P', 'expiry': d + datetime.timedelta(days=4), 'strike': 5.0, 'volume': 200, 'oi': 200}]

    def test_summary(self):
        from osa_news import options as O
        s = O.summarize(self.contracts(), 5.2, self.TODAY)
        self.assertEqual((s['call_volume'], s['put_volume'], s['ntm_short_calls']), (1050, 200, 900))
        self.assertEqual(s['call_put_ratio'], 5.25)
        self.assertEqual(s['volume_oi'], round(1250 / 1200, 3))
        self.assertEqual(O.parse_occ('ATEC261120C00007500'), ('C', datetime.date(2026, 11, 20), 7.5))

    def test_alpaca_first_yahoo_fallback_and_jump(self):
        from osa_news import options as O
        now = datetime.datetime(2026, 11, 2, 14, 0, tzinfo=UTC)
        a = O.activity('X', 5.2, now, alpaca=lambda s, d: self.contracts(), yahoo=lambda s, d: self.fail('no'))
        self.assertEqual((a['source'], a['fallback'], a['jump']), ('alpaca_opra', '', None))
        b = O.activity('X', 5.2, now, previous=a, alpaca=mock.Mock(side_effect=O.OptionsError('HTTP 403')),
                       yahoo=lambda s, d: self.contracts()[:2])
        self.assertEqual((b['source'], b['fallback'], b['jump']), ('yahoo', 'alpaca: HTTP 403', 1000 - 1050))
        c = O.activity('X', 5.2, now, alpaca=lambda s, d: [], yahoo=mock.Mock(side_effect=OSError('down')))
        self.assertEqual((c['source'], c.get('call_volume')), ('none', None))

    def test_opra_pause_and_yahoo_timeout(self):
        from osa_news import options as O
        import time as T
        O._opra_paused.update(until=0.0, why='')
        self.addCleanup(O._opra_paused.update, until=0.0, why='')
        now = datetime.datetime(2026, 11, 2, 14, 0, tzinfo=UTC)
        clock = [100.0]
        calls = []

        def refuse(s, d):
            calls.append(1)
            raise O.OptionsError('HTTP 403')
        for _ in range(3):
            a = O.activity('X', 5.2, now, alpaca=refuse, yahoo=lambda s, d: self.contracts(), clock=lambda: clock[0])
        self.assertEqual(len(calls), 1)                                   # paused after the refusal
        self.assertIn('alpaca paused: HTTP 403', a['fallback'])
        clock[0] += O.OPRA_PAUSE_SEC + 1
        O.activity('X', 5.2, now, alpaca=refuse, yahoo=lambda s, d: [], clock=lambda: clock[0])
        self.assertEqual(len(calls), 2)
        with mock.patch.object(O, 'YAHOO_TIMEOUT_SEC', 0.2):
            t0 = T.monotonic()
            b = O.activity('X', 5.2, now, alpaca=lambda s, d: [], yahoo=lambda s, d: (T.sleep(1.5), [])[1])
            self.assertLess(T.monotonic() - t0, 1.0)
        self.assertIn('yahoo: TimeoutError', b['fallback'])

    def test_bounded_yahoo_daemon_threads_pause_and_cap(self):
        from osa_news import options as O
        import threading
        import time as T
        O._yahoo.update(until=0.0, running=0)
        self.addCleanup(O._yahoo.update, until=0.0, running=0)
        clock = [100.0]
        release = threading.Event()
        with self.assertRaises(TimeoutError):
            O._bounded(lambda: release.wait(5), 0.1, clock=lambda: clock[0])
        names = [t for t in threading.enumerate() if t.name == 'osa-yahoo']
        self.assertTrue(names and all(t.daemon for t in names))           # never holds up the exit
        with self.assertRaisesRegex(TimeoutError, 'paused'):
            O._bounded(lambda: 1, 1, clock=lambda: clock[0])               # paused after the timeout
        clock[0] += O.YAHOO_PAUSE_SEC + 1
        self.assertEqual(O._bounded(lambda: 7, 1, clock=lambda: clock[0]), 7)
        O._yahoo['running'] = O.YAHOO_IN_FLIGHT                            # the hung ones still running
        with self.assertRaisesRegex(TimeoutError, 'busy'):
            O._bounded(lambda: 1, 1, clock=lambda: clock[0])
        O._yahoo['running'] = 0
        release.set()
        T.sleep(0.05)

    def test_shadow_is_time_bounded(self):
        import time as T
        rows = [bar(MON_0400, 5.0, 1000)]
        with mock.patch.object(B, 'minute_bars', return_value={'bars': rows, 'source': 'alpaca_sip', 'fallback': ''}), \
                mock.patch.object(B, 'yahoo_bars', side_effect=lambda s, t: (T.sleep(2.0), rows)[1]), \
                mock.patch.object(C, 'SHADOW_TIMEOUT_SEC', 0.2):
            t0 = T.monotonic()
            q = C.bars_quote('X', shadow=True)
            self.assertLess(T.monotonic() - t0, 1.0)
        self.assertEqual(q.get('_shadow_error'), 'TimeoutError')
        self.assertEqual(q['source'], 'alpaca_sip')

    def test_check_notes_options_and_the_yahoo_shadow(self):
        now = MON_0400 + datetime.timedelta(minutes=40)
        rows = [bar(MON_0400 + datetime.timedelta(minutes=i), 5.0, 1000) for i in range(40)]
        shadow = rows[:-3]                                                 # Yahoo 3 minutes behind

        def quote(sym, t, shadow=False):
            q = B.quote_from_bars({'bars': rows, 'source': 'alpaca_sip'})
            q['_bars'] = rows
            if shadow:
                q['_shadow_bars'] = shadow_rows
            return q
        shadow_rows = shadow
        opts = lambda sym, price, now_, previous=None: {'source': 'yahoo', 'fallback': 'alpaca: HTTP 403',
                                                        'call_volume': 10.0, 'put_volume': 5.0,
                                                        'ntm_short_calls': 4.0, 'jump': None}
        c = C.Checker(temp_data(), {}, facts=type('F', (), {'get': lambda self, s: {'avg_volume': 1e5}})(),
                      quote=quote, clock=lambda: now, options=opts)
        r = c.check({'key': 'x:SYM', 'id': 'x', 'symbol': 'SYM', 'rating': 'up_lot',
                     'published': I.iso(MON_0400 + datetime.timedelta(minutes=30))})
        self.assertEqual(r['points'], r['points'])                         # options and the shadow score nothing
        self.assertEqual(r['options']['source'], 'yahoo')
        self.assertIn('options (yahoo)', ' '.join(r['reasons']))
        self.assertEqual(r['shadow']['source'], 'yahoo')
        self.assertEqual(r['shadow']['lag_sec'] - r['lag_sec'], 180.0)
        self.assertIn('5', r['volume_after'])
        base = C.Checker(temp_data(), {}, facts=type('F', (), {'get': lambda self, s: {'avg_volume': 1e5}})(),
                         quote=quote, clock=lambda: now)                  # no options, no shadow: same points
        self.assertEqual(base.check({'key': 'x:SYM', 'id': 'x', 'symbol': 'SYM', 'rating': 'up_lot',
                                     'published': I.iso(MON_0400 + datetime.timedelta(minutes=30))})['points'],
                         r['points'])


class FakeFacts:
    def get(self, s):
        return {}

    def company(self, s):
        return ''


def hot_item(title, sym, when):
    return I.make_item('finviz', title, when - datetime.timedelta(minutes=5), [sym], fetched=when)


class NightQueueTest(unittest.TestCase):
    def manager(self, overnight=True):
        import test_manager as T
        case = T.ManagerTest('test_fast_and_slow_windows')
        m = case.make([T.FakeApi('a', 'market_wide')], now=SUN_2000.timestamp())
        m.config['check'] = False
        self.data = case.data
        os.makedirs(os.path.join(case.data, 'trading'), exist_ok=True)
        with open(os.path.join(case.data, 'trading', 'trade_settings_paper.json'), 'w') as h:
            json.dump({'news_overnight': overnight}, h)
        m.config.pop('_night_poll', None)
        H.HotList(case.data, facts=FakeFacts(), clock=lambda: SAT).add(
            [hot_item('Acme (ACME) wins FDA approval for its lead drug', 'ACME', SAT)])
        return m

    def entry(self):
        return H.read_hot(self.data, now=SUN_2000)[0]

    def test_night_refresh_then_the_open(self):
        m = self.manager()
        self.assertEqual(self.entry()['rating'], 'explode')
        m.open_queue(SUN_2000.timestamp())
        e = self.entry()
        self.assertEqual((e['requeued_for'], e['fresh_at']), ('night', '2026-11-02T01:00:05Z'))
        self.assertIn('run_prob', e)                                       # the hook (None until it is wired)
        self.assertTrue(H.read_hot(self.data, max_age_min=60, now=SUN_2000 + datetime.timedelta(minutes=5)))
        with open(os.path.join(H.hot_dir(self.data), 'trader_wake')) as h:
            self.assertIn('ACME', json.load(h)['why'])                     # the night trader is woken
        m.open_queue(SUN_2000.timestamp() + 600)                           # once a night
        self.assertEqual(self.entry()['fresh_at'], '2026-11-02T01:00:05Z')
        m.open_queue(MON_0358.timestamp())                                 # the open's early pass: again, from 4:00
        e = self.entry()
        self.assertEqual((e['requeued_for'], e['fresh_at']), ('open', '2026-11-02T09:00:00Z'))
        self.assertEqual(len(H.read_hot(self.data, max_age_min=240, now=MON_0400)), 1)

    def test_no_night_refresh_without_overnight_trading(self):
        m = self.manager(overnight=False)
        m.open_queue(SUN_2000.timestamp())
        self.assertNotIn('requeued_for', self.entry())
        m.open_queue(MON_0358.timestamp())
        self.assertEqual(self.entry()['requeued_for'], 'open')

    def test_kept_on_the_list_until_the_open(self):
        m = self.manager()
        m.open_queue(SUN_2000.timestamp())
        hl = H.HotList(self.data, facts=FakeFacts(), clock=lambda: SUN_2000 + datetime.timedelta(hours=7))
        self.assertTrue(hl._queued(self.entry(), SUN_2000 + datetime.timedelta(hours=7)))


class SlowPassTest(unittest.TestCase):
    """Slow checks (Alpaca, then Yahoo, timing out): the pass beats the heartbeat after each entry, stops at its
    time budget with the done entries written, and the next pass resumes with the rest - none checked twice."""

    def test_budget_beat_and_resume(self):
        import time as T
        d = temp_data()
        for i in range(6):
            when = SAT + datetime.timedelta(minutes=i)
            H.HotList(d, facts=FakeFacts(), clock=lambda w=when: w).add(
                [hot_item(f'Co{i} (CO{i}) wins FDA approval for its lead drug', f'CO{i}', when)])
        checked, beats = [], []

        class Slow:
            def check(self, e):
                checked.append(e['symbol'])
                T.sleep(0.12)
                return {'verdict': 'confirm', 'rating_after': e['rating'], 'provisional': True}
        closed = lambda ts: False
        prog = {}
        done = H.requeue(d, MON_0358.timestamp(), closed, checker=Slow(), budget_sec=0.3, beat=lambda: beats.append(1),
                         progress=prog)
        self.assertFalse(prog['complete'])
        first = len(checked)
        self.assertTrue(2 <= first < 6, first)
        self.assertEqual(len(beats), first)
        on_disk = [e for e in H.read_hot(d, now=MON_0358) if e.get('requeued_for') == 'open']
        self.assertEqual(len(on_disk), first)                             # written as it went
        done2 = H.requeue(d, MON_0358.timestamp() + 5, closed, checker=Slow(), progress=prog)
        self.assertTrue(prog['complete'])
        self.assertEqual(sorted(checked), sorted(f'CO{i}' for i in range(6)))   # each once
        self.assertEqual(len(done) + len(done2), 6)

    def test_manager_resumes_and_marks_the_pass_once_done(self):
        import time as T
        import test_manager as Tm
        case = Tm.ManagerTest('test_fast_and_slow_windows')
        m = case.make([Tm.FakeApi('a', 'market_wide')], now=MON_0358.timestamp())
        m.config['queue_pass_budget_sec'] = 0.2
        for i in range(4):
            when = SAT + datetime.timedelta(minutes=i)
            H.HotList(case.data, facts=FakeFacts(), clock=lambda w=when: w).add(
                [hot_item(f'Co{i} (CO{i}) wins FDA approval for its lead drug', f'CO{i}', when)])

        class Slow:
            def check(self, e):
                T.sleep(0.12)
                return {'verdict': 'confirm', 'rating_after': e['rating'], 'provisional': True}
        m._open_checker = lambda: Slow()
        with mock.patch.object(M.sipm, 'beat') as beat:
            m.open_queue(MON_0358.timestamp())
            self.assertNotIn(('2026-11-02', 'early'), m.queue_passes)       # not done: the next tick resumes
            self.assertTrue(beat.called)
            for k in range(5):
                m.open_queue(MON_0358.timestamp() + 1 + k)
        self.assertIn(('2026-11-02', 'early'), m.queue_passes)
        self.assertEqual(sum(1 for e in H.read_hot(case.data, now=MON_0358) if e.get('fresh_at')), 4)


class WeekendFixtureTest(unittest.TestCase):
    """The 11/1 weekend's RKLB / PLTR entries (tests/fixtures/hot_weekend_20261101.json; synthetic text on the
    captured structure): rechecked to up_little on Sunday, then the 20:00 refresh and the 03:58 pass check them
    provisionally (no session bars, the stale quote says up_lot): they stay up_little, dropped from the queue, and
    SIP's 04:00 run does not pick them."""

    def test_rklb_pltr_stay_downgraded(self):
        import shutil
        d = temp_data()
        os.makedirs(H.hot_dir(d), exist_ok=True)
        shutil.copy(os.path.join(HERE, 'fixtures', 'hot_weekend_20261101.json'),
                    os.path.join(H.hot_dir(d), 'hot_list.json'))

        class Stale:
            def check(self, e):
                return {'verdict': 'confirm', 'rating_after': e['rating'], 'provisional': True,
                        'provisional_why': 'no bars of this session'}
        closed = lambda ts: False
        H.requeue(d, SUN_2000.timestamp(), closed, checker=Stale(), stage='night')
        H.requeue(d, MON_0358.timestamp(), closed, checker=Stale(), fresh_at=MON_0400.timestamp())
        by = {e['symbol']: e for e in H.read_hot(d, now=MON_0358)}
        for sym in ('RKLB', 'PLTR'):
            self.assertEqual((by[sym]['rating_after'], by[sym].get('real_rating')), ('up_little', 'up_little'), sym)
            self.assertNotIn('fresh_at', by[sym])
        from osa_sip.pipeline import add_news_hot
        picks = add_news_hot(H.read_hot(d, max_age_min=240, now=MON_0400), {}, [], None)
        self.assertEqual(picks, ['MSFT'])


class QueueFixesTest(unittest.TestCase):
    """The vet's leftovers: the 'requeued' event before the hot list, queue_partial pruned, and an older check
    never overwriting a newer one."""

    def test_event_before_the_hot_list(self):
        d = temp_data()
        H.HotList(d, facts=FakeFacts(), clock=lambda: SAT).add(
            [hot_item('Acme (ACME) wins FDA approval for its lead drug', 'ACME', SAT)])
        order = []
        real_write = H._write

        def write(path, doc):
            order.append('list')
            real_write(path, doc)
        real_open = open

        def spy_open(path, *a, **k):
            if str(path).endswith('events.jsonl') and a and a[0] == 'a':
                order.append('event')
            return real_open(path, *a, **k)
        with mock.patch.object(H, '_write', write), mock.patch('builtins.open', spy_open):
            H.requeue(d, MON_0358.timestamp(), lambda ts: False, fresh_at=MON_0400.timestamp())
        self.assertEqual(order[:2], ['event', 'list'])

    def test_queue_partial_is_pruned(self):
        import test_manager as Tm
        case = Tm.ManagerTest('test_fast_and_slow_windows')
        m = case.make([Tm.FakeApi('a', 'market_wide')], now=MON_0358.timestamp())
        m.queue_partial = {('2026-10-30', 'open'): [{'x': 1}], ('2026-11-02', 'night'): [{'y': 1}],
                           ('2026-11-02', 'early'): [{'z': 1}]}
        with mock.patch.object(H, 'requeue', return_value=[]):
            m._queue_pass(MON_0358.timestamp(), ('2026-11-02', 'early'))
        self.assertEqual(m.queue_partial, {})                              # the done pass popped, the old one gone
        m.queue_partial = {('2026-11-01', 'early'): [{'a': 1}]}
        with mock.patch.object(H, 'requeue', side_effect=lambda *a, **k: (k['progress'].update(complete=False), [])[1]):
            m._queue_pass(MON_0358.timestamp(), ('2026-11-02', 'early'))
        self.assertEqual(list(m.queue_partial), [('2026-11-02', 'early')])

    def test_requeue_keeps_other_writers_changes(self):
        """A check applied (or a hot item added) while a pass checks the next entry is not undone by the pass's
        next write: each write replaces only its own entry in what is on disk."""
        d = temp_data()
        for i, sym in enumerate(('AAA', 'BBB')):
            when = SAT + datetime.timedelta(minutes=i)
            H.HotList(d, facts=FakeFacts(), clock=lambda w=when: w).add(
                [hot_item(f'{sym} Co ({sym}) wins FDA approval for its lead drug', sym, when)])
        keys = {e['symbol']: e['key'] for e in H.read_hot(d, now=SAT)}
        worker = {'verdict': 'confirm', 'rating_after': 'explode', 'checked': '2026-11-02T08:59:30Z', 'seconds': 1}

        class Checker:
            n = 0

            def check(self, e):
                Checker.n += 1
                if Checker.n == 1:              # while the pass checks its first entry, a worker applies to the other
                    other = keys['AAA'] if e['symbol'] == 'BBB' else keys['BBB']
                    C.apply(d, other, worker)
                    H.HotList(d, facts=FakeFacts(), clock=lambda: SAT).add(
                        [hot_item('New (NEWX) wins FDA approval for its lead drug', 'NEWX', SAT)])
                return {'verdict': 'confirm', 'rating_after': e['rating'], 'checked': '2026-11-02T08:58:01Z',
                        'provisional': True}
        H.requeue(d, MON_0358.timestamp(), lambda ts: False, checker=Checker(), fresh_at=MON_0400.timestamp())
        by = {e['symbol']: e for e in H.read_hot(d, now=SAT)}
        self.assertIn('NEWX', by)                                          # the new item kept
        self.assertTrue(all(by[s].get('requeued_for') == 'open' for s in ('AAA', 'BBB')))

    def test_an_entry_gone_from_the_list_is_not_written_back(self):
        d = temp_data()
        H.HotList(d, facts=FakeFacts(), clock=lambda: SAT).add(
            [hot_item('Acme (ACME) wins FDA approval for its lead drug', 'ACME', SAT)])
        path = os.path.join(H.hot_dir(d), 'hot_list.json')
        entry = dict(H.read_hot(d, now=SAT)[0], requeued_for='open')
        with open(path, 'w') as h:
            json.dump({'items': []}, h)                                    # aged out meanwhile
        H._merge_write(path, {'items': [entry]}, entry)
        with open(path) as h:
            self.assertEqual(json.load(h)['items'], [])

    def test_an_older_check_does_not_overwrite_a_newer_one(self):
        d = temp_data()
        H.HotList(d, facts=FakeFacts(), clock=lambda: SAT).add(
            [hot_item('Acme (ACME) wins FDA approval for its lead drug', 'ACME', SAT)])
        key = H.read_hot(d, now=SAT)[0]['key']
        newer = {'verdict': 'downgrade', 'rating_after': 'up_lot', 'checked': '2026-11-02T08:58:10Z', 'seconds': 1}
        older = {'verdict': 'confirm', 'rating_after': 'explode', 'checked': '2026-11-02T08:58:05Z', 'seconds': 9}
        C.apply(d, key, newer)                                             # the queue pass's check landed first
        with self.assertLogs('osa_news.check', 'DEBUG') as logs:
            C.apply(d, key, older)                                         # the worker's, started before it
        self.assertIn('dropped, the entry has a newer one', logs.output[0])
        e = H.read_hot(d, now=SAT)[0]
        self.assertEqual((e['rating_after'], e['check']['checked']), ('up_lot', '2026-11-02T08:58:10Z'))


class RecheckTest(unittest.TestCase):
    def test_provisional_entries_are_checked_again_in_the_fast_window(self):
        import test_manager as T
        case = T.ManagerTest('test_fast_and_slow_windows')
        now = T.FRI
        m = case.make([T.FakeApi('a', 'market_wide')], now=now)
        fresh = datetime.datetime.fromtimestamp(now, UTC) - datetime.timedelta(minutes=10)
        H.HotList(case.data, facts=FakeFacts(), clock=lambda: fresh).add(
            [hot_item('Acme (ACME) wins FDA approval for its lead drug', 'ACME', fresh)])
        path = os.path.join(H.hot_dir(case.data), 'hot_list.json')
        doc = json.load(open(path))
        doc['items'][0]['check'] = {'provisional': True, 'verdict': 'confirm', 'rating_after': 'explode'}
        json.dump(doc, open(path, 'w'))
        started = []
        m.start_check = lambda e, t: started.append(e['symbol'])
        with mock.patch.object(H, 'utc_now', return_value=datetime.datetime.fromtimestamp(now, UTC)):
            m.recheck_provisional(now)
            m.recheck_provisional(now + 10)                                # not before provisional_recheck_sec
        self.assertEqual(started, ['ACME'])
        m.next_provisional = 0
        m.recheck_provisional(datetime.datetime(2026, 10, 31, 15, 0, tzinfo=UTC).timestamp())   # Saturday: no
        self.assertEqual(started, ['ACME'])


class PaceTest(unittest.TestCase):
    def test_closed_market_pace(self):
        cfg = M.load_config()
        api = type('A', (), {'NAME': 'finviz', 'settings': {'poll_sec': 60, 'slow_poll_sec': 1800}})()
        slow = type('A', (), {'NAME': 'alphavantage', 'settings': {'poll_sec': 3600, 'slow_poll_sec': 21600}})()
        self.assertEqual(M.interval(api, True, cfg), 60)
        self.assertEqual(M.interval(api, False, cfg), 300)                 # weekend: every 5 minutes
        self.assertEqual(M.interval(api, False), 1800)                     # no config: as before
        self.assertEqual(M.interval(slow, False, cfg), 21600)              # not on the list: its own slow pace
        cfg['closed_poll_sec'] = 30
        self.assertEqual(M.interval(api, False, cfg), 60)                  # never under its own poll_sec


if __name__ == '__main__':
    unittest.main()

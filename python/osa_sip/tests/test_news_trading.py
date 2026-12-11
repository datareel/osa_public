# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
News trading in the SIP trader (python/osa_news hot list picks): news_size_factor, news_outside_trade_counts,
news_only and news_min_score, the runner share ladder, the news runner detector's rows, the news_trader core
preset, and live keeping its own limits. Offline: python3 -m unittest tests.test_news_trading (python/osa_sip).
"""

import datetime
import json
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import planner, runner  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from test_broker import Harness, at, plan_row, v1_settings  # noqa: E402

NEWS = dict(News_Hot_Rating='up_lot', News_Hot_Title='Runco wins $2 billion Army contract',
            News_Hot_Time='2026-10-21T13:55:00Z')


class NewsEntryTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def buys(self, when=None):
        return [r['intent'] for r in self.h.trader(when or at(10, 0)).ledger.records
                if r['event'] == 'placed' and r['intent']['purpose'] == 'entry']

    def cost(self, ticker):
        return sum(b['quantity'] * b['limit_price'] for b in self.buys() if b['ticker'] == ticker)

    def test_news_size_factor(self):
        self.h.settings = v1_settings(news_size_factor=2.0, max_total_exposure=5000.0, news_book=False)
        self.h.write([plan_row(), plan_row(Ticker='NEWS', DT_Rank=2, **NEWS)])
        self.h.trader(at(10, 0)).cycle()
        self.assertGreater(self.cost('NEWS'), 1.5 * self.cost('RUN'))      # $500 limit -> $1,000 for news
        self.assertLessEqual(self.cost('NEWS'), 1000.01)
        ledger = self.h.trader(at(10, 1)).ledger.records
        entry = [r for r in ledger if r['event'] == 'news_entry']
        self.assertEqual([(e['ticker'], e['rating']) for e in entry], [('NEWS', 'up_lot')])

    def fill_all(self, when):
        t = self.h.trader(when)
        for o in t.ledger.state().open_orders(purpose='entry'):
            t.ledger.append('status', client_order_id=o['client_order_id'], ticker=o['ticker'], status='FILLED',
                            filled_qty=o['quantity'], filled_price=o['limit_price'])

    def test_news_outside_trade_counts(self):
        self.h.settings = v1_settings(max_trades_per_day=1, max_total_exposure=5000.0, news_book=False)
        self.h.write([plan_row(Ticker='NEWS', **NEWS), plan_row(Ticker='TWO', DT_Rank=2)])
        self.h.trader(at(10, 0)).cycle()
        self.fill_all(at(10, 1))
        t = self.h.trader(at(10, 2))
        self.assertEqual((t._bought_tickers(self.h.settings), t._news_tickers()), ({'NEWS', 'TWO'}, {'NEWS'}))
        self.assertEqual(t._trade_count(self.h.settings, news=False), 1)     # TWO only: NEWS is outside
        self.assertEqual(t._trade_count(self.h.settings, news=True), 0)
        off = v1_settings(max_trades_per_day=1, news_outside_trade_counts=False, news_book=False)
        self.assertEqual(t._trade_count(off, news=True), 2)

    def test_news_only_and_floor(self):
        s = v1_settings(news_only=True, min_day_trade_score=55, news_min_score=35)
        self.assertIn('news_only', planner.eligible(plan_row(), s))
        self.assertEqual(planner.eligible(plan_row(Day_Trade_Score=40, **NEWS), s), '')
        self.assertIn('score 30', planner.eligible(plan_row(Day_Trade_Score=30, **NEWS), s))
        self.assertIn('under 55', planner.eligible(plan_row(Day_Trade_Score=40), v1_settings()))
        self.assertFalse(planner.news_pick(plan_row(News_Hot_Rating='down_lot')))
        self.assertFalse(planner.news_pick(plan_row(News_Hot_Rating=float('nan'))))


class NewsBookTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def records(self, when=None):
        return self.h.trader(when or at(10, 59)).ledger.records

    def bought(self, ticker):
        return [r for r in self.records() if r['event'] == 'placed' and r['intent']['ticker'] == ticker
                and r['intent']['purpose'] == 'entry']

    def fill(self, ticker, when, price=None):
        t = self.h.trader(when)
        for o in t.ledger.state().open_orders(ticker, purpose='entry'):
            t.ledger.append('status', client_order_id=o['client_order_id'], ticker=ticker, status='FILLED',
                            filled_qty=o['quantity'], filled_price=price or o['limit_price'])

    def test_news_play_never_bigger_than_a_list_trade(self):
        """news_list_limits (on, 11/02 WETO 10,000 x 0.99 on a $5,000 list limit): the news book's $3,000 is cut to the
        list's max_position_dollars ($500 here)."""
        self.h.settings = v1_settings(news_max_position_dollars=3000.0, news_max_risk_per_trade=1e6,
                                      news_size_factor=1.0)
        self.h.write([plan_row(), plan_row(Ticker='NEWS', DT_Rank=2, **NEWS)])
        self.h.trader(at(10, 0)).cycle()
        cost = sum(r['intent']['quantity'] * r['intent']['limit_price'] for r in self.bought('NEWS'))
        self.assertTrue(0 < cost <= 500.01, cost)

    def test_own_limits_sized_to_cash(self):
        self.h.settings = v1_settings(news_max_position_dollars=3000.0, news_max_risk_per_trade=1e6,
                                      news_size_factor=1.0, news_list_limits=False)
        self.h.write([plan_row(), plan_row(Ticker='NEWS', DT_Rank=2, **NEWS)])
        self.h.trader(at(10, 0)).cycle()
        news = self.bought('NEWS')
        cost = sum(r['intent']['quantity'] * r['intent']['limit_price'] for r in news)
        self.assertGreater(cost, 2500)                    # the news book's $3,000, not the regular $500
        self.assertLessEqual(cost, 3000.01)
        self.assertEqual(news[0].get('book'), 'news')     # the order lines carry the book
        self.assertNotIn('book', self.bought('RUN')[0])
        entry = [r for r in self.records() if r['event'] == 'news_entry']
        self.assertEqual((entry[0]['ticker'], entry[0]['book']), ('NEWS', 'news'))
        big = Harness()
        try:                                              # $20,000 asked, $10,000 cash: sized down, not refused
            big.settings = v1_settings(news_max_position_dollars=20000.0, news_max_risk_per_trade=1e6,
                                       news_max_total_exposure=1e6)
            big.write([plan_row(Ticker='NEWS', **NEWS)])
            big.trader(at(10, 0)).cycle()
            placed = [r for r in big.trader(at(10, 1)).ledger.records if r['event'] == 'placed']
            self.assertTrue(placed)
            self.assertLessEqual(sum(r['intent']['quantity'] * r['intent']['limit_price'] for r in placed), 10000)
        finally:
            big.close()

    def test_any_regular_kill_stops_news_too(self):
        # PROD 11/20 (trader_enter.inc news_open): any trip of the main kill switch stops the news book too (a manual,
        # daily loss, order cap or broker-off trip used to let the news book keep entering)
        self.h.write([plan_row(), plan_row(Ticker='NEWS', DT_Rank=2, **NEWS)])
        t = self.h.trader(at(9, 59))
        t.trip('by hand', category='manual')
        self.h.trader(at(10, 0)).cycle()
        self.assertFalse(self.bought('NEWS'))
        self.assertFalse(self.bought('RUN'))

    def test_broker_trouble_stops_news_too(self):
        self.h.write([plan_row(Ticker='NEWS', **NEWS)])
        self.h.trader(at(9, 59)).trip('5 broker errors in a row', category='infra')
        self.h.trader(at(10, 0)).cycle()
        self.assertFalse(self.bought('NEWS'))

    def test_news_kill_stops_only_news(self):
        self.h.settings = v1_settings(news_max_daily_loss=100.0, account_floor_pct=0.0)
        self.h.write([plan_row(Ticker='NEWS', **NEWS)])
        self.h.trader(at(10, 0)).cycle()
        self.fill('NEWS', at(10, 1))
        t = self.h.trader(at(10, 2))
        state = t.ledger.state()
        t._news_risk(state, {'NEWS': 1.0}, {'NEWS'})     # the news position far under water
        self.assertTrue(t.news_kill.tripped())
        self.assertFalse(t.kill.tripped())
        self.assertIn('news daily loss', t.news_kill.reason())
        self.assertFalse(t._news_open())

    def test_emergency_floor_trips_both(self):
        self.h.settings = v1_settings(account_floor_pct=1.0, news_max_daily_loss=1e9)
        self.h.write([plan_row(Ticker='NEWS', **NEWS)])
        self.h.trader(at(10, 0)).cycle()
        self.fill('NEWS', at(10, 1))
        t = self.h.trader(at(10, 2))
        t._news_risk(t.ledger.state(), {'NEWS': 1.0}, {'NEWS'})
        self.assertTrue(t.news_kill.tripped())
        self.assertTrue(t.kill.tripped())
        self.assertIn('emergency floor', t.kill.reason())

    def test_reentry_rules_and_order_ids(self):
        self.h.settings = v1_settings(news_unlimited_trades=True, news_max_reentries=2)
        self.h.write([plan_row(Ticker='NEWS', **NEWS)])
        self.h.trader(at(10, 0)).cycle()
        self.fill('NEWS', at(10, 1))
        t = self.h.trader(at(10, 2))
        state = t.ledger.state()
        self.assertFalse(t._may_reenter('NEWS', state, {'NEWS'}))       # still held
        h = state.holdings['NEWS']
        t.ledger.append('placed', intent={'ticker': 'NEWS', 'leg': 'x1t', 'side': 'SELL', 'order_type': 'LIMIT',
                                          'quantity': h.shares, 'limit_price': 10.4, 'client_order_id': 'sell1',
                                          'purpose': 'exit'}, order_id='s1', combo_order_id=None, version=1)
        t.ledger.append('status', client_order_id='sell1', ticker='NEWS', status='FILLED', filled_qty=h.shares,
                        filled_price=10.4)
        t = self.h.trader(at(10, 3))
        state = t.ledger.state()
        self.assertTrue(t._may_reenter('NEWS', state, {'NEWS'}))
        self.assertFalse(t._may_reenter('OTHER', state, set()))
        self.assertGreater(state.holdings['NEWS'].realized, 0)
        off = self.h.trader(at(10, 3))
        off.settings = v1_settings(news_unlimited_trades=False)
        self.assertFalse(off._may_reenter('NEWS', state, {'NEWS'}))
        state.holdings['NEWS'].rounds = 2
        self.assertFalse(t._may_reenter('NEWS', state, {'NEWS'}))       # news_max_reentries reached


class RoundTripTests(unittest.TestCase):
    def test_second_round_has_its_own_cost(self):
        from osa_sip.broker.ledger import Holding
        h = Holding()
        h.buy(100, 10.0)
        h.sell(100, 11.0)
        self.assertEqual((h.shares, round(h.realized, 2)), (0, 100.0))
        h.buy(50, 20.0)                                   # a re-entry at twice the price
        self.assertEqual((h.rounds, h.avg_cost), (2, 20.0))
        h.sell(50, 19.0)
        self.assertEqual(round(h.realized, 2), 50.0)      # +100 then -50
        self.assertEqual((h.bought, round(h.cost, 2)), (150, 2000.0))   # the day's totals for cash
        one = Holding()
        one.buy(100, 10.0)
        one.sell(50, 11.0)
        one.buy(50, 9.0)                                  # an add while still holding: the same round
        self.assertEqual((one.rounds, round(one.avg_cost, 4)), (1, round(1450 / 150, 4)))
        self.assertEqual(round(one.realized, 4), round(550 - 1450 / 150 * 50, 4))   # the old formula


class LadderTests(unittest.TestCase):
    def test_strength_and_caps(self):
        s = TradeSettings(runner_min_gain_pct=10, max_risk_per_trade=1e9, runner_max_capital_pct=50,
                          runner_max_volume_pct=5)
        row = {'Buy_Start': 5.0, 'Stop_Exit': 4.5, 'Runner_Gain_Pct': 12}
        self.assertEqual(runner.ladder_shares(row, s, 'regular', 1e9)[0], 1000)
        self.assertEqual(runner.ladder_shares({**row, 'Runner_Gain_Pct': 25}, s, 'regular', 1e9)[0], 5000)
        self.assertEqual(runner.ladder_shares({**row, 'Runner_Gain_Pct': 45}, s, 'regular', 1e9)[0], 10000)
        self.assertEqual(runner.ladder_shares({**row, 'Runner_Score': 6, 'News_Hot_Rating': 'explode'}, s, 'regular',
                                              1e9)[0], 10000)
        self.assertEqual(runner.ladder_shares({**row, 'Runner_Gain_Pct': 45}, s, 'regular', 20000)[0], 2000)   # 50%
        risk = TradeSettings(runner_min_gain_pct=10, max_risk_per_trade=100)
        self.assertEqual(runner.ladder_shares(row, risk, 'regular', 1e9)[0], 200)                       # $0.50 stop
        n, why = runner.ladder_shares({**row, 'Volume': 4000}, s, 'regular', 1e9)
        self.assertEqual(n, 200)                                                                         # 5% of volume
        self.assertIn('session volume', why)
        self.assertEqual(runner.ladder_shares(row, TradeSettings(runner_ladder_shares=[]), 'regular', 1e9), (0, ''))

    def test_live_keeps_its_own_limits(self):
        s = TradeSettings(news_size_factor=3.0, news_outside_trade_counts=True)
        for live in (s.live_settings(), s.live_rules()):
            self.assertEqual((live.news_size_factor, live.news_outside_trade_counts, live.runner_ladder_shares),
                             (1.0, False, []))
            self.assertEqual((live.news_book, live.news_only_sessions, live.account_floor_pct,
                              live.news_min_price, live.news_unlimited_trades), (False, [], 0.0, 1.0, False))
            # the news gate is the one news rule live has (design rule 2026-10-31): on, 6 hours, from the live settings
            self.assertEqual((live.news_gate, live.news_gate_hours), (True, 6.0))
        off = TradeSettings(news_gate=False, news_gate_hours=3.0)
        self.assertEqual((off.live_settings().news_gate, off.live_rules().news_gate_hours), (False, 3.0))

    def test_live_differs_from_before_only_in_the_gate(self):
        import dataclasses
        s = TradeSettings()
        for live in (s.live_settings(), s.live_rules()):
            before = dataclasses.replace(live, news_gate=False)          # what live had before the gate
            changed = {f.name for f in dataclasses.fields(live) if getattr(live, f.name) != getattr(before, f.name)}
            self.assertEqual(changed, {'news_gate'})

    def test_detector_rows(self):
        h = Harness()
        try:
            t = h.trader(at(10, 0))
            hot = Path(h.paths.data_dir) / 'news' / 'hot'
            hot.mkdir(parents=True)
            doc = {'time': time.time(), 'runners': [{'Ticker': 'RUNR', 'Runner_Score': 5, 'Volume': 1e6}]}
            (hot / 'runners.json').write_text(json.dumps(doc))
            self.assertEqual([r['Ticker'] for r in t._detector_runners()], ['RUNR'])
            doc['time'] = time.time() - 600
            (hot / 'runners.json').write_text(json.dumps(doc))
            self.assertEqual(t._detector_runners(), [])                # stale
        finally:
            h.close()


class NewsGateTests(unittest.TestCase):
    def setUp(self):
        import datetime
        import tempfile
        self.data = Path(tempfile.mkdtemp())
        idx = self.data / 'news' / 'by_symbol'
        idx.mkdir(parents=True)
        now = datetime.datetime.now(datetime.timezone.utc)
        iso = lambda h: (now - datetime.timedelta(hours=h)).strftime('%Y-%m-%dT%H:%M:%SZ')   # noqa: E731
        (idx / 'BAD.json').write_text(json.dumps({'items': [
            {'id': 'b1', 'time': iso(1), 'title': 'Bad files for Chapter 11', 'rating': 'dumped'}]}))
        (idx / 'UP.json').write_text(json.dumps({'items': [
            {'id': 'u1', 'time': iso(2), 'title': 'Up to be acquired', 'rating': 'explode'}]}))
        (idx / 'OLD.json').write_text(json.dumps({'items': [
            {'id': 'o1', 'time': iso(30), 'title': 'Old offering', 'rating': 'down_lot'}]}))
        (idx / 'MENT.json').write_text(json.dumps({'items': [
            {'id': 'm1', 'time': iso(1), 'title': 'Other co plunges as Ment cuts traffic', 'rating': 'dumped',
             'subjects': []}]}))
        (idx / 'CHK.json').write_text(json.dumps({'items': [
            {'id': 'c1', 'time': iso(1), 'title': 'Chk prices offering', 'rating': 'down_lot'}]}))
        hot = self.data / 'news' / 'hot'
        hot.mkdir()
        (hot / 'hot_list.json').write_text(json.dumps({'items': [{'id': 'c1', 'rating_after': 'down_little'}]}))

    def gate(self, **kw):
        from osa_sip.broker.news_gate import NewsGate
        return NewsGate(self.data, TradeSettings(**kw))

    def test_long_and_short(self):
        g = self.gate()
        self.assertIn('dumped news', g.reason('BAD', 'long', 'regular'))
        self.assertEqual(g.reason('BAD', 'short', 'regular'), '')
        self.assertIn('explode news', g.reason('UP', 'short', 'regular'))
        self.assertEqual(g.reason('UP', 'long', 'regular'), '')
        self.assertEqual(g.reason('OLD', 'long', 'regular'), '')         # 30 h old: not fresh
        self.assertEqual(g.reason('CHK', 'long', 'regular'), '')         # the check downgraded it
        self.assertEqual(g.reason('NONE', 'long', 'regular'), '')
        self.assertEqual(g.reason('MENT', 'long', 'regular'), '')         # only mentioned: not its news
        self.assertEqual(self.gate(news_gate=False).reason('BAD', 'long', 'regular'), '')
        self.assertIn('down_lot', self.gate(news_gate_hours=48).reason('OLD', 'long', 'regular'))

    def test_news_only_sessions(self):
        g = self.gate(news_only_sessions=['pre', 'post'])
        self.assertIn('news_only_sessions', g.reason('NONE', 'long', 'pre'))
        self.assertEqual(g.reason('NONE', 'long', 'regular'), '')
        self.assertEqual(g.reason('UP', 'long', 'post'), '')
        self.assertEqual(g.reason('BAD', 'short', 'pre'), '')
        self.assertIn('news gate', g.reason('UP', 'short', 'pre'))           # the gate answers first

    def test_settings_load_sessions(self):
        import tempfile
        f = Path(tempfile.mkdtemp()) / 's.json'
        f.write_text(json.dumps({'news_only_sessions': ['Pre', 'post', 'nope']}))
        self.assertEqual(TradeSettings.load(f).news_only_sessions, ['pre', 'post'])

    def test_trader_refuses_a_long_on_bad_news(self):
        h = Harness()
        try:
            idx = Path(h.paths.data_dir) / 'news' / 'by_symbol'
            idx.mkdir(parents=True)
            (idx / 'RUN.json').write_text((self.data / 'news' / 'by_symbol' / 'BAD.json').read_text())
            h.cycle(at(10, 0))
            refused = [r for r in h.trader(at(10, 1)).ledger.records if r['event'] == 'refused']
            placed = [r for r in h.trader(at(10, 1)).ledger.records if r['event'] == 'placed']
            self.assertEqual(placed, [])
            self.assertIn('news gate: dumped news', refused[0]['reason'])
        finally:
            h.close()


class PresetTests(unittest.TestCase):
    def test_news_trader_preset(self):
        import tempfile
        from osa_sip.cores import registry
        main = tempfile.mkdtemp()
        (Path(main) / 'trading').mkdir()
        (Path(main) / 'trading' / 'trade_settings_paper.json').write_text(json.dumps({'max_position_dollars': 900}))
        root, made = registry.init_core(main, 'news_trader', preset='news_trader')
        s = json.loads((Path(root) / 'trading' / 'trade_settings_paper.json').read_text())
        self.assertEqual((s['max_position_dollars'], s['news_only'], s['runner_mode'], s['extended_hours']),
                         (900, True, True, True))
        loaded = TradeSettings.load(Path(root) / 'trading' / 'trade_settings_paper.json', own_file=True)
        self.assertEqual(loaded.runner_ladder_shares, [1000, 5000, 10000])
        with self.assertRaises(registry.CoreError):
            registry.init_core(main, 'other', preset='nope')
        self.assertTrue(s['news_unlimited_trades'] and s['account_floor_pct'] == 25.0)
        registry.init_core(main, 'plain')                         # made before the preset existed
        path, changes = registry.apply_preset(main, 'plain', 'news_trader')
        self.assertTrue(changes)
        self.assertNotIn('news_only', json.loads(Path(path).read_text()))    # dry run: nothing written
        registry.apply_preset(main, 'plain', 'news_trader', apply=True)
        self.assertTrue(json.loads(Path(path).read_text())['news_only'])
        self.assertTrue(list(Path(path).parent.glob('trade_settings_paper.json.bak_*')))
        self.assertEqual(registry.apply_preset(main, 'plain', 'news_trader')[1], [])


if __name__ == '__main__':
    unittest.main()


class NewsGateFailsOpenTests(unittest.TestCase):
    """Bad news data never refuses an entry or raises (live has the gate since 2026-10-31)."""

    def test_missing_corrupt_and_odd_items(self):
        import tempfile
        from osa_sip.broker.news_gate import NewsGate
        from osa_sip.broker.settings import TradeSettings
        live = TradeSettings().live_settings()
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(NewsGate(d, live).reason('AAPL', 'long', 'regular'), '')       # no database
            sym = Path(d) / 'news' / 'by_symbol'
            sym.mkdir(parents=True)
            for body in ('{bad json', '[1, 2]', '{"items": [{"time": 1, "rating": "dumped"}]}',
                         '{"items": [3, {"time": null}]}', '{"items": {"time": "x"}}'):
                (sym / 'AAPL.json').write_text(body)
                self.assertEqual(NewsGate(d, live).reason('AAPL', 'long', 'regular'), '', body)
            (Path(d) / 'news' / 'hot').mkdir()
            hot = Path(d) / 'news' / 'hot' / 'hot_list.json'
            (sym / 'AAPL.json').write_text('{"items": []}')
            # the hot list and its weekend queue (fresh_at): bad, missing or corrupt queue data is no news
            for body in ('{"items": 7}', '{bad', '[1]',
                         '{"items": [{"symbol": "AAPL", "fresh_at": 5, "rating": "dumped"}]}',
                         '{"items": [{"symbol": "AAPL", "fresh_at": "2999-01-01T00:00:00Z"}]}',
                         '{"items": [{"symbol": null, "fresh_at": "2999-01-01T00:00:00Z", "rating": "explode"}]}',
                         '{"items": [3, "x", {"symbol": "AAPL", "fresh_at": {"a": 1}}]}'):
                hot.write_text(body)
                for side in ('long', 'short'):
                    self.assertEqual(NewsGate(d, live).reason('AAPL', side, 'regular'), '', (body, side))
            # a good queued item still refuses as before, from its fresh_at (the 4:00:00 open), not before it
            hot.write_text('{"items": [{"id": "q1", "symbol": "AAPL", "fresh_at": "2999-01-01T00:00:00Z", '
                           '"rating": "dumped", "rating_after": "dumped", "title": "t"}]}')
            self.assertEqual(NewsGate(d, live).reason('AAPL', 'long', 'regular'), '')
            past = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
            hot.write_text('{"items": [{"id": "q1", "symbol": "AAPL", "fresh_at": "%s", '
                           '"rating": "dumped", "rating_after": "dumped", "title": "t"}]}' % past)
            self.assertIn('news gate', NewsGate(d, live).reason('AAPL', 'long', 'regular'))

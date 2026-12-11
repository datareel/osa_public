# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The personal core's per-session trade quota (personal_quota, broker/personal_quota.py): pre-market news-based only and capped,
the regular session forced past the gates when behind the pacing schedule (technical impossibilities skip a
candidate, the gates it would have failed recorded, organic entries counting, the target a cap), after hours news
only, the entry tags, the journal's split, the settings and the catalog, and every other core / mode unaffected.
python3 -m unittest tests.test_personal_quota (from python/osa_sip)
"""
import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip import journal, settings_catalog as catalog  # noqa: E402
from osa_sip.broker import personal_quota as dq  # noqa: E402
from osa_sip.broker.base import DryRunBroker  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.news_gate import NewsGate  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradePaths, TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader, entry_types  # noqa: E402
from test_broker import DAY, EnvKill, plan_row, v1_settings  # noqa: E402
os.environ['OSA_QUOTA_CORE'] = 'personal'   # the quota's core for these tests (never the live data root's flags/quota_core)

NEWS = {'gate_rating': 'up_lot', 'time': '2026-10-21T11:00:00Z', 'title': 'Company wins a big contract'}


def at(hhmm: str) -> datetime.datetime:
    h, m = hhmm.split(':')
    return datetime.datetime.combine(DAY, datetime.time(int(h), int(m)))


def row(ticker, phase='regular', score=70.0, price=10.0, **over):
    r = plan_row(Ticker=ticker, Day_Trade_Score=score, Close=price, Reference_Price=price, Intraday_Last=price,
                 Buy_Start=round(price * 0.98, 2), Add_Price=round(price * 0.95, 2), Stop_Exit=round(price * 0.92, 2),
                 Sell_Target_1=round(price * 1.04, 2), Sell_Target_2=round(price * 1.08, 2), Session_Phase=phase,
                 Session_Score=score)
    r.update(over)
    return r


class QuotaBase(unittest.TestCase):
    """A dry-run trader running as the personal core (OSA_CORE=personal) with the quota on; the news per ticker in
    self.news (NewsGate.qualifying), halts in self.halted, the broker's size limit in self.too_big."""
    core = 'personal'
    mode = 'dry_run'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tp = TradePaths(Path(self.tmp.name))
        self.plan = Path(self.tmp.name) / 'plan.csv'
        self.broker = DryRunBroker(100000.0)
        self.news, self.halted, self.too_big, self.pre_buy = {}, set(), set(), {}
        self.gainers = []
        env = {k: v for k, v in os.environ.items() if k not in ('OSA_CORE', 'OSA_CORE_MAIN_DATA')}
        if self.core:
            env['OSA_CORE'] = self.core
        real_pre_buy = Trader._pre_buy
        patches = [
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(NewsGate, 'qualifying', lambda gate, tk, side='long': self.news.get(tk)),
            mock.patch.object(Trader, '_halt_open', lambda tr, tk: tk in self.halted),
            mock.patch.object(Trader, '_liquidity_reason',
                              lambda tr, tk, intents: 'liquidity: over 1% of the ADV' if tk in self.too_big else ''),
            mock.patch.object(Trader, '_pre_buy', lambda tr, tk, r, last=None, etype=None:
                              self.pre_buy.get(tk) or real_pre_buy(tr, tk, r, last, etype)),
            mock.patch('osa_sip.broker.candles.gainers', side_effect=lambda *a: list(self.gainers)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def write(self, rows):
        pd.DataFrame(rows).to_csv(self.plan, index=False)

    def settings(self, **over):
        base = dict(personal_quota=True, extended_hours=True, max_position_dollars=500.0, max_risk_per_trade=50.0,
                    max_total_exposure=100000.0, max_open_positions=50, max_daily_loss=10000.0, goal_enabled=False,
                    min_day_trade_score=30.0, ext_min_session_score=30.0, ext_require_window=False,
                    ext_min_timing_days=0, news_gate=True, personal_quota_max_open=50)
        return v1_settings(**{**base, **over})

    def cycle(self, when, **over) -> Trader:
        t = Trader(self.mode, self.settings(**over), self.tp, self.broker, self.plan, clock=lambda: at(when),
                   kill=EnvKill(self.tp.kill_file), sleep=lambda s: None)
        t.cycle()
        return t

    @staticmethod
    def levels(t, ticker=None):
        return [r for r in t.ledger.records if r['event'] == 'entry_levels' and (ticker is None or r['ticker'] == ticker)]

    @staticmethod
    def refused(t, ticker):
        return [r['reason'] for r in t.ledger.records if r['event'] == 'refused' and r['ticker'] == ticker]


class PureTests(unittest.TestCase):
    def test_quota_core_env(self):
        class S:
            personal_quota = True
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(dq.quota_core({'OSA_DATA': t}), 'personal')
            os.makedirs(os.path.join(t, 'flags'))
            with open(os.path.join(t, 'flags', 'quota_core'), 'w') as h:
                h.write('# the personal core here\nowner_core  # its name\n')
            self.assertEqual(dq.quota_core({'OSA_DATA': t}), 'owner_core')
            self.assertEqual(dq.quota_core({'OSA_DATA': t, 'OSA_QUOTA_CORE': 'x'}), 'x')
        self.assertEqual(dq.quota_core({'OSA_DATA': '/nonexistent'}), 'personal')
        self.assertEqual(dq.quota_core({'OSA_QUOTA_CORE': ' other '}), 'other')
        self.assertFalse(dq.active(S(), 'virtual', {'OSA_CORE': 'other', 'OSA_DATA': '/nonexistent'}))
        self.assertTrue(dq.active(S(), 'virtual', {'OSA_CORE': 'other', 'OSA_QUOTA_CORE': 'other'}))
        self.assertFalse(dq.active(S(), 'paper', {'OSA_CORE': 'other', 'OSA_QUOTA_CORE': 'other'}))

    def test_quota_core_reads_the_main_root_for_a_dev_core(self):
        # review dev.md 1: a dev core's trader has OSA_DATA on cores/<name>/ (registry.activate); the flag is the main root's
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(os.path.join(t, 'flags'))
            with open(os.path.join(t, 'flags', 'quota_core'), 'w') as h:
                h.write('owner_core\n')
            dev = os.path.join(t, 'cores', 'owner_core')
            os.makedirs(dev)
            self.assertEqual(dq.quota_core({'OSA_DATA': dev, 'OSA_CORE_MAIN_DATA': t}), 'owner_core')
            self.assertTrue(dq.active(type('S', (), {'personal_quota': True})(), 'virtual',
                                      {'OSA_DATA': dev, 'OSA_CORE_MAIN_DATA': t, 'OSA_CORE': 'owner_core'}))

    def test_linear_schedule_and_required(self):
        s = TradeSettings()
        self.assertEqual(s.personal_quota_schedule['10:00'], 2)
        self.assertEqual(s.personal_quota_schedule['10:30'], 4)
        self.assertEqual(s.personal_quota_schedule['15:30'], 25)
        self.assertEqual(len(s.personal_quota_schedule), 12)              # every 30 min, 10:00-15:30
        vals = [s.personal_quota_schedule[k] for k in sorted(s.personal_quota_schedule)]
        self.assertEqual(vals, sorted(vals))
        self.assertEqual(dq.required(s, at('09:45')), 0)
        self.assertEqual(dq.required(s, at('10:00')), 2)
        self.assertEqual(dq.required(s, at('10:29')), 2)
        self.assertEqual(dq.required(s, at('15:40')), 25)
        self.assertEqual(dq.required(TradeSettings(personal_quota_regular_target=10), at('15:40')), 10)   # never over

    def test_schedule_check_settings_and_catalog(self):
        self.assertEqual(dq.schedule_check({'10:00': 2, '11:00': 4}), '')
        self.assertIn('cumulative', dq.schedule_check({'10:00': 4, '11:00': 2}))
        self.assertIn('regular session', dq.schedule_check({'08:00': 1}))
        self.assertIn('whole number', dq.schedule_check({'10:00': 1.5}))
        self.assertEqual(catalog.json_check('personal_quota_schedule', TradeSettings().personal_quota_schedule), '')
        for key in ('personal_quota', 'personal_quota_pre_max', 'personal_quota_regular_target', 'personal_quota_schedule',
                    'personal_quota_force_until', 'personal_quota_max_open', 'personal_quota_entry_pad_pct'):
            self.assertIn(key, catalog.TRADER)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'trade_settings_paper.json'
            p.write_text(json.dumps({'personal_quota': True, 'personal_quota_schedule': {'10:00': 3, '10:30': 1}}))
            with self.assertRaises(TradeConfigError):
                TradeSettings.load(p, own_file=True)
            p.write_text(json.dumps({'personal_quota': True, 'personal_quota_schedule': {'10:00': 3, '12:00': 25}}))
            s = TradeSettings.load(p, own_file=True)
            self.assertEqual(dq.required(s, at('11:00')), 3)

    def test_default_off_live_off_and_only_the_personal_core(self):
        self.assertFalse(TradeSettings().personal_quota)                  # code default off
        on = TradeSettings(personal_quota=True)
        self.assertFalse(on.live_settings().personal_quota)
        self.assertFalse(on.live_rules().personal_quota)
        self.assertTrue(dq.active(on, 'virtual', {'OSA_CORE': 'personal', 'OSA_DATA': '/nonexistent'}))
        self.assertTrue(dq.active(on, 'dry_run', {'OSA_CORE': 'personal', 'OSA_DATA': '/nonexistent'}))
        self.assertFalse(dq.active(on, 'paper', {'OSA_CORE': 'personal', 'OSA_DATA': '/nonexistent'}))     # never paper or live
        self.assertFalse(dq.active(on, 'live', {'OSA_CORE': 'personal', 'OSA_DATA': '/nonexistent'}))
        self.assertFalse(dq.active(on, 'virtual', {'OSA_DATA': '/nonexistent'}))                      # production (no core)
        self.assertFalse(dq.active(on, 'virtual', {'OSA_CORE': 'news_trader', 'OSA_DATA': '/nonexistent'}))
        self.assertFalse(dq.active(TradeSettings(), 'virtual', {'OSA_CORE': 'personal', 'OSA_DATA': '/nonexistent'}))

    def test_ranked_list_then_gainers(self):
        out = dq.ranked([row('B', score=40), row('A', score=80)],
                        [{'Ticker': 'A', 'Price': 5}, {'Ticker': 'G1', 'Price': 3, 'Change': 50},
                         {'Ticker': 'G2', 'Price': 2, 'Change': 30}])
        self.assertEqual([r['Ticker'] for r in out], ['A', 'B', 'G1', 'G2'])
        self.assertEqual(out[2]['Gainer_Rank'], 2)

    def test_forced_row_levels(self):
        s = TradeSettings(min_stop_pct=3.0)
        r = dq.forced_row(row('A'), 10.0, s)                            # the list's stop / targets still bracket it
        self.assertEqual((r['Buy_Start'], r['Stop_Exit'], r['Sell_Target_1']), (10.03, 9.2, 10.4))
        r = dq.forced_row(row('A'), 11.0, s)                            # over the list's target: derived levels
        self.assertEqual(r['Buy_Start'], 11.03)
        self.assertAlmostEqual(r['Stop_Exit'], round(11.03 * 0.97, 2))
        self.assertGreater(r['Sell_Target_1'], r['Buy_Start'])

    def test_real_news_gate_qualifying(self):
        """NewsGate.qualifying on the JSON files: a fresh up item qualifies; a fresh down item or an old one not."""
        with tempfile.TemporaryDirectory() as d:
            by = Path(d) / 'news' / 'by_symbol'
            by.mkdir(parents=True)
            now = datetime.datetime(2026, 10, 21, 12, 0, tzinfo=datetime.timezone.utc)
            item = lambda h, r: {'id': f"{h}{r}", 'time': (now - datetime.timedelta(hours=h)).strftime(
                '%Y-%m-%dT%H:%M:%SZ'), 'rating': r, 'title': 't'}
            (by / 'UP.json').write_text(json.dumps({'items': [item(1, 'up_lot')]}))
            (by / 'OLD.json').write_text(json.dumps({'items': [item(30, 'explode')]}))
            (by / 'MIX.json').write_text(json.dumps({'items': [item(1, 'explode'), item(2, 'dumped')]}))
            env = {k: v for k, v in os.environ.items() if k != 'OSA_CORE_MAIN_DATA'}
            env['OSA_NEWS_GATE_TABLE'] = 'off'
            with mock.patch.dict(os.environ, env, clear=True):
                g = NewsGate(d, TradeSettings(), now)
                self.assertEqual(g.qualifying('UP')['gate_rating'], 'up_lot')
                self.assertIsNone(g.qualifying('OLD'))
                self.assertIsNone(g.qualifying('MIX'))
                self.assertIsNone(g.qualifying('NONE'))

    def test_scorecard_split(self):
        trips = [{'session': 'regular', 'forced': True, 'result': 'Win', 'net': 30.0},
                 {'session': 'regular', 'forced': True, 'result': 'Loss', 'net': -10.0},
                 {'session': 'regular', 'forced': False, 'result': 'Win', 'net': 20.0},
                 {'session': 'pre', 'forced': False, 'result': 'Loss', 'net': -5.0},
                 {'session': 'post', 'forced': False, 'result': 'Open', 'net': 0.0}]
        c = dq.scorecard(trips)
        self.assertEqual(c['regular']['forced'], {'n': 2, 'open': 0, 'wins': 1, 'win_pct': 50.0, 'pnl': 20.0,
                                                  'expectancy': 10.0})
        self.assertEqual((c['regular']['organic']['n'], c['regular']['organic']['pnl']), (1, 20.0))
        self.assertEqual((c['pre']['organic']['win_pct'], c['pre']['forced']['n']), (0.0, 0))
        self.assertEqual((c['post']['all']['n'], c['post']['all']['open']), (0, 1))
        self.assertEqual((c['all']['forced']['n'], c['all']['organic']['n'], c['all']['all']['pnl']), (2, 2, 35.0))
        self.assertIn('regular forced: n 2, win 50.0%', dq.scorecard_text(c))


class JournalTests(unittest.TestCase):
    def test_journal_quota_trips_and_card(self):
        """journal.quota_card on a personal core ledger: the tagged round trips by session and forced / organic;
        another core's ledger is not counted."""
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            day = DAY.isoformat()

            def ledger(core, trips):
                led = Ledger(data / 'cores' / core / 'trading' / 'webull' / 'virtual' / f"{day}.jsonl",
                             clock=lambda: at('10:00'))
                for t, session, forced, buy, sell in trips:
                    led.append('entry_levels', ticker=t, levels={}, quota=dq.tag(session, forced,
                                                                               'forced' if forced else 'organic'))
                    for leg, side, price in (('b1', 'BUY', buy), ('x1t', 'SELL', sell)):
                        cid = f"{t}{leg}"
                        led.append('placed', intent={'ticker': t, 'leg': leg, 'side': side, 'order_type': 'LIMIT',
                                                     'quantity': 10, 'client_order_id': cid, 'limit_price': price,
                                                     'purpose': 'entry' if side == 'BUY' else 'exit'})
                        led.append('status', client_order_id=cid, status='FILLED', filled_qty=10, filled_price=price)
            ledger('personal', [('AAA', 'regular', True, 10.0, 11.0), ('BBB', 'regular', True, 10.0, 9.0),
                             ('CCC', 'regular', False, 5.0, 5.5), ('DDD', 'pre', False, 2.0, 2.2)])
            ledger('news_trader', [('ZZZ', 'regular', True, 10.0, 20.0)])
            trips = journal.quota_trips(data, day)
            self.assertEqual(sorted(t['ticker'] for t in trips), ['AAA', 'BBB', 'CCC', 'DDD'])
            card = journal.quota_card(data, day, day)['personal']
            self.assertEqual((card['regular']['forced']['n'], card['regular']['forced']['pnl']), (2, 0.0))
            self.assertEqual((card['regular']['organic']['n'], card['regular']['organic']['pnl']), (1, 5.0))
            self.assertEqual((card['pre']['organic']['n'], card['pre']['organic']['win_pct']), (1, 100.0))
            self.assertEqual(card['days'], [day])


class PreMarketTests(QuotaBase):
    def test_refuses_without_news_allows_with_news(self):
        self.write([row('NEWS', 'pre'), row('NONE', 'pre')])
        self.news['NEWS'] = NEWS
        t = self.cycle('08:00')
        self.assertTrue(self.levels(t, 'NEWS'))
        self.assertFalse(self.levels(t, 'NONE'))
        self.assertTrue(any('no news basis' in r for r in self.refused(t, 'NONE')), self.refused(t, 'NONE'))
        q = self.levels(t, 'NEWS')[0]['quota']
        self.assertEqual((q['session'], q['forced'], q['basis'], q['failed_gates']), ('pre', False, 'news', []))
        self.assertEqual(q['news']['rating'], 'up_lot')

    def test_caps_at_ten_and_never_forces(self):
        names = [f"N{i:02d}" for i in range(12)]
        self.write([row(n, 'pre') for n in names] + [row('NONE', 'pre')])
        self.news.update({n: NEWS for n in names})
        t = self.cycle('08:00')
        self.assertEqual(len(self.levels(t)), 10)
        self.assertTrue(any('pre cap 10 reached' in r for r in self.refused(t, 'N11')), self.refused(t, 'N11'))
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'quota_force'])
        t = self.cycle('09:00')                      # buys expired unfilled give their entries back: never over 10
        self.assertLessEqual(t._quota_count('pre'), 10)
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'quota_force'])

    def test_step1_hard_flags_still_apply(self):
        self.write([row('TOX', 'pre')])
        self.news['TOX'] = NEWS
        self.pre_buy['TOX'] = 'step1 toxicity: hard flags late_filing'
        t = self.cycle('08:00')
        self.assertFalse(self.levels(t, 'TOX'))
        self.assertTrue(any('late_filing' in r for r in self.refused(t, 'TOX')))


class RegularTests(QuotaBase):
    def forced(self, t):
        return [r for r in self.levels(t) if (r.get('quota') or {}).get('forced')]

    def test_forces_when_behind_and_bypasses_the_gates(self):
        """10:00: 2 due, none done. The list's rows fail the score gate (and BAD fails step 1): the two best are bought
        anyway, best score first, at a marketable limit, tagged forced with the gates they failed."""
        self.write([row('LOW1', score=10), row('LOW2', score=20), row('LOW3', score=5)])
        self.pre_buy['LOW2'] = 'step1 toxicity: hard flags late_filing'
        t = self.cycle('10:00')
        forced = self.forced(t)
        self.assertEqual([r['ticker'] for r in forced], ['LOW2', 'LOW1'])
        q = forced[0]['quota']
        self.assertEqual((q['session'], q['forced'], q['basis']), ('regular', True, 'forced'))
        self.assertTrue(any(g.startswith('pre_buy step1') and 'late_filing' in g for g in q['failed_gates']), q)
        self.assertTrue(any(g.startswith('list: day trade score 20 under 30') for g in q['failed_gates']), q)
        self.assertEqual(forced[0]['entry_type'], 'quota_forced')
        self.assertEqual(entry_types(t.ledger.records)['LOW2'], 'quota_forced')
        buys = [r['intent'] for r in t.ledger.records if r['event'] == 'placed' and r['intent']['ticker'] == 'LOW2']
        self.assertEqual([(b['leg'], b['limit_price']) for b in buys], [('b1', 10.03)])     # 0.3 % over the last
        qf = [r for r in t.ledger.records if r['event'] == 'quota_force']
        self.assertEqual([(r['ticker'], r['due'], r['done']) for r in qf], [('LOW2', 2, 0), ('LOW1', 2, 1)])
        self.assertFalse(self.levels(t, 'LOW3'))                         # on schedule: no more
        t = self.cycle('10:05')
        self.assertEqual(len(self.forced(t)), 2)

    def test_on_schedule_nothing_forced(self):
        self.write([row('LOW1', score=10)])
        t = self.cycle('09:50')                                          # nothing due before 10:00
        self.assertFalse(self.levels(t))

    def test_technical_impossibilities_skip(self):
        """A halt and the broker's size limit skip a candidate; the next best is forced."""
        self.write([row('HALT', score=29), row('BIG', score=28), row('OK1', score=10), row('OK2', score=5)])
        self.halted.add('HALT')
        self.too_big.add('BIG')
        t = self.cycle('10:00')
        self.assertEqual([r['ticker'] for r in self.forced(t)], ['OK1', 'OK2'])
        skips = {r['ticker']: r['reason'] for r in t.ledger.records if r['event'] == 'quota_skip'}
        self.assertEqual(skips['HALT'], 'halted')
        self.assertIn('liquidity', skips['BIG'])
        self.assertFalse(self.levels(t, 'HALT') or self.levels(t, 'BIG'))

    def test_virtual_no_bars_cannot_fill(self):
        """Virtual: a candidate without today's bars can't be filled by the virtual broker (and one with bars is
        priced from its last close)."""
        bars = pd.DataFrame([{'Open': 5.0, 'High': 5.1, 'Low': 4.9, 'Close': 5.05, 'Volume': 1000}],
                            index=pd.DatetimeIndex([at('09:55')]).tz_localize('America/New_York'))
        t = Trader('virtual', self.settings(), self.tp, self.broker, self.plan, clock=lambda: at('10:00'),
                   kill=EnvKill(self.tp.kill_file), sleep=lambda s: None,
                   bars_loader=lambda sym: bars if sym == 'HAS' else None)
        self.assertTrue(t._quota_on())
        state = t.ledger.state()
        self.assertEqual(t._quota_impossible('NOB', row('NOB'), {'NOB': 5.0}, set(), state),
                         ("no bars today: the virtual broker can't fill it", None))
        self.assertEqual(t._quota_impossible('HAS', row('HAS'), {}, set(), state), ('', 5.05))

    def test_cash_skips(self):
        self.write([row('OK1', score=10)])
        self.broker = DryRunBroker(100.0)
        t = self.cycle('10:00')
        self.assertFalse(self.levels(t))
        self.assertIn('cash', [r['reason'] for r in t.ledger.records if r['event'] == 'quota_skip'][0])

    def test_no_quote_gainer_skipped_and_gainers_used(self):
        self.write([row('ONE', score=10)])
        self.gainers = [{'Ticker': 'NOQ', 'Price': None}]
        t = self.cycle('10:00')
        self.assertEqual([r['ticker'] for r in self.forced(t)], ['ONE'])
        self.assertEqual([r['reason'] for r in t.ledger.records if r['event'] == 'quota_skip'], ['no quote'])

    def test_organic_entries_count(self):
        """GOOD passes the gates at 09:40 (organic, tagged so); at 10:00 one more is due and forced."""
        self.write([row('GOOD', score=80), row('LOW1', score=10), row('LOW2', score=5)])
        t = self.cycle('09:40')
        lv = self.levels(t, 'GOOD')
        self.assertEqual(len(lv), 1)
        self.assertEqual((lv[0]['quota']['basis'], lv[0]['quota']['forced']), ('organic', False))
        self.assertFalse(self.forced(t))
        t = self.cycle('10:00')
        self.assertEqual([r['ticker'] for r in self.forced(t)], ['LOW1'])
        self.assertFalse(self.levels(t, 'LOW2'))

    def test_target_caps_organic_entries(self):
        self.write([row(f"G{i}", score=80) for i in range(5)])
        t = self.cycle('09:40', personal_quota_regular_target=3, personal_quota_schedule={'10:00': 3})
        self.assertEqual(len(self.levels(t)), 3)
        self.assertTrue(any('regular cap 3 reached' in r for r in self.refused(t, 'G4')))

    def test_one_open_position_at_a_time(self):
        """personal_quota_max_open 1: the forced buy works (or is held): no second forced entry until it is out."""
        self.write([row('LOW1', score=10), row('LOW2', score=5)])
        t = self.cycle('10:00', personal_quota_max_open=1)
        self.assertEqual([r['ticker'] for r in self.forced(t)], ['LOW1'])
        t = self.cycle('10:05', personal_quota_max_open=1)                  # filled now: held, still behind
        self.assertIn('LOW1', t.ledger.state().held())
        self.assertEqual([r['ticker'] for r in self.forced(t)], ['LOW1'])

    def test_forced_time_stop_frees_the_slot(self):
        """personal_quota_forced_time_stop_min 30: a forced position with no progress (never at avg cost + 1R) held 30 min
        is sold through the stop-out path (plan_exit reason quota_time_stop); under 30 min, off (0), or at +1R it stays.
        The slot then takes the next forced entry."""
        self.write([row('LOW1', score=10), row('LOW2', score=5)])
        kw = dict(personal_quota_max_open=1, personal_quota_schedule={'10:00': 2})
        self.cycle('10:00', personal_quota_forced_time_stop_min=30, **kw)
        t = self.cycle('10:05', personal_quota_forced_time_stop_min=30, **kw)       # filled: held
        self.assertIn('LOW1', t.ledger.state().held())

        def exits(t):
            return [r for r in t.ledger.records if r['event'] == 'plan_exit' and r['ticker'] == 'LOW1']
        t = self.cycle('10:20', personal_quota_forced_time_stop_min=30, **kw)       # 15 min held: not yet
        self.assertFalse(exits(t))
        t = self.cycle('10:40', personal_quota_forced_time_stop_min=0, **kw)        # off
        self.assertFalse(exits(t))
        with mock.patch.object(Trader, '_high_since_entry', lambda tr, tk, bars: 11.5):   # traded at +1R: progress
            t = self.cycle('10:40', personal_quota_forced_time_stop_min=30, **kw)
        self.assertFalse(exits(t))
        t = self.cycle('10:40', personal_quota_forced_time_stop_min=30, **kw)
        ex = exits(t)
        self.assertEqual(len(ex), 1)
        self.assertTrue(ex[0]['reason'].startswith('quota_time_stop: held 35 min'), ex[0])
        self.assertEqual(ex[0]['model'], 'quota_forced')
        sells = [r['intent'] for r in t.ledger.records if r['event'] == 'placed' and r['intent']['ticker'] == 'LOW1'
                 and r['intent']['side'] == 'SELL' and r['intent'].get('order_type') == 'LIMIT'
                 and r['time'] >= ex[0]['time']]
        self.assertTrue(sells)
        for when in ('10:45', '10:50'):                                          # sold: the slot takes LOW2
            t = self.cycle(when, personal_quota_forced_time_stop_min=30, **kw)
        self.assertNotIn('LOW1', t.ledger.state().held())
        self.assertEqual([r['ticker'] for r in self.forced(t)], ['LOW1', 'LOW2'])

    def test_forced_time_stop_pure(self):
        s = self.settings(personal_quota_forced_time_stop_min=45)
        self.assertEqual(dq.time_stop_reason(s, 44.9, 10.0, 10.0, 9.7, 10.1), '')        # under the limit
        self.assertTrue(dq.time_stop_reason(s, 45, 10.0, 10.0, 9.7, 10.29).startswith('quota_time_stop'))
        self.assertEqual(dq.time_stop_reason(s, 60, 10.0, 10.0, 9.7, 10.30), '')          # +1R reached
        self.assertTrue(dq.time_stop_reason(s, 60, 10.0, 10.0, None, 10.2))              # no stop: R = 3 %
        self.assertEqual(dq.time_stop_reason(s, 60, 10.0, 10.0, None, 10.3), '')
        self.assertEqual(dq.time_stop_reason(s, None, 10.0, 10.0, 9.7, 9.0), '')          # no fill time
        self.assertEqual(dq.time_stop_reason(self.settings(), 600, 10.0, 10.0, 9.7, 9.0), '')   # default 0: off
        self.assertEqual(TradeSettings().personal_quota_forced_time_stop_min, 0)
        self.assertIn('personal_quota_forced_time_stop_min', catalog.TRADER)

    def test_cancelled_unfilled_gives_the_entry_back(self):
        self.write([row('LOW1', score=10), row('LOW2', score=5)])
        t = self.cycle('10:00', personal_quota_schedule={'10:00': 1})
        self.assertEqual(len(self.forced(t)), 1)
        o = t.ledger.state().open_orders(purpose='entry')[0]
        t._cancel(o, 'test')
        self.assertEqual(t._quota_count('regular'), 0)

    def test_kill_switch_stops_forcing_and_force_until(self):
        self.write([row('LOW1', score=10)])
        t = self.cycle('15:45')                                          # personal_quota_force_until 15:45
        self.assertFalse(self.levels(t))
        EnvKill(self.tp.kill_file).trip('test', at('10:00'), 'manual', None)
        t = self.cycle('10:00')
        self.assertFalse(self.levels(t))


class PostTests(QuotaBase):
    def test_post_is_news_only_no_quota(self):
        names = [f"P{i:02d}" for i in range(12)]
        self.write([row(n, 'post') for n in names] + [row('NONE', 'post'), row('LOW', 'post', score=5)])
        self.news.update({n: NEWS for n in names})
        t = self.cycle('17:00')
        self.assertEqual(len(self.levels(t)), 12)                        # no cap after hours
        self.assertFalse(self.levels(t, 'NONE'))
        self.assertFalse(self.levels(t, 'LOW'))                          # no forcing: the score gate stands
        self.assertTrue(any('no news basis (post' in r for r in self.refused(t, 'NONE')))
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'quota_force'])
        q = self.levels(t, 'P00')[0]['quota']
        self.assertEqual((q['session'], q['forced'], q['basis']), ('post', False, 'news'))


class OtherCoreTests(QuotaBase):
    """The quota on in the settings but the trader is another core: nothing changes."""
    core = 'news_trader'

    def test_other_core_unaffected(self):
        self.write([row('LOW1', score=10), row('GOOD', score=80)])
        t = self.cycle('10:00')
        self.assertEqual([r['ticker'] for r in self.levels(t)], ['GOOD'])
        self.assertNotIn('quota', self.levels(t)[0])
        self.assertFalse([r for r in t.ledger.records if r['event'] in ('quota_force', 'quota_skip')])
        self.write([row('NONE', 'pre')])
        self.tp = TradePaths(Path(self.tmp.name) / 'pre')
        t = self.cycle('08:00')
        self.assertTrue(self.levels(t, 'NONE'))                          # no news basis needed


class MainPaperTests(OtherCoreTests):
    """Production (no OSA_CORE) with the quota setting on: unaffected."""
    core = ''


class PaperModeTests(QuotaBase):
    """The personal core in paper mode (never runs the quota)."""

    def test_paper_unaffected(self):
        self.write([row('LOW1', score=10)])
        t = Trader('paper', self.settings(), self.tp, self.broker, self.plan, clock=lambda: at('10:00'),
                   kill=EnvKill(self.tp.kill_file), sleep=lambda s: None)
        self.assertFalse(t._quota_on())
        t.cycle()
        self.assertFalse(self.levels(t))


if __name__ == '__main__':
    unittest.main()

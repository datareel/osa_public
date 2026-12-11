# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Overnight news trading (broker/night.py, Webull's NIGHT session): the night hours, entries from the news hot
list, the quote-watched stop, the night flatten and the morning carry, learned ineligible tickers, fail-open news
reads, paper only, and the trader manager's night passes. Offline: python3 -m unittest tests.test_night
(python/osa_sip, TZ=America/New_York).
"""

import datetime
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

os.environ.setdefault('TZ', 'America/New_York')

from osa_sip import trader_manager as tm  # noqa: E402
from osa_sip.broker import night, night_hours, planner  # noqa: E402
from osa_sip.broker.base import BrokerError, DryRunBroker  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.settings import TradePaths, TradeSettings  # noqa: E402
from test_broker import EnvKill  # noqa: E402

WED = datetime.date(2026, 10, 21)


def et(day, hh, mm):
    return datetime.datetime.combine(day, datetime.time(hh, mm))


def utc(dt):
    return dt.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class QuoteBroker(DryRunBroker):
    """The dry-run broker with overnight quotes (what Webull's snapshot gives) and refusable symbols."""

    def __init__(self, cash=20000.0):
        super().__init__(cash)
        self.quote = {}
        self.refuse = set()

    def quotes(self, symbols):
        return {s: self.quote[s] for s in symbols if s in self.quote}

    def place(self, orders, combo_id=None):
        if any(o['symbol'] in self.refuse for o in orders):
            raise BrokerError('symbol does not support overnight trading', 417, 'OVERNIGHT_NOT_SUPPORTED')
        if any(o['symbol'] in self.no_night for o in orders):
            raise BrokerError('place: HTTP 417 OPENAPI_OVERNIGHT_CANT_SUPPORT_TICKER not available for overnight',
                              417, 'OPENAPI_OVERNIGHT_CANT_SUPPORT_TICKER')
        self.placed += len(orders)
        return super().place(orders, combo_id)

    no_night = frozenset()
    placed = 0


class TimedBroker(QuoteBroker):
    """QuoteBroker with Webull's trade times (quote_details): quote_age[s] seconds before the pass's clock."""

    def __init__(self):
        super().__init__()
        self.quote_age, self.clock_now = {}, None

    def quote_details(self, symbols):
        now = self.clock_now.timestamp()
        return {s: {'price': self.quote[s], 'time': now - self.quote_age.get(s, 0)} for s in symbols if s in self.quote}


class InstrumentBroker(QuoteBroker):
    """QuoteBroker with Webull's instrument answer (overnight_trading_supported)."""

    def __init__(self, supported=None, fail=False):
        super().__init__()
        self.supported, self.fail, self.asked = dict(supported or {}), fail, []

    def overnight_supported(self, symbols):
        self.asked.append(sorted(symbols))
        if self.fail:
            raise BrokerError('instruments: HTTP 500')
        return {s: self.supported[s] for s in symbols if s in self.supported}


def settings(**over):
    return TradeSettings(**{'news_overnight': True, 'news_max_position_dollars': 4000.0, 'tech_gate': False, **over})


class Night(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = TradePaths(self.data)
        self.broker = QuoteBroker()
        self.settings = settings()
        self.plan = self.data / 'plan.csv'
        os.environ.pop('OSA_CORE_MAIN_DATA', None)

    def tearDown(self):
        self.tmp.cleanup()

    def news(self, symbol='NITE', rating='explode', published=None, subjects=None, item_id='n1', title=None):
        """A hot list item and its by_symbol entry (subjects: the symbols the item is about)."""
        hot = self.data / 'news' / 'hot'
        hot.mkdir(parents=True, exist_ok=True)
        by = self.data / 'news' / 'by_symbol'
        by.mkdir(parents=True, exist_ok=True)
        pub = published or et(WED, 20, 50)
        entry = {'key': f"{item_id}:{symbol}", 'id': item_id, 'symbol': symbol, 'rating': rating,
                 'rating_after': rating, 'published': utc(pub), 'title': title or f"{symbol} wins FDA approval"}
        path = hot / 'hot_list.json'
        doc = json.loads(path.read_text()) if path.exists() else {'items': []}
        doc['items'].insert(0, entry)
        path.write_text(json.dumps(doc))
        item = {'id': item_id, 'time': utc(pub), 'title': entry['title'], 'rating': rating,
                'subjects': [symbol] if subjects is None else subjects}
        (by / f"{symbol}.json").write_text(json.dumps({'items': [item]}))

    def trader(self, when, mode='paper', s=None):
        return night.NightTrader(mode, s or self.settings, self.paths, self.broker, self.plan, clock=lambda: when,
                                 kill=EnvKill(self.paths.mode_kill_file(mode)), sleep=lambda x: None)

    def records_mode(self, when, mode, event=None):
        recs = Ledger(self.paths.night_ledger_file(mode, night.evening_of(when))).records
        return [r for r in recs if event is None or r['event'] == event]

    def records(self, when, event=None):
        recs = self.trader(when).ledger.records
        return [r for r in recs if event is None or r['event'] == event]

    def buys(self, when):
        return [r['intent'] for r in self.records(when, 'placed') if r['intent']['purpose'] == 'entry']

    def fill(self, when):
        """The dry-run broker fills what its prices reach, at the night pass's time."""
        self.broker.update_prices(self.broker.quote, when)

    # ---- hours ----
    def test_night_hours(self):
        sun, thu, fri, sat = (WED + datetime.timedelta(days=d) for d in (-3, 1, 2, 3))
        self.assertTrue(night_hours.in_night(et(sun, 21, 0)))
        self.assertTrue(night_hours.in_night(et(WED, 20, 0)))
        self.assertTrue(night_hours.in_night(et(fri, 3, 59)))       # Thursday's night
        self.assertFalse(night_hours.in_night(et(fri, 20, 30)))     # no Friday night
        self.assertFalse(night_hours.in_night(et(sat, 2, 0)))
        self.assertFalse(night_hours.in_night(et(WED, 19, 59)))
        self.assertFalse(night_hours.in_night(et(WED, 4, 0)))
        self.assertFalse(night_hours.in_night(et(WED, 21, 0), holidays=[str(thu)]))   # the morning is a holiday
        self.assertEqual(night_hours.evening_of(et(thu, 2, 0)), WED)
        self.assertEqual(night_hours.evening_of(et(WED, 9, 0)), WED - datetime.timedelta(days=1))

    def test_sub_dollar_prices_keep_4_decimals(self):
        i = planner.OrderIntent('PENY', 'nb1', 'BUY', 'LIMIT', 100, 'x', limit_price=0.1234, session='NIGHT')
        self.assertEqual((i.to_webull()['limit_price'], i.to_webull()['support_trading_session']), ('0.1234', 'NIGHT'))
        self.assertEqual(planner.OrderIntent('A', 'b1', 'BUY', 'LIMIT', 1, 'y', limit_price=12.3).to_webull()
                         ['limit_price'], '12.30')

    # ---- off, paper only ----
    def test_paper_only_and_off_by_default(self):
        self.news()
        self.broker.quote = {'NITE': 5.0}
        when = et(WED, 21, 0)
        self.assertIn('refused in live', self.trader(when, mode='live').night_cycle())
        self.assertIn('not for virtual', self.trader(when, mode='virtual').night_cycle())
        self.assertIn('off', self.trader(when, s=TradeSettings()).night_cycle())
        self.assertFalse(TradeSettings(news_overnight=True).live_settings().news_overnight)
        self.assertFalse(TradeSettings(news_overnight=True).live_rules().news_overnight)
        self.assertEqual(self.broker.calls, [])

    # ---- live overnight: an option, off ----
    def test_live_night_refused_unless_both_flags(self):
        from osa_sip.broker import settings as S
        self.news()
        self.broker.quote = {'NITE': 5.0}
        when = et(WED, 21, 0)
        for enabled, flag in ((False, False), (True, False), (False, True)):
            with mock.patch('osa_sip.broker.live_switch.level', return_value='on' if enabled else 'off'):
                s = TradeSettings(live_night=flag).live_settings()
                self.assertTrue(S.live_night_refusal(s, 'on' if enabled else 'off'), (enabled, flag))
                self.assertIn('refused in live', self.trader(when, mode='live', s=s).night_cycle())
        self.assertEqual(self.buys(when), [])
        self.assertFalse(TradeSettings().live_night)                             # off by default
        self.assertTrue(S.live_night_refusal(TradeSettings(live_night=True).live_settings(), 'view'))   # view: no orders
        with mock.patch('osa_sip.broker.live_switch.level', return_value='on'):
            s = TradeSettings(live_night=True, tech_gate=False, live_night_size_factor=0.5, live_night_max_positions=1,
                              live_position_dollars=100.0).live_settings()
            self.assertEqual(S.live_night_refusal(s, 'on'), '')
            self.assertTrue(s.news_overnight and s.skip_account_held)
            self.assertEqual((s.news_night_size_factor, s.news_night_max_positions), (0.5, 1))
            self.assertIn('entered NITE', self.trader(when, mode='live', s=s).night_cycle())

    def test_live_night_needs_settled_cash_for_the_buy(self):
        from osa_sip.broker import settings as S
        self.news()
        self.broker.quote = {'NITE': 5.0}
        self.broker.cash = 10.0                                                   # settled cash under the buy
        when = et(WED, 21, 0)
        with mock.patch('osa_sip.broker.live_switch.level', return_value='on'), \
                mock.patch.object(night.NightTrader, '_news_room', return_value=1000.0):
            s = TradeSettings(live_night=True, tech_gate=False, live_position_dollars=100.0).live_settings()   # a ~$45 buy
            self.trader(when, mode='live', s=s).night_cycle()
        self.assertEqual(self.records_mode(when, 'live', 'placed'), [])
        why = [r['reason'] for r in self.records_mode(when, 'live', 'refused')]
        self.assertTrue(any(w.startswith('not enough settled cash for overnight') for w in why), why)

    def test_live_night_exit_and_own_file(self):
        self.assertEqual(TradeSettings(live_night=True, tech_gate=False, live_night_exit='carry').live_settings().news_night_flatten, '03:59')
        self.assertEqual(TradeSettings(live_night=True).live_settings().news_night_flatten, '03:40')
        own = self.data / 'trade_settings_live.json'
        own.write_text(json.dumps({'live_night': True, 'live_night_exit': 'carry'}))
        r = TradeSettings.load(own, own_file=True).live_rules()                 # the live file may set them
        self.assertTrue(r.news_overnight)
        own.write_text(json.dumps({'live_night_exit': 'hold'}))
        with self.assertRaises(Exception):
            TradeSettings.load(own, own_file=True)

    # ---- entries ----
    def test_night_entry(self):
        self.news()
        self.broker.quote = {'NITE': 5.0}
        when = et(WED, 21, 0)
        out = self.trader(when).night_cycle()
        self.assertIn('entered NITE', out)
        b = self.buys(when)
        self.assertEqual(len(b), 1)
        self.assertEqual((b[0]['session'], b[0]['leg'], b[0]['limit_price']), ('NIGHT', 'nb1', 5.05))
        self.assertEqual(b[0]['quantity'], int(4000 * 0.5 / 5.05))            # news position x the night factor
        self.assertTrue(self.paths.night_ledger_file('paper', WED).exists())
        self.assertFalse(self.paths.ledger_file('paper', WED).exists())         # the day ledger never sees it
        entry = self.records(when, 'news_entry')
        self.assertEqual((entry[0]['ticker'], entry[0]['rating'], entry[0]['night']), ('NITE', 'explode', True))
        # the fuel-left shadow fields (shadow only): no night bars in the cache -> None, the buy as before
        self.assertEqual(entry[0]['shadow'], dict.fromkeys(('vwap_ext_gt8', 'full_size_after_peak', 'vwap_ext_pct',
                                                            'burst_age_min', 'min_since_peak', 'pct_under_peak')))
        self.trader(et(WED, 21, 5)).night_cycle()                              # one buy a ticker a night
        self.assertEqual(len(self.buys(when)), 1)

    def test_toxic_stock_is_a_day_trade_only(self):
        """toxicity_day_only: a stock scoring toxicity_threshold+ (here a $0.50 offering name on the candidates list)
        is never bought overnight; off, or a clean stock, buys as before."""
        rep = self.data / 'screeners' / 'sip' / 'reports'
        rep.mkdir(parents=True, exist_ok=True)
        (rep / 'sip_candidates.csv').write_text('Ticker,Close,Market_Cap\nNITE,0.5,20000000\n')
        self.news(title='NITE prices $5M registered direct offering')
        self.broker.quote = {'NITE': 0.5}
        when = et(WED, 21, 0)
        self.trader(when, s=settings(toxicity_day_only=True, toxicity_mode='gate', news_min_price=0.01)).night_cycle()
        ref = [r for r in self.records(when, 'refused') if r['ticker'] == 'NITE']
        self.assertTrue(ref and ref[-1]['reason'].startswith('toxicity 85'), ref)
        self.assertEqual(self.buys(when), [])
        self.trader(when, s=settings(toxicity_day_only=False, news_min_price=0.01)).night_cycle()
        self.assertEqual(len(self.buys(when)), 1)                               # off: bought as before

    def test_technical_gate_needs_the_overnight_list(self):
        """design rule 2026-11-01: no buy on news alone. Overnight there are no bars to check, so the night trader buys
        only what tonight's overnight list confirmed (its internal copy's Tech_Pass); refusals are ledgered."""
        self.news()
        self.news('BAD', item_id='b')
        self.broker.quote = {'NITE': 5.0, 'BAD': 5.0}
        when = et(WED, 21, 0)
        gated = settings(tech_gate=True)
        out = self.trader(when, s=gated).night_cycle()
        self.assertNotIn('entered', out)
        why = {r['ticker']: r['reason'] for r in self.records(when, 'refused')}
        self.assertIn("not confirmed on tonight's overnight list", why['NITE'])
        full = self.data / 'proc' / 'osa_sip' / 'night' / 'sip_daytrade_top10_night_full.csv'
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text('Ticker,Session_Day,Tech_Pass,Tech_Refusal\n'
                        'NITE,2026-10-22,True,\n'
                        'BAD,2026-10-22,False,technical check failed: daily trend bearish\n')
        out = self.trader(et(WED, 21, 5), s=gated).night_cycle()
        self.assertIn('entered NITE', out)
        why = {r['ticker']: r['reason'] for r in self.records(when, 'refused')}
        self.assertEqual(why['BAD'], 'technical check failed: daily trend bearish')

    def test_only_fresh_up_news_about_the_stock(self):
        self.news('OLD', published=et(WED, 19, 0), item_id='a')                # 2 hours old
        self.news('DOWN', rating='dumped', item_id='b')
        self.news('MENT', subjects=[], item_id='c')                           # only mentioned
        self.news('CHEAP', item_id='d')
        self.news('NOQ', item_id='e')
        self.broker.quote = {'OLD': 5.0, 'DOWN': 5.0, 'MENT': 5.0, 'CHEAP': 0.005}
        when = et(WED, 21, 0)
        self.trader(when).night_cycle()
        self.assertEqual(self.buys(when), [])
        refused = {r['ticker']: r['reason'] for r in self.records(when, 'refused')}
        self.assertIn('under news_min_price', refused['CHEAP'])
        self.assertEqual(refused['NOQ'], 'no overnight quote')
        self.assertNotIn('OLD', refused)
        self.assertNotIn('MENT', refused)

    def test_queued_news_counts_from_its_night_refresh(self):
        """News 24x7: an item read on the weekend, published long ago, counts from the queue's 20:00 refresh
        (fresh_at), not from its publication; one still waiting (fresh_at later) does not."""
        self.news('WKND', published=et(WED, 9, 0), item_id='w')              # 12 hours old
        self.news('LATER', published=et(WED, 9, 0), item_id='l')
        path = self.data / 'news' / 'hot' / 'hot_list.json'
        doc = json.loads(path.read_text())
        for e in doc['items']:
            e['fresh_at'] = utc(et(WED, 20, 0)) if e['symbol'] == 'WKND' else utc(et(WED, 23, 0))
        path.write_text(json.dumps(doc))
        self.broker.quote = {'WKND': 5.0, 'LATER': 5.0}
        when = et(WED, 20, 10)
        tr = self.trader(when)
        self.assertEqual([e['symbol'] for e in tr.hot_items()], ['WKND'])

    def test_news_gate_refuses_against_news(self):
        self.news('GATE', item_id='up')
        by = self.data / 'news' / 'by_symbol' / 'GATE.json'
        doc = json.loads(by.read_text())
        doc['items'].append({'id': 'dn', 'time': utc(et(WED, 20, 55)), 'title': 'GATE plunges on fraud probe',
                             'rating': 'dumped', 'subjects': ['GATE']})
        by.write_text(json.dumps(doc))
        self.broker.quote = {'GATE': 5.0}
        when = et(WED, 21, 0)
        self.trader(when).night_cycle()
        self.assertEqual(self.buys(when), [])
        self.assertIn('news gate', self.records(when, 'refused')[0]['reason'])

    def test_bad_news_data_fails_open(self):
        hot = self.data / 'news' / 'hot'
        hot.mkdir(parents=True)
        (hot / 'hot_list.json').write_text(json.dumps({'items': ['junk', {'symbol': 5, 'published': 7},
                                                                  {'symbol': 'X', 'published': None}]}))
        self.broker.quote = {'X': 5.0}
        out = self.trader(et(WED, 21, 0)).night_cycle()
        self.assertIn('no new entries', out)
        (hot / 'hot_list.json').write_text('{not json')
        self.assertIn('no new entries', self.trader(et(WED, 21, 5)).night_cycle())
        (hot / 'hot_list.json').unlink()
        self.news('BAD')
        (self.data / 'news' / 'by_symbol' / 'BAD.json').write_text('[1, 2]')
        self.broker.quote = {'BAD': 5.0}
        self.assertIn('no new entries', self.trader(et(WED, 21, 10)).night_cycle())   # no proof it is the subject

    def test_refused_ticker_is_learned_ineligible(self):
        self.news('NOPE')
        self.broker.quote = {'NOPE': 5.0}
        self.broker.refuse = {'NOPE'}
        when = et(WED, 21, 0)
        self.trader(when).night_cycle()
        t = self.trader(when)
        self.assertIn('NOPE', t.ineligible())
        self.assertEqual(self.records(when, 'reject')[0]['session'], 'night')
        self.broker.refuse = set()
        thu = WED + datetime.timedelta(days=1)                                # the next night: still skipped
        self.news('NOPE', item_id='n2', published=et(thu, 20, 50))
        self.trader(et(thu, 21, 0)).night_cycle()
        self.assertEqual(self.buys(et(thu, 21, 0)), [])
        self.assertIn('ineligible overnight', [r['reason'] for r in self.records(et(thu, 21, 0), 'refused')])
        self.assertFalse(self.paths.mode_kill_file('paper').exists())           # the regular switch untouched

    def test_broker_says_not_overnight(self):
        """Webull's instrument says no overnight session: no order, no news_entry, no reject; left for 4:00."""
        self.broker = InstrumentBroker({'PERI': False, 'NITE': True})
        self.news('PERI', item_id='p1')
        self.news('NITE', item_id='n1')
        self.broker.quote = {'PERI': 8.7, 'NITE': 5.0}
        when = et(WED, 21, 0)
        out = self.trader(when).night_cycle()
        self.assertIn('entered NITE', out)
        self.assertEqual([b['ticker'] for b in self.buys(when)], ['NITE'])
        self.assertEqual([r['ticker'] for r in self.records(when, 'news_entry')], ['NITE'])
        self.assertEqual(self.records(when, 'reject'), [])
        self.assertEqual([(r['ticker'], r['reason']) for r in self.records(when, 'refused')],
                         [('PERI', night.NOT_OVERNIGHT)])
        hot = json.loads((self.data / 'news' / 'hot' / 'hot_list.json').read_text())
        self.assertIn('PERI', [e['symbol'] for e in hot['items']])                 # still queued for 4:00
        cache = json.loads((self.paths.night_dir('paper') / 'overnight_2026-10-21.json').read_text())
        self.assertEqual(cache, {'NITE': True, 'PERI': False})
        self.trader(et(WED, 21, 5)).night_cycle()                                  # asked once an evening
        self.assertEqual(self.broker.asked, [['NITE', 'PERI']])
        self.assertNotIn('PERI', self.trader(when).ineligible())                   # an answer, not a learned refusal

    def test_a_later_yes_clears_a_learned_refusal_and_old_evenings_are_pruned(self):
        self.news('NITE')
        self.broker = InstrumentBroker({'NITE': True})
        self.broker.quote = {'NITE': 5.0}
        nd = self.paths.night_dir('paper')
        nd.mkdir(parents=True)
        (nd / 'ineligible.json').write_text(json.dumps({'NITE': {'time': et(WED, 1, 0).isoformat(), 'why': 'refused'}}))
        for day in ('2026-10-01', '2026-10-06', '2026-10-07', '2026-10-20'):
            (nd / f"overnight_{day}.json").write_text('{}')
        when = et(WED, 21, 0)
        self.assertIn('entered NITE', self.trader(when).night_cycle())
        self.assertNotIn('NITE', self.trader(when).ineligible())
        self.assertEqual(sorted(p.name for p in nd.glob('overnight_*.json')),      # 14 days back from 10-21
                         ['overnight_2026-10-07.json', 'overnight_2026-10-20.json', 'overnight_2026-10-21.json'])

    def test_night_needs_settled_cash_when_set(self):
        self.news('NITE')
        self.broker.quote = {'NITE': 5.0}
        when = et(WED, 21, 0)
        s = settings(night_min_settled_cash=19000.0)            # QuoteBroker: 20,000 settled; the buy ~2,000
        self.trader(when, s=s).night_cycle()
        self.assertEqual(self.buys(when), [])
        self.assertEqual(self.records(when, 'news_entry'), [])
        why = [r['reason'] for r in self.records(when, 'refused')]
        self.assertTrue(why and why[0].startswith('not enough settled cash for overnight'), why)
        self.assertEqual(self.records(when, 'reject'), [])
        hot = json.loads((self.data / 'news' / 'hot' / 'hot_list.json').read_text())
        self.assertIn('NITE', [e['symbol'] for e in hot['items']])               # still queued for 4:00
        self.assertIn('entered NITE', self.trader(et(WED, 21, 5), s=settings(night_min_settled_cash=10000.0)).night_cycle())

    def test_settled_cash_setting_checked(self):
        bad = self.data / 'bad.json'
        bad.write_text(json.dumps({'night_min_settled_cash': -1}))
        with self.assertRaises(Exception):
            TradeSettings.load(bad)
        self.assertEqual(TradeSettings().night_min_settled_cash, 0.0)              # not set by default

    def test_overnight_refusal_is_not_a_reject(self):
        """The broker can't answer, the order is refused OPENAPI_OVERNIGHT_CANT_SUPPORT_TICKER: refused, learned,
        never counted toward the reject trip."""
        self.broker = InstrumentBroker(fail=True)
        self.broker.no_night = {'PERI', 'PERX', 'PERY'}
        s = settings(news_night_reject_trip=2)
        for i, t in enumerate(('PERI', 'PERX', 'PERY')):
            self.news(t, item_id=f"p{i}")
        self.broker.quote = {'PERI': 8.7, 'PERX': 6.0, 'PERY': 7.0}
        when = et(WED, 21, 0)
        self.trader(when, s=s).night_cycle()
        self.assertEqual(self.records(when, 'reject'), [])
        self.assertEqual(sorted(r['ticker'] for r in self.records(when, 'refused')), ['PERI', 'PERX', 'PERY'])
        self.assertFalse(self.trader(when, s=s).news_kill.tripped())               # three of them, no trip
        t = self.trader(when, s=s)
        self.assertEqual(set(t.ineligible()), {'PERI', 'PERX', 'PERY'})
        cache = json.loads((self.paths.night_dir('paper') / 'overnight_2026-10-21.json').read_text())
        self.assertEqual(cache, {'PERI': False, 'PERX': False, 'PERY': False})

    def test_eligible_file_limits_the_tickers(self):
        self.news('NITE')
        self.broker.quote = {'NITE': 5.0}
        self.paths.night_dir('paper').mkdir(parents=True)
        (self.paths.night_dir('paper') / 'eligible.txt').write_text('# overnight list\nAAPL\nTSLA\n')
        self.trader(et(WED, 21, 0)).night_cycle()
        self.assertEqual(self.buys(et(WED, 21, 0)), [])

    def test_news_kill_stops_night_entries(self):
        self.news()
        self.broker.quote = {'NITE': 5.0}
        t = self.trader(et(WED, 21, 0))
        t._trip_news('by hand', 'manual')
        self.assertIn('news kill switch', self.trader(et(WED, 21, 1)).night_cycle())
        self.assertEqual(self.buys(et(WED, 21, 1)), [])

    def test_entry_expires(self):
        self.news()
        self.broker.quote = {'NITE': 5.0}
        self.trader(et(WED, 21, 0)).night_cycle()
        self.broker.quote = {'NITE': 6.0}                                     # ran away: no fill
        self.trader(et(WED, 21, 11)).night_cycle()
        cancels = self.records(et(WED, 21, 11), 'cancel_requested')
        self.assertEqual([c['reason'] for c in cancels], ['night entry expired'])

    # ---- exits ----
    def held(self):
        """NITE bought at 5.05 overnight."""
        self.news()
        self.broker.quote = {'NITE': 5.0}
        self.trader(et(WED, 21, 0)).night_cycle()
        self.fill(et(WED, 21, 1))
        self.trader(et(WED, 21, 1)).night_cycle()
        h = self.trader(et(WED, 21, 1)).ledger.state().held()['NITE']
        self.assertAlmostEqual(h.avg_cost, 5.05)
        return h

    def sells(self, when):
        return [r['intent'] for r in self.records(when, 'placed') if r['intent']['side'] == 'SELL']

    def test_cap_and_stop_need_two_passes(self):
        h = self.held()
        cap = [s for s in self.sells(et(WED, 21, 1)) if s['leg'].startswith('nxt')]
        self.assertEqual((cap[0]['limit_price'], cap[0]['session'], cap[0]['quantity']),
                         (round(5.05 * 1.03, 2), 'NIGHT', h.shares))          # the take-profit: 3 % (no list)
        stop = self.records(et(WED, 21, 1), 'stop_level')[0]['stop_price']
        self.assertEqual(stop, round(5.05 * 0.92, 2))
        self.broker.quote = {'NITE': 4.5}                                     # one print under the stop
        self.trader(et(WED, 21, 5)).night_cycle()
        self.assertFalse([s for s in self.sells(et(WED, 21, 5)) if s['leg'].startswith('nxs')])
        self.broker.quote = {'NITE': 4.55}                                    # still under a minute later
        self.trader(et(WED, 21, 6)).night_cycle()
        sold = [s for s in self.sells(et(WED, 21, 6)) if s['leg'].startswith('nxs')]
        self.assertEqual(len(sold), 1)
        self.assertEqual((sold[0]['session'], sold[0]['order_type']), ('NIGHT', 'LIMIT'))
        self.assertLess(sold[0]['limit_price'], 4.55)

    # ---- fresh night prices (11/1-11/2 paper: Webull's snapshot kept the after-hours price all night) ----
    def timed(self, when):
        self.broker.clock_now = when
        return self.trader(when)

    def test_a_stale_webull_price_is_replaced_by_alpaca_overnight(self):
        self.broker = TimedBroker()
        self.broker.clock_now = et(WED, 21, 0)
        self.held()
        self.broker.quote, self.broker.quote_age = {'NITE': 5.05}, {'NITE': 3 * 3600}     # the 17:00 price
        with mock.patch.object(night.NightTrader, '_alpaca_night', return_value={'NITE': (5.4, 60.0)}) as alp:
            self.timed(et(WED, 21, 5)).night_cycle()
        self.assertEqual(alp.call_args[0], (['NITE'], 'boats'))
        q = [r for r in self.records(et(WED, 21, 5), 'night_quote') if r['time'] >= '2026-10-21T21:05']
        self.assertEqual((q[-1]['price'], q[-1]['source'], q[-1]['age_s']), (5.4, 'alpaca_boats', 60))

    def test_no_fresh_price_no_stop_but_the_flatten_still_sells(self):
        self.broker = TimedBroker()
        self.broker.clock_now = et(WED, 21, 0)
        self.held()
        self.broker.quote, self.broker.quote_age = {'NITE': 4.0}, {'NITE': 3 * 3600}       # under the stop, stale
        with mock.patch.object(night.NightTrader, '_alpaca_night', return_value={}):
            for m in (5, 6, 7):
                self.timed(et(WED, 21, m)).night_cycle()
            self.assertFalse([s for s in self.sells(et(WED, 21, 7)) if s['leg'].startswith('nxs')])  # no stop on it
            self.assertTrue(self.records(et(WED, 21, 7), 'night_quote_stale'))
            self.timed(et(WED + datetime.timedelta(days=1), 3, 40)).night_cycle()
        flat = [s for s in self.sells(et(WED + datetime.timedelta(days=1), 3, 40)) if s['leg'].startswith('nfl')]
        self.assertEqual(len(flat), 1)
        self.assertLess(flat[0]['limit_price'], 4.0)                                      # sold at the stale price

    def test_a_fresh_webull_price_is_used_as_is(self):
        self.broker = TimedBroker()
        self.broker.clock_now = et(WED, 21, 0)
        self.held()
        self.broker.quote, self.broker.quote_age = {'NITE': 5.3}, {'NITE': 120}
        with mock.patch.object(night.NightTrader, '_alpaca_night') as alp:
            self.timed(et(WED, 21, 5)).night_cycle()
        alp.assert_not_called()
        q = self.records(et(WED, 21, 5), 'night_quote')[-1]
        self.assertEqual((q['price'], q['source']), (5.3, 'webull'))

    def test_take_profit_from_the_overnight_list(self):
        full = self.data / 'proc' / 'osa_sip' / 'night' / 'sip_daytrade_top10_night_full.csv'
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text('Ticker,Session_Day,Sell_Target_1\nNITE,2026-10-22,5.31\n')
        self.held()
        cap = [s for s in self.sells(et(WED, 21, 1)) if s['leg'].startswith('nxt')]
        self.assertEqual((cap[0]['limit_price'], cap[0]['session'], cap[0]['order_type']), (5.31, 'NIGHT', 'LIMIT'))
        why = self.records(et(WED, 21, 1), 'night_target')[0]
        self.assertIn('Target 1', why['basis'])

    def test_an_old_list_or_a_target_under_cost_uses_the_pct(self):
        full = self.data / 'proc' / 'osa_sip' / 'night' / 'sip_daytrade_top10_night_full.csv'
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text('Ticker,Session_Day,Sell_Target_1\nNITE,2026-10-21,9.99\n')       # last night's list
        self.settings = settings(night_take_profit_pct=5.0)
        self.held()
        cap = [s for s in self.sells(et(WED, 21, 1)) if s['leg'].startswith('nxt')]
        self.assertEqual(cap[0]['limit_price'], round(5.05 * 1.05, 2))

    def test_alpaca_overnight_prices_and_times(self):
        t = self.trader(et(WED, 21, 0))
        now = et(WED, 21, 0).astimezone(datetime.timezone.utc)
        iso = lambda sec: (now - datetime.timedelta(seconds=sec)).strftime('%Y-%m-%dT%H:%M:%S.123456789Z')  # noqa: E731

        class P:
            def snapshots(self, symbols, feed=None):
                self.feed = feed
                return {'AAA': {'last': 10.0, 'time': iso(120), 'bid': 9.9, 'ask': 10.1, 'quote_time': iso(600)},
                        'BBB': {'last': 20.0, 'time': iso(3600), 'bid': 20.2, 'ask': 20.4, 'quote_time': iso(30)},
                        'CCC': {'last': 30.0, 'time': iso(3600), 'bid': 25.0, 'ask': 35.0, 'quote_time': iso(30)}}
        t._night_provider = P()
        got = t._alpaca_night(['AAA', 'BBB', 'CCC'], 'boats')
        self.assertEqual(t._night_provider.feed, 'boats')
        self.assertEqual(got['AAA'][0], 10.0)                  # the trade is newer than the quote
        self.assertAlmostEqual(got['AAA'][1], 120, delta=1)
        self.assertAlmostEqual(got['BBB'][0], 20.3)            # a fresher quote with a tight spread: its midpoint
        self.assertEqual(got['CCC'][0], 30.0)                  # a 33 % spread is not a price
        self.assertAlmostEqual(got['CCC'][1], 3600, delta=1)

    def test_webull_quote_details_carry_the_trade_time(self):
        from osa_sip.broker.apis import webull as W
        b = W.WebullBroker.__new__(W.WebullBroker)
        import types
        b.quotes_off, b._market = '', types.SimpleNamespace(get_snapshot=None)
        snap = [{'symbol': 'AMZN', 'price': '240.80', 'extend_hour_last_price': '240.80',
                 'extend_hour_last_trade_time': 1793390000000, 'last_trade_time': 1793300000000},
                {'symbol': 'MSFT', 'price': '523.10', 'extend_hour_last_price': '522.00',
                 'extend_hour_last_trade_time': 1793390000000, 'last_trade_time': 1793380000000}]
        with mock.patch.object(W.WebullBroker, '_call', return_value=snap, create=True):
            got = b.quote_details(['AMZN', 'MSFT'])
            self.assertEqual(b.quotes(['AMZN']), {'AMZN': 240.8, 'MSFT': 523.1})
        self.assertEqual(got['AMZN'], {'price': 240.8, 'time': 1793390000.0})   # the extended-hours trade's time
        self.assertEqual(got['MSFT']['time'], 1793380000.0)                       # the regular last trade's time

    def test_quote_back_over_the_stop_resets(self):
        self.held()
        self.broker.quote = {'NITE': 4.5}
        self.trader(et(WED, 21, 5)).night_cycle()
        self.broker.quote = {'NITE': 5.2}
        self.trader(et(WED, 21, 6)).night_cycle()
        self.broker.quote = {'NITE': 4.5}
        self.trader(et(WED, 21, 7)).night_cycle()
        self.assertFalse([s for s in self.sells(et(WED, 21, 7)) if s['leg'].startswith('nxs')])

    def test_stop_trails_the_high(self):
        self.held()
        self.broker.quote = {'NITE': 6.0}                                     # +19%: trail 8% under 6.00
        self.trader(et(WED, 21, 5)).night_cycle()
        levels = [r['stop_price'] for r in self.records(et(WED, 21, 5), 'stop_level')]
        self.assertEqual(levels[-1], round(6.0 * 0.92, 2))
        self.broker.quote = {'NITE': 5.8}
        self.trader(et(WED, 21, 6)).night_cycle()
        self.assertEqual([r['stop_price'] for r in self.records(et(WED, 21, 6), 'stop_level')][-1], levels[-1])

    def test_night_flatten_and_morning_carry(self):
        self.held()
        thu = WED + datetime.timedelta(days=1)
        self.broker.quote = {'NITE': 5.5}
        out = self.trader(et(thu, 3, 40)).night_cycle()
        self.assertIn('flattening NITE', out)
        fl = [s for s in self.sells(et(thu, 3, 40)) if s['leg'].startswith('nfl')]
        self.assertEqual((fl[0]['session'], fl[0]['order_type']), ('NIGHT', 'LIMIT'))
        self.assertTrue(self.broker.calls[-2][0] == 'cancel' or any(c[0] == 'cancel' for c in self.broker.calls))
        # nobody bought it overnight: the 4:00 pass re-prices in the pre-market (session ALL from now)
        self.assertTrue(night_hours.something_open(self.paths, 'paper', et(thu, 4, 5)))
        self.broker.quote = {'NITE': 5.0}
        self.trader(et(thu, 4, 5)).night_cycle()
        replaced = [r for r in self.records(et(thu, 4, 5), 'replaced')]
        self.assertTrue(replaced)
        self.assertLess(replaced[-1]['limit_price'], 5.0)

    def test_night_loss_limit(self):
        self.held()
        self.broker.quote = {'NITE': 4.0}
        out = self.trader(et(WED, 21, 5), s=settings(news_night_max_loss=100.0)).night_cycle()
        self.assertIn('flattening NITE', out)
        self.assertTrue(self.trader(et(WED, 21, 5)).news_kill.tripped())
        self.assertFalse(self.paths.mode_kill_file('paper').exists())

    def test_settings_times_checked(self):
        f = self.data / 's.json'
        f.write_text(json.dumps({'news_night_flatten': '05:00'}))
        with self.assertRaises(Exception):
            TradeSettings.load(f)


class ManagerNight(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['OSAvar'] = os.path.join(self.tmp.name, 'var')

    def tearDown(self):
        os.environ.pop('OSAvar', None)
        self.tmp.cleanup()

    def manager(self, mode='paper', overnight=True, cycles='auto'):
        data = Path(self.tmp.name) / 'data'
        (data / 'trading').mkdir(parents=True, exist_ok=True)
        (data / 'trading' / 'trade_settings_paper.json').write_text(json.dumps({'news_overnight': overnight}))
        root = os.path.join(self.tmp.name, 'mgr', mode)
        files = tm.sipm.Files(root)
        files.create() if hasattr(files, 'create') else os.makedirs(root, exist_ok=True)
        cfg = os.path.join(self.tmp.name, f'cfg_{mode}.json')
        with open(cfg, 'w') as h:
            json.dump({'night_cycles': cycles, 'gate': ''}, h)
        return tm.TraderManager(files, mode, config_path=cfg, repo=self.tmp.name, log_dir=self.tmp.name,
                                data=str(data), launcher=lambda argv, out: None)

    def test_night_slots(self):
        m = self.manager()
        now = et(WED, 21, 0).timestamp() + 3
        due = m.night_due(now)
        self.assertEqual(due[0][:2], ('night', 'night slot 21:00:02'))
        m.done_night_slot = due[0][2]
        m.last['night'] = now
        self.assertEqual(m.night_due(now + 30), [])
        self.assertEqual(m.night_due(et(WED, 21, 5).timestamp() + 3)[0][1], 'night slot 21:05:02')
        self.assertEqual(m.night_due(et(WED, 12, 0).timestamp()), [])                  # day, nothing held
        self.assertEqual(m.night_due(et(WED + datetime.timedelta(days=2), 21, 0).timestamp()), [])  # Friday

    def test_news_wake_starts_a_night_pass(self):
        """The news queue's 20:00 refresh writes news/hot/trader_wake: a night pass at once (once per wake)."""
        m = self.manager()
        now = et(WED, 21, 2).timestamp()
        m.done_night_slot = et(WED, 21, 0).timestamp() + m.config['cycle_offset_sec']
        self.assertEqual(m.night_due(now), [])                               # no wake yet (the first look)
        wake = Path(m.data) / 'news' / 'hot' / 'trader_wake'
        wake.parent.mkdir(parents=True, exist_ok=True)
        wake.write_text('{}')
        os.utime(wake, (now - 5, now - 5))
        self.assertEqual(m.night_due(now)[0][:2], ('night', 'news wake'))
        self.assertEqual(m.night_due(now + 1), [])                           # once
        self.assertEqual(m.night_due(et(WED, 12, 0).timestamp()), [])         # not by day

    def test_off_unless_paper_and_overnight(self):
        now = et(WED, 21, 0).timestamp() + 3
        self.assertEqual(self.manager(overnight=False).night_due(now), [])
        self.assertEqual(self.manager(mode='live').night_due(now), [])                # live: off by default
        self.assertEqual(self.manager(mode='live', cycles=True).night_due(now), [])
        self.assertEqual(self.manager(cycles=False).night_due(now), [])
        self.assertTrue(self.manager(overnight=False, cycles=True).night_due(now))


if __name__ == '__main__':
    unittest.main()


class NightCli(unittest.TestCase):
    """`osa_trader.sh night`: paper only, the node gate, off without news_overnight (no broker call)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv, gate=(True, ''), clock=None):
        import io
        from contextlib import redirect_stdout
        from osa_sip.broker import cli
        broker = QuoteBroker()
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main([*argv, '--data-dir', self.tmp.name], env={}, gate=lambda c, m: gate, broker=broker,
                          clock=clock or (lambda: et(WED, 21, 0)))
        return rc, out.getvalue(), broker

    def test_cli(self):
        rc, out, _ = self.run_cli('night', '--mode', 'live')
        self.assertEqual(rc, 2)
        self.assertIn('night --mode live refused', out)
        rc, out, _ = self.run_cli('night', '--mode', 'paper', gate=(False, 'standby'))
        self.assertEqual(rc, 3)
        rc, out, broker = self.run_cli('night', '--mode', 'paper')
        self.assertEqual((rc, out.strip()), (0, 'night: off (news_overnight)'))
        self.assertEqual(broker.calls, [])
        (Path(self.tmp.name) / 'trading').mkdir(exist_ok=True)
        (Path(self.tmp.name) / 'trading' / 'trade_settings_paper.json').write_text(json.dumps({'news_overnight': True}))
        rc, out, _ = self.run_cli('night', '--mode', 'paper', clock=lambda: et(WED, 12, 0))
        self.assertIn('outside the overnight session', out)
        rc, out, _ = self.run_cli('night', '--mode', 'paper')
        self.assertEqual(rc, 0)
        self.assertIn('night (NIGHT): no new entries', out)

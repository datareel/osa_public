# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The instant check of hot items (check.py) and the manager's check -> wake path."""

import datetime
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import HERE, temp_data

sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_sip'))

from osa_news import check as C  # noqa: E402
from osa_news import hot as H  # noqa: E402
from osa_news import items as I  # noqa: E402
from osa_news.store import Store  # noqa: E402

NOW = datetime.datetime.now(datetime.timezone.utc)


class FakeFacts:
    def __init__(self, facts):
        self.facts = facts

    def get(self, s):
        return dict(self.facts.get(s, {}))


def entry(symbol, rating, minutes=5):
    return {'key': f"x:{symbol}", 'id': 'x', 'symbol': symbol, 'rating': rating, 'title': f"{symbol} news",
            'published': I.iso(NOW - datetime.timedelta(minutes=minutes))}


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.d = temp_data()

    def checker(self, facts, quote=None, **settings):
        q = (lambda s, t: quote) if quote is not None else (lambda s, t: {})
        return C.Checker(self.d, settings, facts=FakeFacts(facts), quote=q)

    def test_confirm_and_upgrade(self):
        facts = {'SQZ': {'price': 10.0, 'change': 0.2, 'atr': 1.0, 'avg_volume': 1e6, 'float_shares': 8e6,
                         'short_float': 0.3, 'sma20_pct': 0.1, 'sma50_pct': 0.2, 'rsi': 70}}
        quote = {'last': 10.0, 'vwap': 9.5, 'volume': 3e6}
        r = self.checker(facts, quote).check(entry('SQZ', 'up_lot'))
        self.assertEqual(r['verdict'], 'upgrade')               # VWAP +1, volume +1, low float +1, short +1
        self.assertEqual(r['rating_after'], 'explode')
        self.assertEqual(r['points'], 4)
        self.assertEqual(r['quote']['vwap'], 9.5)

    def test_downgrade_extended_and_offering(self):
        Store(os.path.join(self.d, 'news')).add([I.make_item(
            'sec', '424B5 Runco Inc', NOW - datetime.timedelta(days=10), ['RUN'], kind='filing', tags=['Offering'])])
        facts = {'RUN': {'price': 20.0, 'change': 1.0, 'atr': 1.0, 'rsi': 92, 'runway_months': 3}}
        r = self.checker(facts, {'last': 20.0, 'vwap': 21.0, 'volume': 1}).check(entry('RUN', 'explode'))
        self.assertEqual(r['verdict'], 'downgrade')
        self.assertEqual(r['rating_after'], 'up_lot')
        text = ' | '.join(r['reasons'])
        for part in ('RSI 92', 'ATRs', 'cash runway 3.0', 'recent offering', 'under VWAP'):
            self.assertIn(part, text)

    def test_quote_failure_uses_lookups(self):
        def broken(s, t):
            raise RuntimeError('no quote')
        r = C.Checker(self.d, {}, facts=FakeFacts({}), quote=broken).check(entry('ZZZ', 'up_lot'))
        self.assertEqual((r['verdict'], r['rating_after']), ('confirm', 'up_lot'))
        self.assertIn('no quote', r['quote']['error'])

    def test_fam_fundamentals(self):
        folder = os.path.join(self.d, 'proc', 'osa_fam', 'fundamentals')
        os.makedirs(folder)
        with open(os.path.join(folder, 'BIO.json'), 'w') as h:
            json.dump({'row': {'Cash_Runway_Months': 2.5, 'Float_Shares': 5e6}}, h)
        self.assertEqual(C.fam_fundamentals(self.d, 'bio'), {'runway_months': 2.5, 'float_shares': 5e6})

    def test_apply_and_tradeable(self):
        h = H.HotList(self.d, facts=FakeFacts({}), clock=lambda: NOW)
        it = I.make_item('finviz', 'Acme (ACME) to be acquired for $9 per share in cash', NOW - datetime.timedelta(minutes=2),
                         ['ACME'], fetched=NOW)
        e = h.add([it])[0]
        self.assertFalse(C.tradeable(e))
        r = self.checker({}).check(e)
        out = C.apply(self.d, e['key'], r)
        self.assertTrue(C.tradeable(out))
        self.assertEqual(H.read_hot(self.d)[0]['check']['verdict'], 'confirm')
        with open(os.path.join(H.hot_dir(self.d), 'events.jsonl')) as f:
            ev = [json.loads(line) for line in f]
        self.assertEqual([x['event'] for x in ev], ['hot', 'checked'])
        self.assertGreaterEqual(ev[1]['checked_sec'], 120)


class ManagerWakeTest(unittest.TestCase):
    def test_hot_item_checked_then_wakes(self):
        import test_manager as T
        from osa_sip import manager as sipm
        it = I.make_item('m', 'Hotco (HOTCO) to be acquired by Bigco for $30 per share in cash',
                         datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=3), ['HOTCO'])
        a = T.FakeApi('m', 'market_wide', items={'_market': [it]})
        case = T.ManagerTest('test_fast_and_slow_windows')
        m = case.make([a], now=T.FRI)
        m.config['check_quote'] = False
        sip = sipm.Files(os.path.join(case.data, 'var', 'osa_sip_manager'))
        sip.create()
        lock = sipm.take_lock(sip.lock)                       # a running SIP manager
        self.addCleanup(lock.close)
        m.tick(T.FRI)
        self.assertEqual(H.read_hot(case.data)[0]['check']['verdict'], 'confirm')
        with open(os.path.join(H.hot_dir(case.data), 'trader_wake')) as f:
            self.assertIn('HOTCO', json.load(f)['why'])
        cmds = [sipm.read_json(os.path.join(sip.control, n)) for n in os.listdir(sip.control)]
        self.assertEqual(cmds[0]['cmd'], 'run')
        self.assertIn('news hot', cmds[0]['why'])


if __name__ == '__main__':
    unittest.main()

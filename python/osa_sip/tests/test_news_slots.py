# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
News slots (broker/news_slots.py, design rule 2026-11-01, paper only): a regular pick the full book refuses takes one of
news_slots extra positions when its news is up, its volume is building (the last window over the usual for that
time of day) and its price is under news_slot_max_price; the ledger books it ('slot_entry') and marks its orders
slot news; live has none. Offline: python3 -m unittest tests.test_news_slots (python/osa_sip).
"""

import dataclasses
import datetime
import os
import sys
import time
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
os.environ['TZ'] = 'America/New_York'
time.tzset()

from osa_sip.broker import news_slots as NS  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from test_broker import DAY, Harness, at, plan_row, v1_settings  # noqa: E402

ET = ZoneInfo('America/New_York')


def bars(day, hh, mm, base=1000.0, now_vol=20000.0, days=20, window=5):
    """5 minute bars: `base` shares in the window before hh:mm on each of the last `days` weekdays, now_vol today."""
    out = []
    d = day - datetime.timedelta(days=1)
    n = 0
    while n < days:
        if d.weekday() < 5:
            t = datetime.datetime.combine(d, datetime.time(hh, mm), ET) - datetime.timedelta(minutes=window)
            out.append((t, base))
            out.append((t - datetime.timedelta(minutes=30), base * 3))       # outside the window: ignored
            n += 1
        d -= datetime.timedelta(days=1)
    t = datetime.datetime.combine(day, datetime.time(hh, mm), ET) - datetime.timedelta(minutes=window)
    out.append((t, now_vol))
    return sorted(out)


class RulesTest(unittest.TestCase):
    def test_volume_ratio_same_minutes_of_day(self):
        now = datetime.datetime.combine(DAY, datetime.time(9, 40), ET)
        ratio, cur, base = NS.volume_ratio(bars(DAY, 9, 40), now)
        self.assertEqual((cur, base), (20000.0, 1000.0))
        self.assertEqual(ratio, 10.0)                                   # 20,000 / the 2,000 share floor
        ratio, _, _ = NS.volume_ratio(bars(DAY, 9, 40, base=5000.0), now)
        self.assertEqual(ratio, 4.0)
        self.assertEqual(NS.volume_ratio([], now)[0], 0.0)

    def test_qualifies(self):
        s = TradeSettings()
        now = datetime.datetime.combine(DAY, datetime.time(9, 40), ET)
        b = bars(DAY, 9, 40)
        ok, info = NS.qualifies({'News_Rating': 'up_lot'}, 4.0, s, b, now, 'alpaca_sip')
        self.assertTrue(ok)
        self.assertEqual((info['ratio'], info['news'], info['source']), (10.0, 'News_Rating up_lot', 'alpaca_sip'))
        self.assertIn('no up news, and float None', NS.qualifies({}, 4.0, s, b, now)[1])
        ok, info = NS.qualifies({'Float_Shares': 8e6}, 4.0, s, b, now)          # a pure surge: cheap, low float
        self.assertTrue(ok)
        self.assertEqual((info['slot'], info['news']), ('surge', ''))
        self.assertIn('not under 5 for a surge', NS.qualifies({'Float_Shares': 8e6}, 6.0, s, b, now)[1])
        self.assertIn('for a surge', NS.qualifies({'Float_Shares': 30e6}, 4.0, s, b, now)[1])
        self.assertIn('not under 20', NS.qualifies({'News_Hot_Rating': 'explode'}, 25.0, s, b, now)[1])
        b75 = bars(DAY, 9, 40, now_vol=15000.0)                          # 7.5x: enough for a low float only
        self.assertIn('under 10x', NS.qualifies({'News_Rating': 'up_lot', 'Float_Shares': 50e6}, 4.0, s, b75, now)[1])
        self.assertTrue(NS.qualifies({'News_Rating': 'up_lot', 'Float_Shares': 8e6}, 4.0, s, b75, now)[0])
        self.assertTrue(NS.qualifies({'News_Rating': 'up_lot', 'Float_Shares': 8e6}, 4.0, s, b, now)[0])
        self.assertIn('under 5x', NS.qualifies({'News_Rating': 'up_lot'}, 4.0, s, bars(DAY, 9, 40, base=5000.0),
                                               now)[1])

    def test_holidays_are_not_baseline_days(self):
        """Labor Day 2026-09-07: no session, so not a baseline day (osa_hold.market_days), even with bars."""
        day = datetime.date(2026, 9, 10)
        now = datetime.datetime.combine(day, datetime.time(9, 40), ET)
        b = bars(day, 9, 40, base=1000.0, days=3)                       # 9/9, 9/8, 9/4 (9/7 is skipped below)
        hol = datetime.datetime.combine(datetime.date(2026, 9, 7), datetime.time(9, 35), ET)
        _, _, base = NS.volume_ratio(b + [(hol, 999999.0)], now, days=3)
        self.assertEqual(base, 1000.0)

    def test_baseline_cached_per_day_only_today_fetched(self):
        import tempfile
        from pathlib import Path
        now = datetime.datetime.combine(DAY, datetime.time(9, 40), ET)
        calls = []

        def fake(ticker, start, end, period):
            calls.append('baseline' if end is not None else 'today')
            return (bars(DAY, 9, 40)[:-1] if end is not None else bars(DAY, 9, 40)[-1:]), 'alpaca_sip'
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(NS, '_fetch', side_effect=fake):
            b1, src = NS.fetch_bars('RUN', now, tmp)
            b2, _ = NS.fetch_bars('RUN', now, tmp)
            self.assertTrue((Path(tmp) / 'var' / 'osa_sip' / 'cache' / 'slot_bars' / str(DAY) / 'RUN.json').exists())
        self.assertEqual(calls, ['baseline', 'today', 'today'])            # the baseline once a day
        self.assertEqual(len(b1), len(b2))
        self.assertEqual(NS.volume_ratio(b2, now)[0], 10.0)

    def test_cache_keeps_two_days(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'var' / 'osa_sip' / 'cache' / 'slot_bars'
            for d in ('2026-10-17', '2026-10-18', '2026-10-19', '2026-10-20'):
                (root / d).mkdir(parents=True)
                (root / d / 'X.json').write_text('{}')
            NS.prune_cache(tmp, DAY)                                      # DAY = 2026-10-21
            self.assertEqual(sorted(p.name for p in root.iterdir()), ['2026-10-19', '2026-10-20'])

    def test_live_has_none(self):
        self.assertEqual(TradeSettings().news_slots, 2)
        self.assertEqual(TradeSettings().live_settings().news_slots, 0)
        self.assertEqual(TradeSettings(news_slots=4).live_rules().news_slots, 0)


class TraderSlotTest(unittest.TestCase):
    """The book is full (max_open_positions 0): only a news slot can take the pick."""

    def setUp(self):
        self.h = Harness(settings=v1_settings(max_open_positions=0, news_slots=2, news_book=False))
        self.addCleanup(self.h.close)
        self.fetch = mock.patch.object(NS, 'fetch_bars', side_effect=lambda t, now, d=None: (bars(DAY, 9, 40), 'alpaca_sip'))
        self.fetched = self.fetch.start()
        self.addCleanup(self.fetch.stop)

    def records(self, event):
        return [r for r in self.h.trader(at(9, 41)).ledger.records if r['event'] == event]

    def test_a_confirmed_surge_takes_a_news_slot(self):
        out = self.h.cycle(at(9, 40), News_Rating='up_lot', Intraday_Last=4.0, Buy_Start=3.9, Add_Price=3.8,
                           Stop_Exit=3.7, Sell_Target_1=4.2, Sell_Target_2=4.4, Reference_Price=4.0, Close=4.0)
        self.assertIn('entered RUN', out)
        slot = self.records('slot_entry')
        self.assertEqual([(r['ticker'], r['slot'], r['ratio']) for r in slot], [('RUN', 'news', 10.0)])
        self.assertEqual(self.h.trader(at(9, 42)).slot_kinds(), {'RUN': 'news'})
        placed = self.records('placed')
        self.assertTrue(placed)
        self.assertTrue(all(r.get('slot') == 'news' for r in placed))

    def test_without_news_or_volume_the_full_book_refuses(self):
        self.h.cycle(at(9, 40), Intraday_Last=4.0, Buy_Start=3.9, Stop_Exit=3.7, Reference_Price=4.0, Close=4.0)
        refused = self.records('refused')
        self.assertIn('positions already open', refused[-1]['reason'])
        self.assertIn('news slot: no up news', refused[-1]['reason'])
        self.fetched.side_effect = lambda t, now, d=None: (bars(DAY, 9, 40, base=5000.0), 'yahoo')
        self.h.cycle(at(9, 40), News_Rating='up_lot', Intraday_Last=4.0, Buy_Start=3.9, Stop_Exit=3.7,
                     Reference_Price=4.0, Close=4.0)
        self.assertIn('volume 4.0x the usual, under 5x (yahoo)', self.records('refused')[-1]['reason'])
        self.assertEqual(self.records('slot_entry'), [])

    def test_slots_run_out(self):
        self.h.settings = dataclasses.replace(self.h.settings, news_slots=1)
        row = dict(News_Rating='up_lot', Intraday_Last=4.0, Buy_Start=3.9, Add_Price=3.8, Stop_Exit=3.7,
                   Sell_Target_1=4.2, Sell_Target_2=4.4, Reference_Price=4.0, Close=4.0)
        self.h.write([plan_row(**row), plan_row(Ticker='TWO', **row)])
        self.h.trader(at(9, 40)).cycle()
        self.assertEqual([r['ticker'] for r in self.records('slot_entry')], ['RUN'])
        self.assertIn('all 1 in use (RUN)', [r for r in self.records('refused') if r['ticker'] == 'TWO'][-1]['reason'])

    def test_a_cheap_low_float_surge_without_news(self):
        out = self.h.cycle(at(9, 40), Float_Shares=6e6, Intraday_Last=4.0, Buy_Start=3.9, Add_Price=3.8,
                           Stop_Exit=3.7, Sell_Target_1=4.2, Sell_Target_2=4.4, Reference_Price=4.0, Close=4.0)
        self.assertIn('entered RUN', out)
        self.assertEqual([r['slot'] for r in self.records('slot_entry')], ['surge'])
        self.assertTrue(all(r.get('slot') == 'surge' for r in self.records('placed')))

    def test_own_exposure_room(self):
        """personal: "own room": a pick the regular book refuses for its exposure too gets the slot's own room
        (news_slots x max_position_dollars), and the regular book stops counting the slot tickers."""
        self.h.settings = dataclasses.replace(self.h.settings, max_open_positions=5, max_total_exposure=1.0)
        out = self.h.cycle(at(9, 40), News_Rating='up_lot', Intraday_Last=4.0, Buy_Start=3.9, Add_Price=3.8,
                           Stop_Exit=3.7, Sell_Target_1=4.2, Sell_Target_2=4.4, Reference_Price=4.0, Close=4.0)
        self.assertIn('entered RUN', out)
        self.assertEqual([r['slot'] for r in self.records('slot_entry')], ['news'])

    def test_lookups_per_cycle_are_capped(self):
        rows = [plan_row(Ticker=f"T{i}", Float_Shares=6e6, Intraday_Last=4.0, Buy_Start=3.9, Stop_Exit=3.7,
                         Reference_Price=4.0, Close=4.0) for i in range(NS.LOOKUPS_PER_CYCLE + 2)]
        self.h.settings = dataclasses.replace(self.h.settings, news_slots=20)
        self.fetched.side_effect = lambda t, now, d=None: (bars(DAY, 9, 40, base=5000.0), 'alpaca_sip')   # 4x: no
        self.h.write(rows)
        self.h.trader(at(9, 40)).cycle()
        self.assertEqual(self.fetched.call_count, NS.LOOKUPS_PER_CYCLE)
        last = [r for r in self.records('refused') if r['ticker'] == f"T{NS.LOOKUPS_PER_CYCLE + 1}"][-1]
        self.assertIn('volume lookups used', last['reason'])

    def test_no_slots_no_bars(self):
        self.h.settings = dataclasses.replace(self.h.settings, news_slots=0)
        self.h.cycle(at(9, 40), News_Rating='up_lot', Intraday_Last=4.0, Buy_Start=3.9, Stop_Exit=3.7)
        self.fetched.assert_not_called()
        self.assertNotIn('news slot', self.records('refused')[-1]['reason'])


if __name__ == '__main__':
    unittest.main()

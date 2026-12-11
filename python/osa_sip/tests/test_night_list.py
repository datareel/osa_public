# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP overnight list (osa_sip/night_list.py), its manager job (manager.NightListJob) and the night session
score (session_scores 'night'). Offline: python3 -m unittest tests.test_night_list
"""

import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_sip import manager as mgr  # noqa: E402
from osa_sip import night_list as nl  # noqa: E402
from osa_sip import session_scores  # noqa: E402
from osa_sip.config import Paths, Settings  # noqa: E402

for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)

ET = 'America/New_York'
SUN = datetime.date(2026, 11, 1)           # a Sunday evening: its night leads into Monday 11/2
FRI = datetime.date(2026, 10, 30)


def et(day, hh, mm):
    return pd.Timestamp(datetime.datetime.combine(day, datetime.time(hh, mm)), tz=ET).to_pydatetime()


def ah_bars(day, close, ah):
    """A day's 15:55 regular bar at `close` and after-hours 5 minute bars ending at `ah`."""
    reg = pd.DataFrame({'Open': [close], 'High': [close], 'Low': [close], 'Close': [close], 'Volume': [5000]},
                       index=pd.DatetimeIndex([pd.Timestamp(f'{day} 15:55', tz=ET)]))
    idx = pd.date_range(f'{day} 16:00', periods=48, freq='5min', tz=ET)
    path = [close + (ah - close) * i / 47 for i in range(48)]
    post = pd.DataFrame({'Open': path, 'High': [p * 1.01 for p in path], 'Low': [p * 0.99 for p in path],
                         'Close': path, 'Volume': [800] * 48}, index=idx)
    df = pd.concat([reg, post])
    df.attrs['source'] = 'alpaca_sip'
    return df


NOGATE = Settings(tech_gate=False)        # the ranking / level tests; the gate has its own (test_gate_*)


def daily_frame(rising=True, days=90):
    """Daily bars: a choppy uptrend (RSI under 85, trend not bearish), or a steady slide."""
    import math
    idx = pd.bdate_range(end='2026-10-30', periods=days)
    close = [(5 + 0.02 * i + 0.25 * math.sin(i / 2)) if rising else (9 - 0.04 * i) for i in range(days)]
    return pd.DataFrame({'Open': close, 'High': [c * 1.03 for c in close], 'Low': [c * 0.97 for c in close],
                         'Close': close, 'Volume': [1_000_000] * days}, index=idx)


class Provider:
    def __init__(self, frames):
        self.frames, self.asked = frames, []

    def history_many(self, symbols, period=None, interval='1d', prepost=False, **kw):
        self.asked.append(sorted(symbols))
        frames = getattr(self, 'daily', None) if interval == '1d' else None
        frames = self.frames if frames is None else frames
        return {s: frames[s] for s in symbols if s in frames}


def hot_item(symbol, rating, published, run_prob=None, fresh_at=None):
    e = {'symbol': symbol, 'rating': rating, 'rating_after': rating, 'published': published,
         'title': f"{symbol} news", 'price': 5.0}
    if run_prob is not None:
        e['run_prob'] = run_prob
    if fresh_at:
        e['fresh_at'] = fresh_at
    return e


class NightListTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = Paths(Path(self.tmp.name))
        self.paths.create()
        hot = self.paths.root / 'news' / 'hot'
        hot.mkdir(parents=True)
        items = [hot_item('AAA', 'up_lot', '2026-11-01T23:00:00Z', run_prob=0.4),
                 hot_item('BBB', 'explode', '2026-11-01T23:30:00Z'),
                 hot_item('CCC', 'explode', '2026-11-01T22:00:00Z', run_prob=0.7),
                 hot_item('NOPE', 'explode', '2026-11-01T22:00:00Z', run_prob=0.9),     # no overnight session
                 hot_item('DOWN', 'down_lot', '2026-11-01T22:00:00Z'),
                 hot_item('OLD', 'explode', '2026-10-29T22:00:00Z'),                    # stale
                 hot_item('LATER', 'explode', '2026-11-01T22:00:00Z', fresh_at='2026-11-02T09:00:00Z')]
        (hot / 'hot_list.json').write_text(json.dumps({'items': items}))
        self.provider = Provider({t: ah_bars(FRI, 5.0, ah) for t, ah in
                                  (('AAA', 5.5), ('BBB', 5.2), ('CCC', 5.0), ('NOPE', 6.0))})
        self.asked = []

    def tearDown(self):
        self.tmp.cleanup()

    def broker(self, argv):
        """`osa_trader.sh overnight` as the night list calls it."""
        self.asked.append(argv)
        quote = argv[argv.index('--quote') + 1].split(',')
        sup = {t: t != 'NOPE' for t in quote}
        return 'log line\n' + json.dumps({'supported': sup, 'quotes': {'AAA': 5.6, 'BBB': 5.0, 'CCC': 5.4}})

    def test_window_and_days(self):
        self.assertTrue(nl.in_night(et(SUN, 21, 0)))
        self.assertTrue(nl.in_night(et(SUN + datetime.timedelta(days=1), 3, 0)))    # Monday 3 AM: Sunday's night
        self.assertFalse(nl.in_night(et(FRI, 21, 0)))                               # no Friday night session
        self.assertFalse(nl.in_night(et(SUN, 19, 59)))
        self.assertEqual(nl.session_day(et(SUN, 21, 0)), datetime.date(2026, 11, 2))
        self.assertEqual(nl.session_day(et(datetime.date(2026, 11, 5), 21, 0)), datetime.date(2026, 11, 6))

    def test_candidates(self):
        got = nl.hot_candidates(self.paths.root, et(SUN, 21, 0))
        self.assertEqual(sorted(got), ['AAA', 'BBB', 'CCC', 'NOPE'])

    def test_list_keeps_overnight_stocks_ranked(self):
        rows = nl.build(self.paths, NOGATE, self.provider, et(SUN, 21, 0), Path('/repo'), runner=self.broker)
        self.assertEqual([r['Ticker'] for r in rows], ['CCC', 'AAA', 'BBB'])     # run_prob, then rating, then move
        self.assertIn('--mode', self.asked[0])
        self.assertEqual(self.asked[0][self.asked[0].index('--mode') + 1], 'paper')
        a = rows[1]
        self.assertAlmostEqual(a['AH_Last'], 5.5)
        self.assertAlmostEqual(a['Night_Move'], 5.6 / 5.5 - 1)
        self.assertEqual((a['Reference_Price'], a['Reference_Source']), (5.6, 'overnight quote'))
        self.assertLess(a['Buy_Start'], 5.6)
        self.assertLess(a['Stop_Exit'], a['Buy_Start'])
        self.assertGreater(a['Sell_Target_1'], a['Buy_Start'])
        self.assertEqual({r['Session_Day'] for r in rows}, {'2026-11-02'})
        self.assertEqual({r['Bars_Source'] for r in rows}, {'alpaca_sip'})
        self.assertEqual(rows[0]['Night_Score'], round(60 * 0.7 + 25 + nl.move_pts(5.4 / 5.0 - 1), 1))

    def test_gate_refuses_without_technical_confirmation(self):
        """design rule 2026-11-01: news puts a stock on the map, the technicals must justify it. A slide on the daily
        chart is refused whatever its news; a choppy uptrend that holds its 8 PM close is listed."""
        self.provider.daily = {'AAA': daily_frame(), 'BBB': daily_frame(), 'CCC': daily_frame(rising=False)}
        with self.assertLogs('osa_sip', level='INFO') as logs:
            rows = nl.build(self.paths, Settings(), self.provider, et(SUN, 21, 0), Path('/repo'), runner=self.broker)
        got = {r['Ticker']: r for r in rows}
        self.assertIn('AAA', got)
        self.assertNotIn('CCC', got)
        self.assertTrue(any('CCC refused: technical check failed' in x and 'trend=fail' in x for x in logs.output))
        self.assertTrue(got['AAA']['Tech_Pass'])
        self.assertIn('daily trend', got['AAA']['Tech_Reasons'])
        self.assertNotIn('news', got['AAA']['Tech_Reasons'].lower())
        self.assertEqual(got['AAA']['Night_Score'], got['AAA']['News_Points'] + got['AAA']['Tech_Points'])

    def test_gate_insufficient_data(self):
        self.provider.daily = {}
        with self.assertLogs('osa_sip', level='INFO') as logs:
            rows = nl.build(self.paths, Settings(tech_max_rsi=101, tech_max_adr=99, tech_min_data=4), self.provider,
                            et(SUN, 21, 0), Path('/repo'), runner=self.broker)
        self.assertEqual(rows, [])
        self.assertTrue(any('insufficient technical data' in x for x in logs.output), logs.output)

    def test_unknown_support_is_left_out(self):
        rows = nl.build(self.paths, NOGATE, self.provider, et(SUN, 21, 0), Path('/repo'), runner=lambda a: 'no json')
        self.assertEqual(rows, [])

    def test_write_outputs(self):
        when = et(SUN, 21, 0)
        self.assertEqual(nl.run(self.paths, NOGATE, self.provider, when, Path('/repo'), runner=self.broker), 0)
        nl.run(self.paths, NOGATE, self.provider, et(SUN, 21, 30), Path('/repo'), runner=self.broker)
        csv = pd.read_csv(self.paths.reports / 'sip_daytrade_top10_night.csv')
        self.assertEqual(list(csv['Ticker']), ['CCC', 'AAA', 'BBB'])
        page = (self.paths.reports / 'sip_daytrade_night.inc.html').read_text()
        self.assertTrue(page.startswith('<!-- osa-sip-run phase=night epoch='))
        self.assertIn('Overnight top 3', page)
        self.assertNotIn(str(self.paths.root), page)                                  # no file paths on the page
        self.assertTrue((self.paths.charts / 'sip_daytrade_summary_night.png').stat().st_size > 1000)
        self.assertEqual(len(list(self.paths.archive.glob('sip_daytrade_top10_night_*.csv'))), 2)
        old = nl.history_file(self.paths, SUN - datetime.timedelta(days=31))
        keep = nl.history_file(self.paths, SUN - datetime.timedelta(days=29))
        old.write_text('{}\n'); keep.write_text('{}\n')
        nl.run(self.paths, NOGATE, self.provider, et(SUN, 22, 0), Path('/repo'), runner=self.broker)
        self.assertFalse(old.exists())                                                 # older than 30 days: pruned
        self.assertTrue(keep.exists())
        hist = nl.load_history(self.paths, SUN)[:2]
        self.assertEqual(len(hist), 2)
        self.assertEqual(hist[0]['quotes']['AAA'], {'q': 5.6, 'base': 5.5})

    def test_outside_the_night_writes_nothing(self):
        self.assertEqual(nl.run(self.paths, NOGATE, self.provider, et(FRI, 21, 0), Path('/repo'),
                                runner=self.broker), 1)
        self.assertFalse((self.paths.reports / 'sip_daytrade_top10_night.csv').exists())


class NightListJobTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.started = []

    def tearDown(self):
        self.tmp.cleanup()

    def job(self):
        cfg = dict(mgr.DEFAULT_CONFIG)
        return mgr.NightListJob(cfg, '/repo', self.tmp.name, self.tmp.name, runner=lambda argv: self.started.append(argv))

    def test_cadence_wake_and_window(self):
        j = self.job()
        night = et(SUN, 21, 0).timestamp()
        self.assertEqual(j.tick(et(FRI, 21, 0).timestamp()), '')                       # no Friday night
        self.assertEqual(j.tick(et(SUN, 19, 0).timestamp()), '')
        self.assertEqual(j.tick(night), 'cadence')
        self.assertEqual(self.started, [['/repo/automate/osa_sip_night_list.sh']])
        j.proc = None
        self.assertEqual(j.tick(night + 600), '')                                      # 10 minutes later: not yet
        wake = Path(self.tmp.name) / 'news' / 'hot'
        wake.mkdir(parents=True)
        (wake / 'trader_wake').write_text('x')
        os.utime(wake / 'trader_wake', (night + 700, night + 700))
        self.assertEqual(j.tick(night + 800), 'news wake')
        j.proc = None
        self.assertEqual(j.tick(night + 30 * 60 + 800), 'cadence')
        self.assertEqual(j.tick(et(SUN, 21, 0).timestamp(), active_day=lambda d: False), '')   # a holiday morning

    def test_no_pass_starts_after_0350(self):
        j = self.job()
        mon = SUN + datetime.timedelta(days=1)
        self.assertEqual(j.tick(et(mon, 3, 49).timestamp()), 'cadence')
        j.proc, j.last = None, 0
        self.assertEqual(j.tick(et(mon, 3, 51).timestamp()), '')                       # the 04:00 SIP run is next
        wake = Path(self.tmp.name) / 'news' / 'hot'
        wake.mkdir(parents=True)
        (wake / 'trader_wake').write_text('x')
        self.assertEqual(j.tick(et(mon, 3, 55).timestamp()), '')                       # nor a news wake

    def test_off(self):
        cfg = dict(mgr.DEFAULT_CONFIG, night_list_enabled=False)
        j = mgr.NightListJob(cfg, '/repo', self.tmp.name, self.tmp.name, runner=lambda argv: self.started.append(argv))
        self.assertEqual(j.tick(et(SUN, 21, 0).timestamp()), '')


class NightLadderTest(unittest.TestCase):
    """The overnight chart draws each pick's stop, buy and Target 1 on its bar (its own price scale)."""

    def test_ladder_levels_and_right_text(self):
        from osa_sip import charts
        from matplotlib.figure import Figure
        rows = [{'Ticker': 'AAA', 'DT_Rank': 1, 'Buy_Start': 10.0, 'Stop_Exit': 9.5, 'Sell_Target_1': 10.4,
                 'Night_Last': 10.1, 'Session_Move': 0.01, 'Session_Day': '2026-11-02'},
                {'Ticker': 'BBB', 'DT_Rank': 2, 'Buy_Start': 20.0}]                 # no stop: no ladder
        with tempfile.TemporaryDirectory() as d:
            p = nl.chart(rows, [], Path(d) / 'night.png', datetime.datetime(2026, 11, 2, 1, 0))
            self.assertTrue(p and p.stat().st_size > 1000)
        ax = Figure().add_subplot(111)
        self.assertTrue(charts._night_ladder(ax, {'Stop_Exit': 9.5, 'Buy_Start': 10.0, 'Sell_Target_1': 10.4,
                                                  'Night_Last': 10.1}, 0, 1200, 1680, 0.1, 40, 'Sideways'))
        labels = sorted(t.get_text().replace('\n', ' ') for t in ax.texts)
        self.assertEqual(labels, ['T1 10.40', 'buy 10.00', 'stop 9.50'])
        # the labels are at least sep apart and inside the bar, the ticks at the true prices in price order
        xs = sorted(t.get_position()[0] for t in ax.texts)
        self.assertTrue(all(b - a >= 40 - 1e-9 for a, b in zip(xs, xs[1:])))
        self.assertLessEqual(xs[-1], 1680)
        self.assertFalse(charts._night_ladder(Figure().add_subplot(111), {'Buy_Start': 10.0}, 0, 1200, 1680,
                                              0.1, 40, 'Sideways'))
        # the right-edge text carries the stop (chart() builds it from the list row)
        seen = {}
        orig = charts.session_timeline
        charts.session_timeline = lambda out, *a, **k: seen.setdefault('rows', out)
        try:
            nl.chart(rows, [], Path('/nonexistent.png'), datetime.datetime(2026, 11, 2, 1, 0))
        finally:
            charts.session_timeline = orig
        self.assertEqual(seen['rows'][0]['Entry_State'], '10.00 > 10.40, stop 9.50')


class ChartClickMapTest(unittest.TestCase):
    """The click map beside a session chart's internal twin points at the PNG's own pixels: each overnight level's
    x is its coloured tick, and the price scale gives the level back within a tick."""

    def test_overnight_levels_land_on_their_ticks(self):
        from PIL import Image
        from osa_sip import charts
        rows = [{'Ticker': t, 'DT_Rank': i + 1, 'Buy_Start': b, 'Stop_Exit': s, 'Sell_Target_1': t1, 'Night_Last': last,
                 'Session_Move': 0.0, 'Session_Day': '2026-11-02'}
                for i, (t, b, s, t1, last) in enumerate((('AAA', 10.0, 9.5, 10.4, 10.1), ('BBB', 521.34, 513.52, 523.95, 522.9),
                                                         ('CCC', 0.81, 0.77, 0.86, 0.79)))]
        hexrgb = lambda h: tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))
        colour = {'stop': hexrgb(charts.COLOR_CHASE), 'buy': hexrgb(charts.COLOR_ENTRY_WIN), 'T1': hexrgb(charts.COLOR_PEAK_WIN)}
        with tempfile.TemporaryDirectory() as d:
            png = Path(d) / 'screeners/sip/reports/charts/sip_daytrade_summary_night.png'
            nl.chart(rows, [], png, datetime.datetime(2026, 11, 2, 1, 0))
            m = json.loads((Path(d) / 'var/internal/screeners/sip/reports/charts/sip_daytrade_summary_night.json').read_text())
            im = Image.open(png).convert('RGB')
            self.assertEqual((m['width'], m['height']), im.size)
            self.assertEqual(sorted(r['ticker'] for r in m['rows']), ['AAA', 'BBB', 'CCC'])
            for r in m['rows']:
                yc = (r['y0'] + r['y1']) / 2
                sc = r['scale']
                for lv in r['levels']:
                    got = im.getpixel((round(lv['x']), round(yc)))
                    self.assertLess(max(abs(a - b) for a, b in zip(got, colour[lv['name']])), 40, (r['ticker'], lv))
                    back = sc['p0'] + (lv['x'] - sc['x0']) / (sc['x1'] - sc['x0']) * (sc['p1'] - sc['p0'])
                    self.assertAlmostEqual(back, lv['price'], delta=0.01 if lv['price'] >= 1 else 0.0001)
            self.assertFalse((png.parent / 'sip_daytrade_summary_night.json').exists())     # never beside the public PNG


class NightScoreTest(unittest.TestCase):
    """The night's list is replayed on the next morning's pre-market bars."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = Paths(Path(self.tmp.name))
        self.paths.create()
        mon = datetime.date(2026, 11, 2)
        pick = dict(DT_Rank=1, Session_Day=mon.isoformat(), Ticker='NIGHTW', Day_Trade_Score=60, Reference_Price=10.0,
                    Buy_Start=9.95, Add_Price=9.80, Stop_Exit=9.60, Sell_Target_1=10.20, Sell_Target_2=10.40,
                    Sell_Target_3=10.60, Sell_Target_4=10.80)
        pd.DataFrame([pick]).to_csv(self.paths.archive / 'sip_daytrade_top10_night_20261101_210000.csv', index=False)
        idx = pd.date_range('2026-11-02 04:00', periods=66, freq='5min', tz=ET)
        pts = [(10.0, 10.0, 10.0, 10.0)] * 10 + [(10.0, 10.0, 9.78, 9.85), (9.85, 10.9, 9.82, 10.85)] + \
            [(10.85, 10.85, 10.85, 10.85)] * 54
        self.bars = pd.DataFrame(pts, columns=['Open', 'High', 'Low', 'Close'], index=idx).assign(Volume=1000.0)
        self.mon = mon

    def tearDown(self):
        self.tmp.cleanup()

    def test_combined_leaves_the_night_out(self):
        night = {'phase': 'night', 'trades': [{'Entered': True, 'Net_Pct': 0.05, 'Targets_Hit': 1}], 'picks': 1,
                 'status': 'live'}
        day = {p: {'phase': p, 'trades': [{'Entered': True, 'Net_Pct': -0.01, 'Targets_Hit': 0}], 'picks': 1,
                   'status': 'final', 'final': True} for p in ('pre', 'regular', 'post')}
        c = session_scores.combined({'night': night, **day})
        self.assertEqual((c['picks'], c['taken'], c['status']), (3, 3, 'final'))      # final without the night
        self.assertEqual(c, session_scores.combined(day))

    def test_night_scored_on_the_pre_market(self):
        class P:
            def history_day(s, symbol, day, interval='5m'):
                return self.bars
        live = session_scores.replay_session(self.paths, P(), self.mon, 'night',
                                             datetime.datetime(2026, 11, 2, 6, 0))
        self.assertEqual(live['status'], 'live')
        final = session_scores.replay_session(self.paths, P(), self.mon, 'night',
                                              datetime.datetime(2026, 11, 2, 9, 40))
        self.assertEqual((final['status'], final['label'], final['list_time'], final['picks']),
                         ('final', 'Overnight', '21:00', 1))
        self.assertTrue(final['trades'][0]['Entered'])
        self.assertGreater(final['trades'][0]['Net_Pct'], 0)
        waiting = session_scores.replay_session(self.paths, P(), self.mon, 'night',
                                                datetime.datetime(2026, 11, 1, 19, 0))
        self.assertEqual(waiting['status'], 'waiting')


if __name__ == '__main__':
    unittest.main()

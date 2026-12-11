# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Session scores: pre-market / day / after-hours replays, freezing, combined score and history."""

import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_sip import session_scores  # noqa: E402
from osa_sip.config import Paths  # noqa: E402

# Offline: the tests never reach a live data feed, the broker or the website with the user's own keys
for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)

DAY = datetime.date(2026, 10, 16)   # a Friday


def _bars(day, start, points):
    """5 minute bars from `start` (HH:MM) of a list of (open, high, low, close)."""
    idx = pd.date_range(f'{day} {start}', periods=len(points), freq='5min', tz='America/New_York')
    return pd.DataFrame(points, columns=['Open', 'High', 'Low', 'Close'], index=idx).assign(Volume=1000.0)


def _day_bars(day, pre, regular, post):
    return pd.concat([_bars(day, '04:00', pre), _bars(day, '09:30', regular), _bars(day, '16:00', post)])


def _pick(ticker, rank=1, day=DAY):
    return dict(DT_Rank=rank, Session_Day=day.isoformat(), Ticker=ticker, Day_Trade_Score=70, Collapse_Risk='Low',
                Reference_Price=10.0, Buy_Start=9.95, Add_Price=9.80, Stop_Exit=9.60, Sell_Target_1=10.20,
                Sell_Target_2=10.40, Sell_Target_3=10.60, Sell_Target_4=10.80)


FLAT = (10.0, 10.0, 10.0, 10.0)
WIN = [(10.0, 10.0, 9.78, 9.85), (9.85, 10.9, 9.82, 10.85)]      # fills both legs, then every target
LOSS = [(10.0, 10.0, 9.90, 9.92), (9.92, 9.95, 9.50, 9.55)]      # fills one leg, then the stop


class Provider:
    def __init__(self, bars):
        self.bars = bars
        self.calls = []

    def history_day(self, symbol, day, interval='5m'):
        self.calls.append(symbol)
        from osa_sip.marketdata import DataError
        if symbol not in self.bars:
            raise DataError('no bars')
        return self.bars[symbol]


class SessionScoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = Paths(Path(self.tmp.name))
        self.paths.create()
        history = self.paths.archive / 'history'
        history.mkdir(parents=True, exist_ok=True)
        # pre-market list at 5:00 (moved to history by later runs), a later 8:00 one that is not used,
        # the blended pre-open list at 9:25 and the after-hours list at 16:00
        pd.DataFrame([_pick('PREW')]).to_csv(history / 'sip_daytrade_top10_pre_20261016_050000.csv', index=False)
        pd.DataFrame([_pick('LATE')]).to_csv(history / 'sip_daytrade_top10_pre_20261016_080000.csv', index=False)
        pd.DataFrame([_pick('DAYW', 1), _pick('DAYL', 2)]).to_csv(
            history / 'sip_daytrade_top10_20261016_092500.csv', index=False)
        pd.DataFrame([_pick('POSTL')]).to_csv(self.paths.archive / 'sip_daytrade_top10_post_20261016_160000.csv',
                                              index=False)
        flat_pre = [FLAT] * 66               # 4:00-9:30
        flat_day = [FLAT] * 78               # 9:30-16:00
        flat_post = [FLAT] * 48              # 16:00-20:00
        # PREW wins at 6:00 (after its 5:00 list); DAYW wins / DAYL stops in the day; POSTL stops after hours
        self.provider = Provider({
            'PREW': _day_bars(DAY, flat_pre[:24] + WIN + flat_pre[26:], flat_day, flat_post),
            'DAYW': _day_bars(DAY, flat_pre, WIN + flat_day[2:], flat_post),
            'DAYL': _day_bars(DAY, flat_pre, LOSS + flat_day[2:], flat_post),
            'POSTL': _day_bars(DAY, flat_pre, flat_day, flat_post[:10] + LOSS + flat_post[12:]),
        })

    def tearDown(self):
        self.tmp.cleanup()

    def at(self, hh, mm):
        return datetime.datetime.combine(DAY, datetime.time(hh, mm))

    def test_pre_market_live_then_frozen(self):
        store = session_scores.update(self.paths, self.provider, self.at(8, 12), days=[DAY])
        rec = store['days'][DAY.isoformat()]
        pre = rec['sessions']['pre']
        self.assertEqual(pre['status'], 'live')
        self.assertEqual(pre['list_time'], '05:00')          # the first pre-market list, not the 8:00 one
        self.assertEqual([t['Ticker'] for t in pre['trades']], ['PREW'])
        self.assertEqual(pre['taken'], 1)
        self.assertEqual(pre['wins'], 1)
        self.assertEqual(pre['score'], 100.0)
        self.assertEqual(rec['sessions']['regular']['status'], 'waiting')
        self.assertEqual(rec['combined']['status'], 'live')

    def test_whole_day_final_and_combined(self):
        from osa_sip.pipeline import run_session_scores
        store, report = run_session_scores(self.paths, self.provider, self.at(20, 12), days=[DAY])
        rec = store['days'][DAY.isoformat()]
        s = rec['sessions']
        self.assertTrue(all(s[p]['status'] == 'final' for p in ('pre', 'regular', 'post')))
        self.assertEqual((s['regular']['picks'], s['regular']['taken'], s['regular']['wins']), (2, 2, 1))
        self.assertEqual((s['post']['taken'], s['post']['wins']), (1, 0))
        self.assertIsNotNone(s['post']['score'])
        self.assertLess(s['post']['score'], s['pre']['score'])
        c = rec['combined']
        self.assertEqual(c['status'], 'final')
        self.assertEqual((c['picks'], c['taken'], c['wins']), (4, 4, 2))
        self.assertEqual(c['win_rate'], 0.5)
        data = json.loads((self.paths.validation / session_scores.SCORES_JSON).read_text())
        self.assertIn(DAY.isoformat(), data['days'])
        self.assertEqual(data['averages']['day']['days'], 1)
        page = (self.paths.validation / 'sip_session_scores.inc.html').read_text()
        for text in ('Pre-market', 'After-hours', 'Combined', 'Final', 'Last 1 trading day'):
            self.assertIn(text, page)
        self.assertNotIn('.csv', page)                 # no file names on the public page
        self.assertTrue(report.exists())

    def test_final_session_is_frozen(self):
        session_scores.update(self.paths, self.provider, self.at(10, 12), days=[DAY])
        store = session_scores.load(self.paths)  # update() does not write: write it like the pipeline does
        self.assertEqual(store, {'days': {}})
        from osa_sip.pipeline import run_session_scores
        run_session_scores(self.paths, self.provider, self.at(10, 12), days=[DAY])
        before = session_scores.load(self.paths)['days'][DAY.isoformat()]['sessions']['pre']
        self.assertEqual(before['status'], 'final')
        # the bars change afterwards (a data revision): a final session is not recomputed
        self.provider.bars['PREW'] = _day_bars(DAY, [FLAT] * 24 + LOSS + [FLAT] * 40, [FLAT] * 78, [FLAT] * 48)
        self.provider.calls.clear()
        run_session_scores(self.paths, self.provider, self.at(11, 12), days=[DAY])
        after = session_scores.load(self.paths)['days'][DAY.isoformat()]['sessions']['pre']
        self.assertEqual(after['score'], before['score'])
        self.assertNotIn('PREW', self.provider.calls)

    def test_live_ignores_bars_not_closed(self):
        # at 9:37 the 9:30 bar has closed but the 9:35 one has not: DAYW has filled but not hit targets
        store = session_scores.update(self.paths, self.provider, self.at(9, 37), days=[DAY])
        day = store['days'][DAY.isoformat()]['sessions']['regular']
        self.assertEqual(day['status'], 'live')
        w = next(t for t in day['trades'] if t['Ticker'] == 'DAYW')
        self.assertTrue(w['Entered'])
        self.assertEqual(w['Targets_Hit'], 0)
        self.assertIn('open, marked at the last price', w['Why'])

    def test_holiday_not_kept_and_history_pruned(self):
        holiday = datetime.date(2026, 10, 15)
        store = session_scores.update(self.paths, self.provider, self.at(20, 12), days=[holiday, DAY])
        self.assertNotIn(holiday.isoformat(), store['days'])
        self.assertIn(DAY.isoformat(), store['days'])
        store['days'].update({f'2026-09-{d:02d}': {'day': f'2026-09-{d:02d}', 'sessions': {}, 'combined': {}}
                              for d in range(1, 31)})
        (self.paths.validation / session_scores.SCORES_JSON).write_text(json.dumps(store))
        store = session_scores.update(self.paths, self.provider, self.at(20, 15), days=[DAY])
        self.assertEqual(len(store['days']), session_scores.HISTORY_DAYS)
        self.assertEqual(max(store['days']), DAY.isoformat())

    def test_cli(self):
        from osa_sip import cli
        rc = cli.main(['--data-dir', self.tmp.name, '--session-scores', DAY.isoformat(),
                       '--log-level', 'ERROR'], provider=self.provider)
        self.assertEqual(rc, cli.EXIT_OK)
        self.assertTrue((self.paths.validation / session_scores.SCORES_JSON).exists())

    def test_trading_days_skip_weekends(self):
        days = session_scores.trading_days(datetime.datetime(2026, 10, 19, 6, 0), 3)   # a Monday
        self.assertEqual(days, [datetime.date(2026, 10, 15), datetime.date(2026, 10, 16), datetime.date(2026, 10, 19)])


if __name__ == '__main__':
    os.environ.setdefault('TZ', 'America/New_York')
    unittest.main()

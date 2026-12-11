# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP Day Trade Validation (osa_sip/validation_app.py, osa_validation_app.py): python3 -m unittest tests.test_validation_app
The window tests need an X display (DISPLAY, e.g. a headless mutter); they are skipped without one. The scorer is
never run: the tests check its command line.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import validation_app as V  # noqa: E402

TODAY = V.today()
PICK_HEAD = ('DT_Rank,Session_Day,Ticker,Day_Trade_Score,Collapse_Risk,Outcome,Net_Pct,Net_Dollars,Average_Entry,'
             'Exit_Reason,Targets_Hit,Max_Up_Pct,Max_Down_Pct,Why,Entered,Trader_Result,Trader_Net,Trader_Session\n')
TRADER_HEAD = 'Day,Ticker,Session,Entry,Exit_Mode,Result,Net,Net_Pct,Shares,Cost,Avg_Buy,Avg_Sell,Exits\n'


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class ValBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        val = self.data / 'screeners/sip/validation'
        write(val / 'sip_validation_2026-11-19.csv', PICK_HEAD +
              '1,2026-11-19,AAA,84.1,Moderate,Win,0.0948,87.25,0.9205,target,2,0.5535,-0.0709,"hit 2, then out",True,'
              'Win,120.5,Day\n'
              '2,2026-11-19,BBB,73.5,Low,Loss (stopped),-0.264,-177.6,0.6741,stopped at 0.50,0,0.202,-0.752,stopped,'
              'True,,,\n'
              '3,2026-11-19,CCC,60,Low,No entry,,0,,,0,,,never dipped,False,,,\n')
        write(val / 'sip_validation_2026-11-19_trader.csv', TRADER_HEAD +
              '2026-11-19,AAA,Day,full,runner,Win,120.5,0.05,1000,2410,2.41,2.53,"t1, t2"\n')
        write(val / 'sip_validation_2026-11-20.csv', PICK_HEAD +
              '1,2026-11-20,DDD,70,Low,Loss,-0.01,-10,1.0,eod,0,0.01,-0.02,closed,True,,,\n')
        write(val / 'sip_validation_2026-11-20_short.csv', PICK_HEAD +
              '1,2026-11-20,SHRT,70,Low,Win,0.03,30,1.0,cover,1,0.04,-0.01,covered,True,,,\n')
        write(val / 'sip_validation_latest.csv', PICK_HEAD)          # not a day: left out
        write(val / 'sip_session_scores.json', json.dumps({'days': {TODAY: {
            'updated': f'{TODAY} 11:12',
            'sessions': {'pre': {'status': 'final', 'trades': [
                {'Rank': 1, 'Ticker': 'EEE', 'Outcome': 'Win', 'Net_Pct': 0.021, 'Net_Dollars': 890.0,
                 'Targets_Hit': 2, 'Why': 'hit 2 of 4'}]},
                'regular': {'status': 'live', 'trades': [
                    {'Rank': 1, 'Ticker': 'FFF', 'Outcome': 'Loss', 'Net_Pct': None, 'Net_Dollars': -5.0,
                     'Targets_Hit': 0, 'Why': 'closed down'}]},
                'post': {'status': 'waiting', 'trades': []}},
            'combined': {'picks': 2, 'taken': 2, 'wins': 1, 'net_dollars': 885.0}}}}))

    def tearDown(self):
        self.tmp.cleanup()


class StateTests(ValBase):
    def test_days_and_sums(self):
        st = V.state_for(self.data)
        self.assertEqual(st.sorted_days(), ['2026-11-19', '2026-11-20'])
        d = st.days['2026-11-19']
        self.assertEqual((len(d.picks), d.taken, d.wins, d.trader_trades, d.trader_wins), (3, 2, 1, 1, 1))
        self.assertAlmostEqual(d.model_net, 87.25 - 177.6)
        self.assertEqual(d.picks[0]['Why'], 'hit 2, then out')
        self.assertFalse(st.load())                       # nothing changed: nothing re-read

    def test_short_side_reads_its_own_files_and_no_live_scores(self):
        st = V.state_for(self.data, side='short')
        self.assertEqual(st.sorted_days(), ['2026-11-20'])
        self.assertEqual(st.days['2026-11-20'].picks[0]['Ticker'], 'SHRT')
        self.assertIsNone(st.today())

    def test_removed_day_drops_out(self):
        st = V.state_for(self.data)
        (self.data / 'screeners/sip/validation/sip_validation_2026-11-20.csv').unlink()
        self.assertTrue(st.load())
        self.assertEqual(st.sorted_days(), ['2026-11-19'])


class DumpTests(ValBase):
    def test_today_live(self):
        text = V.dump(V.state_for(self.data))
        self.assertIn(f'Today, live ({TODAY}): +$885.00', text)
        self.assertIn('Pre-market final, Day live', text)
        self.assertIn('Validated 2026-11-20: -$10.00', text)          # no day shown: the newest validated day
        self.assertIn('SIP trader 2026-11-20: no trades', text)
        self.assertIn('All validated days (2): -$100.35', text)
        self.assertIn('3 taken, 1 won (33%)', text)
        self.assertIn('SIP trader +$120.50', text)
        self.assertIn('== Picks (2)', text)
        self.assertIn('Pre-market\t1\tEEE\t-\t-\tWin\t+2.1%\t+$890.00\t-\t\t2\t-\t-\t\t\thit 2 of 4', text)
        self.assertIn('Day (live)\t1\tFFF\t-\t-\tLoss\t-\t-$5.00', text)
        self.assertIn('== SIP trader round trips (validated days) (0)', text)
        chart = text.split('== Net by day (3)\n')[1].splitlines()
        self.assertEqual(chart[1:4], ['11-19\t-90.35\t120.50', '11-20\t-10.00\t-', 'today\t885.00\t-'])

    def test_a_validated_day(self):
        text = V.dump(V.state_for(self.data), '2026-11-19')
        self.assertIn('Validated 2026-11-19: -$90.35', text)
        self.assertIn('2 taken of 3 picks, 1 won', text)
        self.assertIn('win rate 50%', text)
        self.assertIn('SIP trader 2026-11-19: +$120.50', text)
        self.assertIn('Day\t1\tAAA\t84.1\tModerate\tWin\t+9.5%\t+$87.25\t0.9205\ttarget\t2\t+55.4%\t-7.1%\tWin\t'
                      '+$120.50',
                      text)
        self.assertIn('\t2\tBBB\t73.5\tLow\tLoss (stopped)\t-26.4%\t-$177.60', text)
        self.assertIn('\t3\tCCC\t60\tLow\tNo entry\t-\t$0.00\t\t\t0\t-\t-\t\t-\tnever dipped', text)
        self.assertIn('== SIP trader round trips (1)', text)
        self.assertIn('AAA\tDay\tfull\trunner\tWin\t+$120.50\t+5.0%\t1000\t$2,410.00\t2.41\t2.53\tt1, t2', text)

    def test_unknown_day_is_today(self):
        self.assertIn('shown: today (live)', V.dump(V.state_for(self.data), '2026-01-01'))

    def test_empty_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = V.dump(V.state_for(tmp))
            self.assertIn('Today, live: not scored yet', text)
            self.assertIn('All validated days (0): $0.00', text)

    def test_read_only(self):
        before = {p: p.stat().st_mtime for p in self.data.rglob('*') if p.is_file()}
        V.dump(V.state_for(self.data), '2026-11-19')
        self.assertEqual(before, {p: p.stat().st_mtime for p in self.data.rglob('*') if p.is_file()})

    def test_main_version_and_dump(self):
        import osa_validation_app
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(osa_validation_app.main(['--version']), 0)
        self.assertIn('version', out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(osa_validation_app.main(['--data', str(self.data), '--day', '2026-11-19', '--dump']), 0)
        self.assertIn('== Picks (3)', out.getvalue())


@unittest.skipUnless(os.environ.get('DISPLAY'), 'needs an X display (a headless mutter)')
class WindowTests(ValBase):
    def test_smoke(self):
        self.assertEqual(V.smoke(self.data), 0)

    def test_day_picker_and_tables(self):
        app = V.App(self.data)
        try:
            app.update()
            self.assertEqual(app.wm_title(), 'OSA SIP Day Trade Validation')
            self.assertEqual(list(app.day_box.cget('values')), ['Today (live)', '2026-11-20', '2026-11-19'])
            self.assertEqual(app.book.tab(0, 'text'), 'Picks (2)')
            app.day_box.current(2)
            app.pick_day()
            self.assertEqual(app.shown, '2026-11-19')
            self.assertEqual(app.book.tab(0, 'text'), 'Picks (3)')
            self.assertEqual(app.book.tab(1, 'text'), 'SIP trader round trips (1)')
            self.assertEqual(len(app.trader.tree.get_children()), 1)
        finally:
            app.destroy()

    def test_score_now_runs_the_dev_scorer(self):
        app = V.App(self.data, osa_home=str(HERE.parents[2]))
        try:
            app.update()
            with mock.patch.object(app.runner, 'run') as run:
                app.score_now()
            self.assertEqual(run.call_args[0][0], [str(HERE.parents[2] / 'automate/osa_sip_session_scores.sh')])
            app._scored(0, '', '')
            self.assertIn("today's picks below are the fresh ones", app.note.cget('text'))
        finally:
            app.destroy()

    def test_score_now_missing_scorer(self):
        app = V.App(self.data, osa_home=str(self.data))
        try:
            app.update()
            with mock.patch.object(V.messagebox, 'showerror') as err, mock.patch.object(app.runner, 'run') as run:
                app.score_now()
            err.assert_called_once()
            run.assert_not_called()
        finally:
            app.destroy()


if __name__ == '__main__':
    unittest.main()

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP Confidence Model (osa_sip/confidence_app.py, osa_confidence_app.py): python3 -m unittest tests.test_confidence_app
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

from osa_sip import confidence_app as C  # noqa: E402

TODAY = C.today()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


CONF = {
    'confidence': {'score': 61.25, 'label': 'Medium', 'basis': '12 wins in 20 trades', 'provisional': False},
    'overall': {'picks': 25, 'taken': 20, 'wins': 12, 'win_rate': 0.6, 'avg_win': 0.08, 'avg_loss': -0.05,
                'expectancy': 0.028, 'avg_dollars': 31.5},
    'calibration': [{'band': '0-40', 'picks': 5, 'taken': 4, 'wins': 1, 'win_rate': 0.25, 'avg_win': 0.1,
                     'avg_loss': -0.06, 'expectancy': -0.02, 'avg_dollars': -12.0},
                    {'band': '70+', 'picks': 9, 'taken': 8, 'wins': 6, 'win_rate': 0.75, 'avg_win': 0.09,
                     'avg_loss': -0.04, 'expectancy': 0.0575, 'avg_dollars': 88.0}],
    'patterns': {'warning': [{'group': 'no warning', 'picks': 3, 'taken': 3, 'wins': 2, 'win_rate': 0.6667,
                              'avg_win': 0.05, 'avg_loss': -0.03, 'expectancy': None, 'avg_dollars': None}],
                 'collapse_risk': [{'group': 'Low', 'picks': 4, 'taken': 3, 'wins': 1, 'win_rate': 0.3333,
                                    'avg_win': 0.05, 'avg_loss': -0.03, 'expectancy': -0.01, 'avg_dollars': -4}]},
    'plans': ['Lean on the pre-market list.', 7],
    'days': 6, 'first_day': '2026-11-10', 'last_day': '2026-11-20', 'records': 25,
}


def session(status, picks, taken, wins, score, net, trades=()):
    return {'status': status, 'list_time': '09:30', 'updated': f'{TODAY} 11:12', 'picks': picks, 'taken': taken,
            'wins': wins, 'win_rate': wins / taken if taken else None, 'avg_result': 0.012 if taken else None,
            'net_dollars': net, 'score': score, 'trades': list(trades)}


SCORES_TEXT = json.dumps({
    'updated': f'{TODAY} 11:12:00',
    'averages': {'pre': {'avg_score': 50.0, 'days': 2, 'taken': 6}, 'regular': {'avg_score': 70.5, 'days': 2,
                                                                                    'taken': 9},
                 'post': {'avg_score': 40.0, 'days': 1, 'taken': 2},
                 'day': {'avg_score': 62.0, 'days': 2, 'taken': 17}},
    'days': {
        '2026-11-20': {'day': '2026-11-20', 'updated': '2026-11-20 20:12',
                       'sessions': {'pre': session('final', 5, 3, 2, 72.0, 1250.0)},
                       'combined': {'status': 'final', 'picks': 5, 'taken': 3, 'wins': 2, 'win_rate': 0.6667,
                                    'avg_result': 0.02, 'net_dollars': 1250.0, 'score': 72.0}},
        TODAY: {'day': TODAY, 'updated': f'{TODAY} 11:12',
                'sessions': {'pre': session('final', 2, 2, 1, 55.0, -40.0, [
                    {'Rank': 1, 'Ticker': 'AAA', 'Outcome': 'Win', 'Net_Pct': 0.031, 'Net_Dollars': 310.0,
                     'Targets_Hit': 2, 'Stopped': False, 'Why': 'hit 2 of 4 targets'},
                    {'Rank': 2, 'Ticker': 'BBB', 'Outcome': 'Loss (stopped)', 'Net_Pct': -0.035,
                     'Net_Dollars': -350.0, 'Targets_Hit': 0, 'Stopped': True, 'Why': 'stopped'}]),
                             'regular': session('live', 3, 1, 1, 81.0, 95.5),
                             'post': session('waiting', 0, 0, 0, None, 0)},
                'combined': {'status': 'live', 'picks': 5, 'taken': 3, 'wins': 2, 'win_rate': 0.6667,
                             'avg_result': 0.01, 'net_dollars': 55.5, 'score': 66.4}}},
}).replace('"score": null', '"score": NaN')        # Python's json writes NaN: it reads as null


class ConfBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        val = self.data / 'screeners/sip/validation'
        # DEV's cores ($OSA_DEV_DATA/cores since 12/04/2026): the scratch main root here, as production's layout
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.data)})
        _dev.start()
        self.addCleanup(_dev.stop)
        write(val / 'sip_confidence.json', json.dumps(CONF))
        write(val / 'sip_session_scores.json', SCORES_TEXT)
        write(self.data / 'cores/registry.json', json.dumps({'production': 'public', 'cores': {
            'public': {}, 'candles': {}}}))
        write(self.data / 'cores/candles/core.json', '{"run_mode": "virtual"}')

    def tearDown(self):
        self.tmp.cleanup()


class ValueTests(unittest.TestCase):
    def test_money_and_values(self):
        self.assertEqual(C.money(1234.5), '$1,234.50')
        self.assertEqual(C.money(1234.5, True), '+$1,234.50')
        self.assertEqual(C.money(-0.5, True), '-$0.50')
        self.assertEqual(C.money(0, True), '$0.00')
        self.assertEqual(C.money(2500000, True), '+$2.50M')
        self.assertEqual(C.jstr({'a': 1.5, 'b': True, 'c': None}, 'a'), '1.5')
        self.assertEqual(C.jstr({'b': True}, 'b'), 'true')
        self.assertEqual(C.jstr({'c': None}, 'c'), '')
        self.assertEqual(C.jnum({'b': True}, 'b', 7), 7)           # true is not a number
        self.assertEqual(C.pct({'w': 0.5333}, 'w'), '53%')
        self.assertEqual(C.pct({'w': -0.0695}, 'w', True), '-7.0%')

    def test_csv_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'a.csv'
            p.write_text('A,B,C\r\n1,"x, ""y""",3\nlone\n4,5\n')
            self.assertEqual(C.read_csv_file(p), [{'A': '1', 'B': 'x, "y"', 'C': '3'}, {'A': '4', 'B': '5'}])

    def test_cores(self):
        with tempfile.TemporaryDirectory() as tmp:
            _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': tmp})     # DEV's cores: the scratch root here
            _dev.start()
            self.addCleanup(_dev.stop)
            self.assertEqual([c['name'] for c in C.load_cores(tmp)], ['public'])     # no registry: one core
            write(Path(tmp) / 'cores/registry.json', json.dumps({'production': 'public', 'cores': {
                'zeta': {}, 'alpha': {}, 'public': {}}}))
            cores = C.load_cores(tmp)
            self.assertEqual([c['name'] for c in cores], ['public', 'alpha', 'zeta'])
            self.assertEqual(C.core_label(cores[0]), 'public (production, paper)')
            self.assertEqual(C.core_label(cores[1]), 'alpha (dev, virtual)')
            self.assertEqual(cores[1]['root'], os.path.join(tmp, 'cores', 'alpha'))
            self.assertEqual(C.find_core(tmp, 'nope')['name'], 'public')


class ScorerTests(unittest.TestCase):
    def test_command_line(self):
        home = '/x/osa_public'
        self.assertEqual(C.score_argv(home, 'public', True), ['/x/osa_public/automate/osa_sip_session_scores.sh'])
        self.assertEqual(C.score_argv(home, 'candles', False),
                         ['/x/osa_public/automate/osa_sip_session_scores.sh', '--core', 'candles'])

    def test_default_is_this_dev_checkout(self):
        with mock.patch.dict(os.environ, {'OSA_PUBLIC_REPO': ''}):
            self.assertEqual(Path(C.default_osa_home()), HERE.parents[2])
        self.assertTrue(C.scorer_path(HERE.parents[2]).exists())


class DumpTests(ConfBase):
    def test_cards_and_tables(self):
        st = C.state_for(self.data)
        text = C.dump(st)
        self.assertIn('Confidence model: 61.2  Medium', text)       # %.1f of 61.25 as printf rounds it
        self.assertIn('from 2026-11-10 to 2026-11-20', text)
        self.assertIn('Validated picks (all days): 60% win rate', text)
        self.assertIn('Today combined (live): 66.4', text)
        self.assertIn('avg result +1.0%, net +$55.50', text)
        self.assertIn('Pre-market: 50.0 (2 d, 6 taken)', text)
        self.assertIn('Updated: scores 11:12:00', text)
        self.assertIn('== Today (live): sessions (4)', text)
        self.assertIn('Day\tlive\t09:30\t3\t1\t1\t100%\t+1.2%\t+$95.50\t81.0', text)
        self.assertIn('After hours\twaiting\t09:30\t0\t0\t0\t-\t-\t$0.00\t-', text)      # NaN score: '-'
        self.assertIn('== Today (live): trades (2)', text)
        self.assertIn('Pre-market\t2\tBBB\tLoss (stopped)\t-3.5%\t-$350.00\t0\tyes\tstopped', text)
        self.assertIn('== Session scores by day (2)', text)
        self.assertIn('2026-11-20\t72.0\t-\t-\t72.0\t3\t2\t67%\t+$1,250.00\tfinal', text)
        self.assertIn('== Calibration (2)', text)
        self.assertIn('70+\t9\t8\t6\t75%\t+9.0%\t-4.0%\t+5.8%\t+$88.00', text)
        pats = text.split('== Patterns (2)\n')[1].splitlines()
        self.assertTrue(pats[1].startswith('collapse_risk\tLow'))       # the object's keys sorted, as nlohmann json
        self.assertTrue(pats[2].startswith('warning\tno warning') and pats[2].endswith('\t-\t-'))
        self.assertIn('== Plans\nWhat the model suggests\n\n• Lean on the pre-market list.', text)

    def test_session_chart_last_ten_oldest_first(self):
        st = C.state_for(self.data)
        labels, series = C.session_chart(st)
        self.assertEqual(labels, ['11-20', TODAY[5:]])
        self.assertEqual(series[0][2][0], 72.0)

    def test_empty_root_and_short_side(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = C.dump(C.state_for(tmp))
            self.assertIn('Confidence model: not built yet', text)
            self.assertIn('Updated: no scores', text)
            self.assertIn('== Plans\nNo plans yet.', text)
        text = C.dump(C.state_for(self.data, side='short'))          # sip_confidence_short.json: none
        self.assertIn('Confidence model: not built yet', text)

    def test_dev_core_reads_its_own_root(self):
        st = C.state_for(self.data, 'candles')
        self.assertEqual(st.root, str(self.data / 'cores/candles'))
        self.assertEqual(st.days(), [])

    def test_reload_only_on_change_and_read_only(self):
        st = C.state_for(self.data)
        self.assertFalse(st.load())
        before = {p: p.stat().st_mtime for p in self.data.rglob('*') if p.is_file()}
        C.dump(st)
        self.assertEqual(before, {p: p.stat().st_mtime for p in self.data.rglob('*') if p.is_file()})

    def test_main_version_and_dump(self):
        import osa_confidence_app
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(osa_confidence_app.main(['--version']), 0)
        self.assertIn('version', out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(osa_confidence_app.main(['--data', str(self.data), '--dump']), 0)
        self.assertIn('== Calibration (2)', out.getvalue())


@unittest.skipUnless(os.environ.get('DISPLAY'), 'needs an X display (a headless mutter)')
class WindowTests(ConfBase):
    def test_smoke(self):
        self.assertEqual(C.smoke(self.data), 0)

    def test_tables_and_header(self):
        app = C.App(self.data)
        try:
            app.update()
            self.assertEqual(app.wm_title(), 'OSA SIP Confidence Model')
            self.assertEqual(len(app.today_sessions.tree.get_children()), 4)
            self.assertEqual(len(app.today_trades.tree.get_children()), 2)
            self.assertEqual(len(app.calib.tree.get_children()), 2)
            self.assertEqual(app.book.tab(0, 'text'), 'Today (live)')
            second = app.today_trades.tree.get_children()[1]
            self.assertIn('odd', app.today_trades.tree.item(second, 'tags'))
            self.assertIn('fg' + C.pal.down.lstrip('#'), app.today_trades.tree.item(second, 'tags'))
            texts = [app.header.itemcget(i, 'text') for i in app.header.find_all() if app.header.type(i) == 'text']
            self.assertIn('Confidence model', texts)
        finally:
            app.destroy()

    def test_score_now_runs_the_dev_scorer(self):
        app = C.App(self.data, 'candles', osa_home=str(HERE.parents[2]))
        try:
            app.update()
            with mock.patch.object(app.runner, 'run') as run:
                app.score_now()
            argv = run.call_args[0][0]
            self.assertEqual(argv, [str(HERE.parents[2] / 'automate/osa_sip_session_scores.sh'), '--core', 'candles'])
            self.assertIn('disabled', app.score_btn.state())
            app._scored(0, 'ok', '')
            self.assertNotIn('disabled', app.score_btn.state())
            self.assertIn('fresh ones', app.note.cget('text'))
            app._scored(3, '', 'boom')
            self.assertIn('exit 3: boom', app.note.cget('text'))
        finally:
            app.destroy()

    def test_score_now_missing_scorer(self):
        app = C.App(self.data, osa_home=str(self.data))
        try:
            app.update()
            with mock.patch.object(C.messagebox, 'showerror') as err, mock.patch.object(app.runner, 'run') as run:
                app.score_now()
            err.assert_called_once()
            run.assert_not_called()
        finally:
            app.destroy()


if __name__ == '__main__':
    unittest.main()

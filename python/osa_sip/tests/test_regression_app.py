# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA Regression Models (osa_sip/regression_app.py, the DEV port of PROD's cpp/osa_regression):
python3 -m unittest tests.test_regression_app
Every write goes to a temporary data root. The window test needs an X display (DISPLAY); skipped without one.
"""
import contextlib
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import regression_app as R  # noqa: E402
from osa_sip.regression import human  # noqa: E402

GEN = '2026-11-23T11:13:31-05:00'
NOW = R.epoch_of(GEN) + 25 * 60


def sip_doc(gen, offset):
    return {'schema': 1, 'model': 'sip', 'host': 'node1', 'generated': gen,
            'phases': {'pre': {'n_picks': 189, 'n_entered': 123, 'win_rate': 0.4, 'avg_net_pct': 0.0106,
                               'score_offset': offset, 'dip_factor': 1.0, 'target_factor': 0.95, 'stop_factor': 1.2},
                       'regular': {'n_picks': 246, 'promised_win_rate': 0.52, 'score_offset': 0.7, 'dip_factor': 1.11,
                                   'features': {'RVOL': {'points_per_sd': -0.5, 'coef': -0.01, 'mean': 1.9, 'sd': 1.95},
                                                'Runup_P70': {'points_per_sd': -2.09, 'coef': -0.0418, 'mean': 0.097,
                                                              'sd': 0.095},
                                                'Gain': {'points_per_sd': 0.27}}}},
            'findings': [{'severity': 'medium', 'area': 'SIP Day', 'text': 'stops x1.13'},
                         {'severity': 'low', 'area': 'SIP Pre-market', 'text': 'scores +2.3'}]}


def trader_doc(gen):
    return {'schema': 1, 'model': 'sip_trader', 'host': 'node1', 'generated': gen,
            'apis': {'webull': {
                'paper': {'active': True, 'phases': {'regular': {'attempts': 180, 'trades': 60, 'win_rate': 0.35,
                                                                 'avg_net_pct': -0.0278, 'fill_rate': 0.39,
                                                                 'missed_winner_rate': 0.07, 'entry_offset_pct': 0.0,
                                                                 'size_factor': 0.792, 'floor_raise': 7.5}}},
                'live': {'active': False, 'phases': {'pre': {'trades': 0, 'size_factor': 1.0}}}}},
            'findings': [{'severity': 'high', 'area': 'SIP trader paper (webull)', 'text': 'Day trades average -2.8%'}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        reg = self.root / 'var/osa_regression'
        for model, docs in (('sip', [sip_doc('2026-11-22T10:00:00-05:00', 1.5), sip_doc(GEN, 2.3)]),
                            ('sip_trader', [trader_doc('2026-11-22T10:00:00-05:00'), trader_doc(GEN)])):
            (reg / model / 'history').mkdir(parents=True)
            (reg / model / 'history/20261122_100000.json').write_text(json.dumps(docs[0]))
            (reg / model / 'corrections.json').write_text(json.dumps(docs[1], indent=1))
        (reg / 'sip/history/broken.json').write_text('{not json')
        v = self.root / 'screeners/sip/validation'
        v.mkdir(parents=True)
        v.joinpath('learning.jsonl').write_text(
            '{"session_day": "2026-10-19", "entered": true, "net_pct": -0.05, "predicted_score": 50.0, "outcome": "Loss",'
            ' "features": {"Sessions": "Pre-market", "Earnings_Timing": NaN}}\n'
            '{"session_day": "2026-10-19", "entered": true, "net_pct": 0.12, "predicted_score": 71.0, "outcome": "Win",'
            ' "features": {"Sessions": "After hours"}}\n'
            '{"session_day": "2026-10-19", "entered": true, "net_pct": 0.02, "predicted_score": 61.0,'
            ' "features": {"Sessions": "Market, After hours"}}\n'
            '{"session_day": "2026-10-19", "entered": false, "net_pct": 0.3}\n'
            '{"session_day": "2026-10-19", "entered": true, "net_pct": null}\n')
        led = self.root / 'trading/webull/paper'
        led.mkdir(parents=True)
        today = datetime.date.today().isoformat()
        led.joinpath(f'{today}.jsonl').write_text(
            json.dumps({'time': f'{today}T11:10:02', 'event': 'corrections', 'source': 'paper fit of X (node1)'}) + '\n')

    def tearDown(self):
        self.tmp.cleanup()

    def state(self):
        return R.RegState(str(self.root), 'webull', 'paper').load()


class Data(Base):
    def test_load(self):
        st = self.state()
        self.assertEqual(len(st.sip.history), 2)            # the history copy and the current fit (the broken file left out)
        self.assertEqual([round(v, 1) for _t, v in st.sip_series('score_offset')[0][2]], [1.5, 2.3])
        self.assertEqual(st.trader_series('size_factor')[1][2][-1][1], 0.792)
        self.assertEqual(st.trader_series('floor_raise')[0][2], [])
        self.assertEqual([(r.session, r.win) for r in st.learning], [('pre', False), ('post', True), ('regular', False)])
        self.assertEqual(st.trader.trader_source, '11:10  paper fit of X (node1)')

    def test_epoch(self):
        self.assertEqual(R.epoch_of('2026-11-23T16:13:31+00:00'), R.epoch_of(GEN))
        self.assertEqual(R.epoch_of('nope'), 0.0)

    def test_cards(self):
        cards = R.header_cards(self.state(), NOW)
        self.assertEqual((cards[0]['value'], cards[0]['colour']), ('fit 25 min ago', 'up'))
        self.assertEqual(cards[0]['lines'], ['at 2026-11-23T11:13 on node1', '2 fits kept'])
        self.assertEqual(cards[2]['value'], 'none')
        self.assertEqual((cards[3]['value'], cards[3]['lines']), ('11:10', ['paper fit of X (node1)']))
        old = R.header_cards(self.state(), NOW + 40 * 3600)
        self.assertEqual((old[1]['colour'], old[1]['lines'][-1]), ('down', 'older than 36 h: not applied'))

    def test_tables(self):
        t = R.tables(self.state())
        self.assertEqual(t['sip_sessions'][0][0], ['Pre-market', '189', '123', '40%', '-', '+1.06%', '-', '-', '-', '+2.3',
                                                   'x1.00', 'x0.95', 'x1.20'])
        self.assertEqual([r[0] for r in t['sip_features'][0]], ['Runup_P70', 'RVOL', 'Gain'])
        self.assertEqual(t['sip_features'][0][2], ['Gain', '+0.27', '-', '-', '-'])
        self.assertEqual(t['sip_features'][1], ['down', 'down', 'up'])
        self.assertEqual(t['sip_findings'][1], ['warn', 'text2'])
        rows, colours = t['trader_sessions']
        self.assertEqual([r[:3] for r in rows], [['live', 'Pre-market', 'too few'], ['paper', 'Day', 'active']])
        self.assertEqual(rows[1][3:], ['180', '60', '35%', '-2.78%', '39%', '7%', '+0.00%', 'x0.792', '+7.5'])
        self.assertEqual(colours, ['muted', 'text'])
        self.assertEqual(t['trader_findings'][1], ['down'])

    def test_fit_text(self):
        self.assertEqual(R.fit_text(str(self.root), 'sip', 'paper', 'webull').split('\n')[:2],
                         ['fit 11-23T11:13 (node1)', 'pre: score +2.3, buy x1.00, targets x0.95, stop x1.20'])
        self.assertEqual(R.fit_text(str(self.root), 'sip_trader', 'paper', 'webull').split('\n')[1],
                         'regular: buy +0.00%, size x0.792, floor +7.5 (60 trades)')
        self.assertIn("live: not enough trades yet", R.fit_text(str(self.root), 'sip_trader', 'live_preview', 'webull'))
        self.assertTrue(R.fit_text(str(self.root), 'sip_trader', 'paper', 'alpaca').endswith('paper: no fit'))

    def test_dump(self):
        import osa_regression_app
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = osa_regression_app.main(['--dump', f'--data={self.root}'])
        text = out.getvalue()
        self.assertEqual(rc, 0)
        for line in ('[Your overrides] none', '  SIP model (scores and levels): applied as fitted', 'SIP model features (3)',
                     'SIP trader sessions (webull) (2)', '  SIP picks scatter: 3 entered SIP picks'):
            self.assertIn(line, text)


class Overrides(Base):
    def test_changes_read_by_human_py(self):
        root = str(self.root)
        self.assertEqual(R.override_state(None)['state'], 'applied as fitted')
        self.assertEqual(R.save_override(root, 'sip', *R.change_strength(50), reason='bad fit'), '')
        self.assertEqual(R.save_override(root, 'sip', *R.change_phase('pre', True)), '')
        self.assertEqual(R.save_override(root, 'sip', *R.change_phase('post', True)), '')
        self.assertEqual(R.save_override(root, 'sip', *R.change_phase('pre', False)), '')
        path = self.root / 'db/regression/sip/human.json'
        d = json.loads(path.read_text())
        self.assertEqual((d['strength'], d['phases_off'], d['reason'], d['by']), (0.5, ['post'], 'bad fit', 'osa_monitor'))
        o = human.load('sip', root)
        self.assertEqual((o.strength, o.phases_off, o.apply, o.freeze), (0.5, ['post'], True, False))
        self.assertEqual(R.override_state(d)['state'], 'strength 50%, off in post')
        self.assertEqual(R.override_text(d), 'strength 50%, off in post')
        # freeze copies the fit in force to frozen.json, which human.read then applies
        self.assertEqual(R.save_override(root, 'sip_trader', *R.change_freeze(root, 'sip_trader', True)), '')
        frozen = self.root / 'db/regression/sip_trader/frozen.json'
        self.assertEqual(json.loads(frozen.read_text())['generated'], GEN)
        d = json.loads((self.root / 'db/regression/sip_trader/human.json').read_text())
        self.assertEqual((d['freeze'], d['frozen_generated']), (True, GEN))
        self.assertEqual(R.override_state(d)['state'], 'frozen on 2026-11-23T11:13')
        self.assertTrue(human.load('sip_trader', root).freeze)
        self.assertEqual(R.save_override(root, 'sip_trader', *R.change_apply(False)), '')
        self.assertFalse(human.load('sip_trader', root).apply)
        self.assertEqual(R.override_text(json.loads((self.root / 'db/regression/sip_trader/human.json').read_text())),
                         'OFF (by you)')
        cards = R.header_cards(self.state(), NOW)
        self.assertEqual((cards[2]['value'], cards[2]['lines']),
                         ('in force', ['SIP: strength 50%, off in post', 'SIP trader: OFF (by you)']))
        log = (self.root / 'db/monitor/human_actions.jsonl').read_text().splitlines()
        self.assertEqual(len(log), 6)
        self.assertEqual(json.loads(log[0])['action'], 'regression_override')

    def test_old_var_file_kept_until_migrated(self):
        old = self.root / 'var/osa_regression/sip/human.json'
        old.write_text(json.dumps({'apply': True, 'strength': 0.8}))
        self.assertEqual(R.human_file(str(self.root), 'sip'), old)
        self.assertEqual(R.save_override(str(self.root), 'sip', *R.change_strength(70)), '')
        self.assertEqual(json.loads(old.read_text())['strength'], 0.7)
        self.assertFalse((self.root / 'db/regression/sip/human.json').exists())


@unittest.skipUnless(os.environ.get('DISPLAY'), 'needs an X display (a headless mutter)')
class Window(Base):
    def test_window(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, 'python/osa_sip/osa_sip/regression').mkdir(parents=True)
            Path(home, 'python/osa_sip/osa_sip/regression/human.py').write_text('')
            Path(self.root, 'db/regression/sip').mkdir(parents=True)
            Path(self.root, 'db/regression/sip/human.json').write_text(json.dumps({'strength': 0.4, 'phases_off': ['pre']}))
            app = R.App(R.resolve_options(str(self.root), osa_home=home))
            try:
                app.win.withdraw()
                app.win.update()
                app.paint()
                self.assertEqual(app.win.title(), R.TITLE)
                self.assertEqual(app.win.winfo_class(), R.WM_CLASS.capitalize())
                self.assertEqual(len(app.trees['sip_features'].get_children()), 3)
                m = app.control.models['sip']
                self.assertTrue(app.control.ok)
                self.assertEqual((m['apply'].get(), m['off']['pre'][0].get(), round(float(m['scale'].get()))),
                                 (True, True, 40))
                self.assertEqual(m['state'].cget('text'), 'strength 40%, off in pre')
                self.assertFalse(m['dragging'])
                self.assertGreater(sum(len(cv.find_all()) for cv, _d in app.canvases), 30)
            finally:
                app.close()


if __name__ == '__main__':
    unittest.main()

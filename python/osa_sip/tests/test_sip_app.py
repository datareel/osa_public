# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA stocks in play (osa_sip/sip_app.py, the Tk port of osa_prod's C++ osa_sip): the page's tabs, cells, session
status and --dump text on a fixture data root; the same --dump as the C++ binary when one is built
($OSA_PROD_CPP_BIN/osa_sip). python3 -m unittest tests.test_sip_app (from python/osa_sip). Offline.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from osa_sip import sip_app as S  # noqa: E402

APP = os.path.join(os.path.dirname(HERE), 'osa_sip_app.py')
LIST_HEAD = ('Ticker,DT_Rank,Day_Trade_Score,Tech_Pass,Tech_Passed,Tech_Checks,Tech_Reasons,Tech_Refusal,News_Points,'
             'Tech_Points,Reference_Price,Session_Move,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,'
             'Sell_Target_3,Sell_Target_4,Reward_Risk,Company,News_Hot_Rating,News_Hot_Title,News_Hot_Rule\n')


def cpp_bin():
    d = os.environ.get('OSA_PROD_CPP_BIN')
    p = os.path.join(d, 'osa_sip') if d else ''
    return p if p and os.access(p, os.X_OK) else ''


def make_fixture(root: Path, now: float):
    rep = root / 'screeners/sip/reports'
    (rep / 'charts').mkdir(parents=True)
    inside = root / 'var/internal/screeners/sip/reports'
    inside.mkdir(parents=True)
    night = root / 'var/osa_sip/night'
    night.mkdir(parents=True)
    rows = ('ABC,1,90.84,True,7/7,vwap=pass;rsi=fail;trend=nodata,above VWAP,,5,84.4,5.71,0.031,5.41,4.99,4.53,5.82,'
            '6.37,6.99,9.35,1.7,"Brand, Inc ""A""",up_lot,Big deal,\n'
            'XYZ,2,75.4,False,6/7,vwap=pass,,RSI over 80,,,0.3434,nan,0.3116,,0.2453,0.3632,0.3805,0.3938,0.4390,2.3,'
            'Tiny Co,,,no rule (neutral)\n'
            'Q,3\n'
            'SHORTROW,4,1.0\n')
    for phase in ('pre', 'regular', 'post'):
        (inside / f'sip_daytrade_top10_{phase}.csv').write_text(LIST_HEAD + rows)
        (rep / f'sip_daytrade_top10_{phase}.csv').write_text('Ticker,DT_Rank\nPUB,1\n')
        (rep / f'sip_daytrade_{phase}.inc.html').write_text(
            f'<!-- osa-sip-run phase={phase} epoch={int(now) - 3600} -->\n<div></div>\n')
    (rep / 'sip_daytrade_night.inc.html').write_text('<div>no stamp</div>\n')
    (night / 'sip_daytrade_top10_night_full.csv').write_text(
        'Ticker,DT_Rank,Night_Score,Run_Prob,News_Hot_Rating,News_Hot_Title,News_Hot_Rule,Sources,Reference_Price\n'
        'NGT,1,77,0.456,,,story:x,finviz+yahoo,12.5\nNG2,2,60,0.1,up_little,Deal,,,0.5\n')
    (rep / 'sip_daytrade_top10.csv').write_text(LIST_HEAD + rows)
    (rep / 'sip_report.inc.html').write_text('<!-- osa-sip-run phase=blended epoch=1795000000 -->\n')
    (rep / 'sip_movers_regular.csv').write_text(
        'Ticker,Rank,Change,Price,Rel_Volume,Gap,Avg_Volume,Market_Cap,Company\n'
        'MOV,1,0.523,3.2,12.34,0.1,1234567,987654321012,Mover Inc\nMV2,2,-0.01,0.75,,,999,1500,Small\n')
    (rep / 'sip_movers_regular.inc.html').write_text('x\n')
    (rep / 'sip_movers_post.csv').write_text(
        'Ticker,Rank,Change,Price,AH_Volume,Day_Change,Avg_Volume,Market_Cap,Company\nPST,1,0.2,4,15000,0.05,2e6,3e12,Post\n')
    (rep / 'sip_movers_post.inc.html').write_text('x\n')


def make_cone_fixture(root: Path):
    """Three cone runs: a fitted pre-market pick (ABC) and a baseline one cut at the session end (XYZ), an older
    pre-market run, an after-hours run with no odds; the chart of ABC only"""
    import json
    fc = root / 'var/internal/screeners/sip/reports/forecast'
    (fc / 'charts').mkdir(parents=True)
    hz = {str(h): {'cut': False, 'q10': 1.6 + h / 1000, 'q25': 1.7, 'q50': 1.735, 'q75': 1.77, 'q90': 1.8 + h / 1000,
                   'p_up': 0.5 + h / 1000} for h in (5, 15, 30)}
    hz['60'] = {'cut': True}
    abc = {'ticker': 'ABC', 'baseline': False, 'origin_time': '2026-11-23 09:10', 'origin_price': 1.735,
           'horizons': hz, 'p_t1_first': 0.6259626, 'p_new_high': 0.0857, 'worst_dip_pct': 3.2512, 'window_min': 20}
    xyz = {'ticker': 'XYZ', 'baseline': True, 'origin_time': '2026-11-23 09:30', 'origin_price': 0.3434,
           'horizons': {str(h): {'cut': True} for h in (5, 15, 30, 60)}, 'p_t1_first': None, 'p_new_high': None,
           'worst_dip_pct': None, 'window_min': 0}
    run = {'stamp': '20261123_091000', 'phase': 'pre', 'model_fit_date': '2026-11-22', 'picks': [abc, xyz]}
    old = dict(run, stamp='20261122_091000', picks=[dict(abc, origin_price=9.99)])
    post = {'stamp': '20261123_195500', 'phase': 'post', 'picks': [dict(xyz, ticker='PST', origin_price=4.0)]}
    for r in (run, old, post):
        (fc / ('sip_forecast_%s.json' % r['stamp'])).write_text(json.dumps(r))
    (fc / 'sip_forecast_latest.json').write_text(json.dumps(post))
    (fc / 'charts/sip_forecast_ABC_pre.png').write_bytes(b'')


class SipAppTest(unittest.TestCase):
    def setUp(self):
        os.environ['TZ'] = 'America/New_York'
        time.tzset()
        self.tmp = tempfile.mkdtemp(prefix='osa_sip_tk_')
        self.root = Path(self.tmp)
        self.now = time.time()
        make_fixture(self.root, self.now)
        make_cone_fixture(self.root)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cells(self):
        r = {'Reference_Price': '5.71', 'Session_Move': '0.031', 'Avg_Volume': '1234567', 'Market_Cap': '3e12',
             'Run_Prob': '0.456', 'Tech_Pass': 'True', 'Tech_Passed': '7/7', 'News_Points': '5', 'Tech_Points': '84.6'}
        self.assertEqual(S.cell(r, ('Price', -9, 'Reference_Price', 'm')), '5.71')
        self.assertEqual(S.cell({'P': '0.3434'}, ('', 0, 'P', 'm')), '0.3434')
        self.assertEqual(S.cell(r, ('Move', -8, 'Session_Move', 'p')), '+3.1%')
        self.assertEqual(S.cell(r, ('', 0, 'Avg_Volume', 'b')), '1.23M')
        self.assertEqual(S.cell(r, ('', 0, 'Market_Cap', 'b')), '3.00T')
        self.assertEqual(S.cell({'V': '999'}, ('', 0, 'V', 'b')), '999')
        self.assertEqual(S.cell(r, ('', 0, 'Run_Prob', 'P')), '46%')
        self.assertEqual(S.cell(r, ('Tech', 10, '', 'T')), 'pass 7/7')
        self.assertEqual(S.cell({}, ('Tech', 10, '', 'T')), 'n/a')
        self.assertEqual(S.cell(r, ('', 0, '', 'Q')), '5 / 85')
        self.assertEqual(S.cell({'X': 'nan'}, ('', 0, 'X', 'm')), '')
        self.assertEqual(S.cell({'News_Hot_Rule': 'story:x', 'Sources': 'finviz'}, ('', 0, '', 'N')), 'finviz')
        self.assertEqual(S.cell({'News_Hot_Rating': 'up_lot', 'News_Hot_Rule': 'story:x'}, ('', 0, '', 'N')),
                         'up_lot: (story:x)')
        self.assertEqual(S.atof('12abc'), 12.0)
        self.assertEqual(S.atof('True'), 0.0)

    def test_csv_reader(self):
        rows = S.read_csv_file(self.root / 'screeners/sip/reports/sip_daytrade_top10.csv')
        self.assertEqual([r['Ticker'] for r in rows], ['ABC', 'XYZ', 'Q', 'SHORTROW'])
        self.assertEqual(rows[0]['Company'], 'Brand, Inc "A"')
        self.assertNotIn('Company', rows[3])

    def test_tabs_and_order(self):
        views = S.page_views(str(self.root), self.now)
        labels = [v.label for v in views]
        self.assertIn('Blended', labels)
        self.assertEqual(labels.index('Blended'), 4)           # 4 session lists, then Blended, then the gainers
        self.assertEqual(sorted(labels[5:]), ['After-hours gainers', 'Intraday gainers'])
        # the live session first: Monday 10:00 ET is the Day list, Monday 22:00 ET the overnight list
        mon10 = time.mktime((2026, 11, 23, 10, 0, 0, 0, 0, -1))
        self.assertEqual(S.session_order(mon10)[0], 1)
        self.assertEqual(S.session_order(mon10 + 12 * 3600)[0], 3)
        sat = time.mktime((2026, 11, 21, 12, 0, 0, 0, 0, -1))
        self.assertEqual(S.session_order(sat)[0], 2)

    def test_session_status(self):
        run = time.mktime((2026, 11, 23, 9, 28, 0, 0, 0, -1))
        st, active = S.session_status(S.SESSIONS[0], int(run), run + 60)
        self.assertTrue(active)
        self.assertEqual(st, 'Active pre-market session, as of Mon Nov 23, 2026 9:28 AM ET')
        st, active = S.session_status(S.SESSIONS[0], int(run), run + 3 * 3600)
        self.assertFalse(active)
        self.assertTrue(st.startswith('Last pre-market session, from '))

    def test_dump(self):
        text = S.dump(str(self.root), self.now)
        self.assertIn('== Blended (4)\n', text)
        self.assertIn('ABC\t1\t90.8\tpass 7/7\t5 / 84\t5.71\t+3.1%\t5.41\t4.99\t4.53', text)
        self.assertIn('NGT\t1\t77\tn/a\t\t46%\tfinviz+yahoo\t12.50', text)
        self.assertIn('MOV\t1\t+52.3%\t3.20\t12.3\t+10.0%\t1.23M\t987.65B\tMover Inc', text)
        out = subprocess.run([sys.executable, APP, '--dump', '--data=' + str(self.root)], capture_output=True,
                             text=True, env=dict(os.environ, TZ='America/New_York'))
        self.assertEqual(out.returncode, 0)
        self.assertIn('== Intraday gainers (2)', out.stdout)

    def test_detail(self):
        rows = S.read_csv_file(self.root / 'screeners/sip/reports/sip_daytrade_top10.csv')
        d = S.pick_detail(str(self.root), rows[0])
        self.assertIn('ABC   LISTED - technical check passed (7/7)', d)
        self.assertIn('Checks: VWAP pass   RSI FAIL   daily trend no data', d)
        self.assertIn('Trader: no technical refusal today', d)
        tr = self.root / 'trading/webull/paper'
        tr.mkdir(parents=True)
        (tr / (S.today() + '.jsonl')).write_text(
            '{"event":"refused","ticker":"ABC","time":"10:01","reason":"technical: under VWAP"}\n')
        self.assertIn('Trader: refused 10:01  technical: under VWAP', S.pick_detail(str(self.root), rows[0]))

    def test_order_window_command(self):
        argv = S.manual_trade_argv('ABC', 'short', str(self.root))
        self.assertTrue(argv[0].endswith('automate/osa_manual_trade_gui.sh'))
        self.assertEqual(argv[1:], ['gui', '--ticker', 'ABC', '--side', 'short', '--data-dir', str(self.root)])
        self.assertEqual(S.plan_readout({'Buy_Start': '10', 'Stop_Exit': '9', 'Sell_Target_1': '11'}, 10.5),
                         '10.50  +5.0% from plan start 10.00  |  16.7% over the stop 9.00  |  T1 11.00 +4.8%')
        self.assertEqual(S.snap_price(9.799999), 9.8)
        self.assertEqual(S.price_text(0.48751), '0.4875')

    def test_click_map(self):
        rows = [{'ticker': 'ABC', 'y0': 10, 'y1': 50, 'scale': False, 'levels': [('buy', 5.41, 100), ('T1', 5.82, 300)]},
                {'ticker': 'NGT', 'y0': 60, 'y1': 90, 'scale': True, 'x0': 100, 'p0': 10, 'x1': 300, 'p1': 12,
                 'levels': [('buy', 10.5, 150)]}]
        self.assertEqual(S.click_hit(rows, 110, 20), ('ABC', 5.41, 'buy'))
        self.assertIsNone(S.click_hit(rows, 200, 20))
        self.assertEqual(S.click_hit(rows, 151, 70), ('NGT', 10.5, 'buy'))
        t, p, what = S.click_hit(rows, 200, 70)
        self.assertEqual((t, round(p, 2), what), ('NGT', 11.0, 'price'))

    def test_cone(self):
        root = str(self.root)
        self.assertEqual(S.cone_run_files(root), ['sip_forecast_20261123_195500.json', 'sip_forecast_20261123_091000.json',
                                                  'sip_forecast_20261122_091000.json'])
        text, png = S.cone_detail(root, 'ABC', 'pre')
        self.assertEqual(text, 'Forecast cone: pre-market run 2026-11-23 09:10, from 09:10 at 1.74  (model fit 2026-11-22)\n'
                               '  30 min ahead: 80% between 1.63 and 1.83, 50% between 1.70 and 1.77, median 1.74, '
                               'chance up 53%\n'
                               '  T1 before the stop 63%  new session high 9%  worst dip 3.3%  over the next 20 min\n')
        self.assertTrue(png.endswith('/forecast/charts/sip_forecast_ABC_pre.png'))
        text, _png = S.cone_detail(root, 'XYZ', '')          # Blended: any session's newest
        self.assertIn('at 0.3434  (baseline: no fitted model for this pick)\n  no horizon fits before the session end\n'
                      '  no odds (too close to the session end)\n', text)
        self.assertIn('none for ABC in the last 160 cone runs of the day session', S.cone_detail(root, 'ABC', 'regular')[0])
        self.assertIn('none overnight', S.cone_detail(root, 'NGT', '-')[0])
        d = S.dump_cone(root)
        self.assertTrue(d.startswith('== Forecast cone, pre-market (2)  run 20261123_091000\nABC\n'))
        self.assertIn('== Forecast cone, day: no run\n== Forecast cone, after-hours (1)  run 20261123_195500\nPST\n', d)
        out = subprocess.run([sys.executable, APP, '--dump-cone', '--data=' + root], capture_output=True, text=True)
        self.assertEqual(out.stdout, d)

    @unittest.skipUnless(cpp_bin(), 'no C++ osa_sip ($OSA_PROD_CPP_BIN)')
    def test_dump_cone_equals_cpp(self):
        cpp = subprocess.run([cpp_bin(), '--dump-cone', '--data=' + str(self.root)], capture_output=True)
        py = subprocess.run([sys.executable, APP, '--dump-cone', '--data=' + str(self.root)], capture_output=True)
        self.assertEqual(py.stdout.decode(), cpp.stdout.decode())

    @unittest.skipUnless(cpp_bin(), 'no C++ osa_sip ($OSA_PROD_CPP_BIN)')
    def test_dump_equals_cpp(self):
        env = dict(os.environ, TZ='America/New_York')
        for _ in range(3):           # the C++ reads the clock itself: again if a minute turned in between
            cpp = subprocess.run([cpp_bin(), '--dump', '--data=' + str(self.root)], capture_output=True, env=env)
            py = subprocess.run([sys.executable, APP, '--dump', '--data=' + str(self.root)], capture_output=True, env=env)
            if cpp.stdout == py.stdout:
                break
        self.assertEqual(py.stdout.decode(), cpp.stdout.decode())

    def test_smoke(self):
        if not os.environ.get('DISPLAY'):
            self.skipTest('no display')
        out = subprocess.run(['timeout', '20', sys.executable, APP, '--smoke', '--select=1', '--data=' + str(self.root)],
                             capture_output=True, text=True,
                             env=dict(os.environ, TZ='America/New_York',
                                      OSA_SIP_TK_SETTINGS=os.path.join(self.tmp, 'tk.json')))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('osa_sip smoke: 7 tabs drawn', out.stdout)

    def test_test_trade(self):
        if not os.environ.get('DISPLAY'):
            self.skipTest('no display')
        out = subprocess.run(['timeout', '20', sys.executable, APP, '--test-trade=1:long', '--data=' + str(self.root)],
                             capture_output=True, text=True,
                             env=dict(os.environ, TZ='America/New_York',
                                      OSA_SIP_TK_SETTINGS=os.path.join(self.tmp, 'tk.json')))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('order window: ', out.stdout)
        self.assertIn('gui --ticker ', out.stdout)


if __name__ == '__main__':
    unittest.main()

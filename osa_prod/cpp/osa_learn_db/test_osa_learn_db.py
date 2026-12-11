#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_learn_db (cpp/bin/osa_learn_db, built first) against synthetic inputs only (made-up tickers): the objects it
builds from a trader ledger, the journal (refusals, missed, scorecard, loss reviews), an archived SIP run and the
news store; the narratives; the news ids; --check; the export / import / round trip and its allow-list; the dev-side
Python reader; similar losses across days.

    python3 -m unittest cpp/osa_learn_db/test_osa_learn_db.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE.parents[0] / 'bin' / 'osa_learn_db'
sys.path.insert(0, str(HERE))
import osa_learn_db_reader as reader  # noqa: E402

DAY, DAY2 = '2026-11-05', '2026-11-06'


def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))


def ledger(day, win, lose):
    """paper: a winner (ZZWIN, bought 9:41, sold at T1) and a loser (ZZLOS, stopped)"""
    d = day
    rows = [
        {'time': d + 'T04:00:09', 'event': 'start_of_day', 'settled_cash': 25000.0},
        {'time': d + 'T04:00:09', 'event': 'cash', 'settled': 25000.0, 'unsettled': 0, 'cash_balance': 25000.0,
         'start_settled': 25000.0, 'bought_today': 0, 'working_buys': 0, 'sold_today': 0, 'spendable': 25000.0},
        {'time': d + 'T09:40:00', 'event': 'refused', 'ticker': 'ZZREF', 'reason': 'list runner: not enough bars'},
        {'time': d + 'T09:41:00', 'event': 'entry_mode', 'ticker': win, 'mode': 'full', 'reads': {'Entry_State': 'ok'}},
        {'time': d + 'T09:41:01', 'event': 'entry_levels', 'ticker': win, 'entry_type': 'gap_and_go', 'model': 'v3',
         'levels': {'Buy_Start': 3.42, 'Stop_Exit': 3.31, 'Sell_Target_1': 3.70, 'Sell_Target_2': 3.9},
         'toxicity': 10, 'toxicity_reasons': 'spread', 'patterns': {'Pattern_Names': 'bull_flag@1m'}},
        {'time': d + 'T09:41:03', 'event': 'placed', 'intent': {'ticker': win, 'leg': 'b1', 'side': 'BUY',
         'order_type': 'LIMIT', 'quantity': 300, 'client_order_id': 'osaW b1', 'limit_price': 3.42, 'purpose': 'entry'},
         'order_id': 'X1', 'version': 1, 'slot': 'regular'},
        {'time': d + 'T09:41:20', 'event': 'status', 'client_order_id': 'osaW b1', 'ticker': win, 'status': 'FILLED',
         'filled_qty': 300, 'filled_price': 3.42, 'order_id': 'X1'},
        {'time': d + 'T10:02:00', 'event': 'placed', 'intent': {'ticker': win, 'leg': 'x1', 'side': 'SELL',
         'order_type': 'LIMIT', 'quantity': 300, 'client_order_id': 'osaW x1', 'limit_price': 3.70, 'purpose': 'target'},
         'order_id': 'X2', 'version': 1, 'slot': 'regular'},
        {'time': d + 'T10:05:00', 'event': 'status', 'client_order_id': 'osaW x1', 'ticker': win, 'status': 'FILLED',
         'filled_qty': 300, 'filled_price': 3.70, 'order_id': 'X2'},
        {'time': d + 'T10:20:00', 'event': 'entry_levels', 'ticker': lose, 'entry_type': 'vwap_reclaim',
         'levels': {'Buy_Start': 4.20, 'Stop_Exit': 3.98, 'Sell_Target_1': 4.50}},
        {'time': d + 'T10:20:02', 'event': 'placed', 'intent': {'ticker': lose, 'leg': 'b1', 'side': 'BUY',
         'order_type': 'LIMIT', 'quantity': 500, 'client_order_id': 'osaL b1', 'limit_price': 4.20, 'purpose': 'entry'},
         'order_id': 'X3', 'version': 1},
        {'time': d + 'T10:20:10', 'event': 'status', 'client_order_id': 'osaL b1', 'ticker': lose, 'status': 'FILLED',
         'filled_qty': 500, 'filled_price': 4.20},
        {'time': d + 'T10:21:00', 'event': 'placed', 'intent': {'ticker': lose, 'leg': 'x1s', 'side': 'SELL',
         'order_type': 'STOP_LOSS', 'quantity': 500, 'client_order_id': 'osaL x1s', 'stop_price': 3.98,
         'purpose': 'exit'}, 'order_id': 'X4', 'version': 1},
        {'time': d + 'T10:25:00', 'event': 'status', 'client_order_id': 'osaL x1s', 'ticker': lose,
         'status': 'PARTIALLY_FILLED', 'filled_qty': 200, 'filled_price': 3.98},
        {'time': d + 'T10:25:30', 'event': 'status', 'client_order_id': 'osaL x1s', 'ticker': lose, 'status': 'FILLED',
         'filled_qty': 500, 'filled_price': 3.98},
        {'time': d + 'T10:30:00', 'event': 'goal', 'period': 'weekly', 'goal_amount': 5000.0, 'day_target': 1000.0,
         'period_pnl': -26.0, 'today_pnl': -26.0, 'entries_today': 2, 'entries_left': 8},
    ]
    return rows
    # a partial truncated line is appended by the test that needs it


def loss_review(day, ticker, cause):
    return {'id': '%s|paper|%s' % (day, ticker), 'day': day, 'account': 'paper', 'ticker': ticker,
            'entry_type': 'vwap_reclaim', 'session': 'Day', 'shares': 500, 'cost': 2100.0, 'avg_buy': 4.2,
            'avg_sell': 3.98, 'pnl': -110.0, 'pnl_pct': -5.24, 'exit_reason': 'stop', 'likely_cause': [cause],
            'plan': {'buy': 4.2, 'stop': 3.98, 't1': 4.5, 't2': 4.7},
            'tech_entry': {'price': 4.2, 'vwap': 3.78, 'ema9_5m': 4.1, 'rsi14_5m': 82.0, 'pct_from_hod': -0.4,
                           'macd_hist_5m': 0.01, 'rel_volume_1m': 2.0, 'prior_close': 3.0, 'pct_from_prior_close': 40},
            'mtf_entry': {'align': 1}, 'htf_entry': {'4h': {'bias': 'bearish'}}, 'toxicity': 20,
            'after': {'max_up_30m_pct': 2.0, 'max_down_30m_pct': -6.0, 'max_up_60m_pct': 9.0, 'max_up_close_pct': 9.0},
            'news': [{'time': day + ' 08:10', 'id': 'aaaabbbbccccdddd', 'headline': 'Made-up Corp news'}],
            'final': True}


SIP_HEAD = 'DT_Rank,Session_Day,Ticker,Company,Day_Trade_Score,Entry_Style,Buy_Start,Stop_Exit,Sell_Target_1,' \
           'Sell_Target_2,Change,Close,RVOL,Session_Score\n'


class LearnDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='osa_learn_test_'))
        self.data = self.tmp / 'data'
        self.out = self.tmp / 'out'
        self.exports = self.tmp / 'exports'
        self.groups = HERE / 'learn_groups.json'
        os.environ['OSA_LEARN_DB_TEST_EXPORTS'] = str(self.tmp / 'test_exports')
        self.make_day(DAY, 'ZZWIN', 'ZZLOS', 'gap through the stop')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_day(self, day, win, lose, cause):
        jl(self.data / 'trading/webull/paper' / (day + '.jsonl'), ledger(day, win, lose))
        jl(self.data / 'journal/losses' / (day + '.jsonl'),
           [dict(loss_review(day, lose, cause), final=False), loss_review(day, lose, cause)])
        (self.data / 'db/journal/refusals').mkdir(parents=True, exist_ok=True)
        (self.data / 'db/journal/refusals' / (day + '.json')).write_text(json.dumps({'day': day, 'refusals': [
            {'account': 'paper', 'ticker': 'ZZRUN', 'time': day + 'T09:36:00', 'last_time': day + 'T10:04:04',
             'rule': 'runner', 'reason': 'list runner (+15%): not enough bars this session', 'times': 44,
             'list_levels': {'Stop_Exit': 9.6, 'Sell_Target_1': 10.1},
             'follow': {'max_up_pct': 48.0, 'max_down_pct': -3.0, 'last_pct': 22.0, 'verdict': 'cost'}}]}))
        (self.data / 'db/journal/missed').mkdir(parents=True, exist_ok=True)
        (self.data / 'db/journal/missed' / (day + '.json')).write_text(json.dumps({'day': day, 'picks': [
            {'phase': 'regular', 'session': 'Market hours', 'rank': 3, 'ticker': 'ZZMIS', 'list_outcome': 'Win',
             'list_why': 'hit 2 of 4 targets', 'list_net_pct': 0.031, 'reasons': []},
            {'phase': 'regular', 'rank': 1, 'ticker': win, 'list_outcome': 'Win'}]}))
        (self.data / 'db/journal/scorecard.json').write_text(json.dumps({'rules': [
            {'rule': 'runner', 'refusals': 40, 'saved': 22, 'cost': 18, 'right_pct': 55.0}]}))
        hist = self.data / 'screeners/sip/reports/archive/history'
        hist.mkdir(parents=True, exist_ok=True)
        c = day.replace('-', '')
        (hist / ('sip_daytrade_top10_%s_093004.csv' % c)).write_text(
            SIP_HEAD + '1,%s,%s,"Made-up, Inc",65.2,Scale in,3.40,3.30,3.70,3.90,0.21,3.4,5.0,60\n' % (day, win) +
            '2,%s,NVDA,NVIDIA,61,Full size,190,185,195,200,0.01,190,1.1,55\n' % day)
        (hist / ('sip_candidates_%s_093004.csv' % c)).write_text(
            'Ticker,SIP_Score,Action,Close,Change,Gap,Entry,Stop,Target_1,Target_2,Company\n'
            'ZZRUN,82,WATCH,9.9,0.15,0.04,9.9,9.6,10.1,10.4,Runner Co\nSOXL,70,WATCH,30,0.05,0.01,30,29,31,32,'
            'Direxion Daily Semiconductor Bull 3X Shares\n')
        store = self.data / 'db/news/store' / day
        jl(store / 'news.jsonl', [
            {'id': 'aaaabbbbccccdddd', 'symbols': [win], 'time': day + 'T13:10:00Z', 'title': 'Made-up news',
             'rating': 'up_lot'},
            {'id': 'eeeeffff00001111', 'symbols': ['OTHER'], 'time': day + 'T13:11:00Z', 'title': 'x'}])

    def run_bin(self, *args, check=True):
        r = subprocess.run([str(BIN), *args, '--data', str(self.data), '--out', str(self.out), '--exports',
                            str(self.exports), '--groups', str(self.groups), '--market', str(self.tmp / 'no_market')],
                           capture_output=True, text=True, timeout=120)
        if check and r.returncode != 0:
            raise AssertionError('%s: rc %d\n%s\n%s' % (args, r.returncode, r.stdout, r.stderr))
        return r

    def build(self, day=DAY):
        return json.loads(self.run_bin('--build', day).stdout)[0]

    def export_text(self, day=DAY):
        to = self.tmp / 'test_exports' / (day + '.txt')
        self.run_bin('--export', day, '--to', str(to))
        return to.read_text()


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_learn_db not built')
class TestBuild(LearnDbTest):
    def test_objects_per_class(self):
        rep = self.build()
        c = rep['objects']
        self.assertEqual(c['TradingDay'], 1)
        self.assertEqual(c['Session'], 5)
        self.assertEqual(c['AccountDay'], 1)
        self.assertEqual(c['Run'], 1)
        self.assertEqual(c['ListPick'], 4)                    # 2 top 10 rows + 2 candidates
        self.assertEqual(c['Decision'], 4)                    # 2 taken, 1 refused (journal wins), 1 missed
        self.assertEqual(c['Order'], 4)
        self.assertEqual(c['Fill'], 5)                        # the stop filled in two parts
        self.assertEqual(c['Trade'], 2)
        self.assertEqual(c['LossReview'], 1)                  # the last version of the review only
        self.assertEqual(c['ExitReview'], 2)
        self.assertIn('KeepStop', c)
        self.assertEqual(self.run_bin('--check', DAY).stdout.strip(), 'sound')

    def test_no_second_build_without_rebuild(self):
        self.build()
        r = self.run_bin('--build', DAY, check=False)
        self.assertNotEqual(r.returncode, 0)
        self.run_bin('--build', DAY, '--rebuild')

    def test_narratives_tags_news(self):
        self.build()
        d = reader.LearnDay.parse(self.export_text())
        win = [t for t in d.of('Trade') if t.ticker == 'ZZWIN'][0]
        self.assertAlmostEqual(win.pnl, 84.0, places=6)
        self.assertIn('made +$84 on ZZWIN', win.narrative)
        loss = [t for t in d.of('Trade') if t.ticker == 'ZZLOS'][0]
        lr = loss.ref('loss_review')
        self.assertEqual(lr.cls, 'LossReview')
        self.assertTrue(lr.lesson)
        self.assertIn('Lesson:', lr.narrative)
        vw = [a.split('|') for a in lr.avoidance if a.startswith('refuse entries more than 5% over VWAP|')][0]
        self.assertEqual((vw[2], vw[3]), ('1', '110.00'))                          # fired, saved $110
        self.assertAlmostEqual(float(vw[1]), 11.11, places=1)                       # its measure, stored
        self.assertEqual(len(lr.avoidance), 9)                                      # every rule, fired or not
        self.assertTrue(any(a.split('|')[2] == '0' for a in lr.avoidance))
        # the trap measures are stored raw (no bars here: the defaults), with the rules the tags came from
        self.assertEqual((loss.reclaim_sec, loss.t1_after_exit_sec, loss.vwap_touch_sec), (-1, -1, -1))
        self.assertIn('group_synchronized_low', loss.tag_rules)
        self.assertAlmostEqual(loss.stop_to_half_dollar_pct, (3.98 - 4.0) / 3.98 * 100, places=6)
        self.assertEqual(lr.news, ['news:%s:item:aaaabbbbccccdddd' % DAY])
        ref = [x for x in d.of('Decision') if x.outcome == 'refused'][0]
        self.assertEqual(ref.ticker, 'ZZRUN')
        self.assertEqual(ref.repeats, 44)
        self.assertIn('cost money', ref.narrative)
        took = [x for x in d.of('Decision') if x.outcome == 'taken' and x.ticker == 'ZZWIN'][0]
        self.assertEqual(took.news, ['news:%s:item:aaaabbbbccccdddd' % DAY])          # live at 09:41 (08:10 ET)
        self.assertEqual(took.alias, 'learn:%s:regular:run:%s_093004:decision:ZZWIN' % (DAY, DAY.replace('-', '')))
        self.assertIs(d.by_id[took.alias], took)
        self.assertEqual(took.ref('pick').ticker, 'ZZWIN')
        self.assertEqual(took.ref('trade'), win)
        self.assertEqual(took.parent.cls, 'Run')
        missed = [x for x in d.of('Decision') if x.outcome == 'missed']
        self.assertEqual([m.ticker for m in missed], ['ZZMIS'])                  # ZZWIN was entered: not missed
        soxl = [p for p in d.of('ListPick') if p.ticker == 'SOXL'][0]
        self.assertIn('leveraged:3x', soxl.tags)
        nv = [p for p in d.of('ListPick') if p.ticker == 'NVDA'][0]
        self.assertIn('crowded:semis', nv.tags)
        rule = [k for k in d.of('KeepStop') if k.subject == 'rule:runner'][0]
        self.assertEqual((rule.cost, rule.to_date_refusals, rule.verdict), (1, 40, 'stop'))
        self.assertTrue(all(o.narrative for o in d.objects))
        self.assertIn('2 trades (1 won, 1 lost)', d.root.narrative)


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_learn_db not built')
class TestReaderAcrossASwap(LearnDbTest):
    def test_reader_follows_a_gxrepl_swap(self):
        """11/13/2026 (gxrepl F7 review round 2): a long-lived LearnStore reader across a gxrepl swap of its day
        (new files, the old commit.bin left odd): it opens the day again and reads on."""
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'osa_ingest'))
        import gxrepl_swap_test as sw
        if not sw.probe():
            self.skipTest('no osa_day_reader_probe (a test tool: cmake --build B --target osa_day_reader_probe)')
        import re
        self.build()
        d = sw.find_day_dir(self.out)
        self.assertTrue(d, 'no learn day')
        last = sw.read_across_a_swap(self, ['store', 'learn', d, DAY], d)
        m = re.match(r'objects (\d+) last ok reopens (\d+)$', last)
        self.assertTrue(m and int(m.group(1)) > 0 and int(m.group(2)) >= 1, last)


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_learn_db not built')
class TestExport(LearnDbTest):
    def test_roundtrip_identical(self):
        self.build()
        r = self.run_bin('--roundtrip', DAY)
        self.assertIn('identical', r.stdout)

    def test_import_gives_the_same_day(self):
        self.build()
        text = self.export_text()
        f = self.tmp / 'test_exports' / 'copy.txt'
        f.write_text(text)
        into = self.out / 'imported'
        self.run_bin('--import', DAY, '--from', str(f), '--into', str(into))
        # the imported folder read back through a day root
        root = self.out / 'root2' / DAY[:4] / DAY[5:7]
        root.mkdir(parents=True)
        os.rename(into, root / DAY[8:])
        r = subprocess.run([str(BIN), '--export', DAY, '--to', str(self.tmp / 'test_exports' / 'again.txt'),
                            '--out', str(self.out / 'root2'), '--data', str(self.data)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.tmp / 'test_exports' / 'again.txt').read_text(), text)

    def test_tampered_export_refused(self):
        self.build()
        text = self.export_text().replace('ZZWIN', 'ZZWIM', 1)
        f = self.tmp / 'test_exports' / 'bad.txt'
        f.write_text(text)
        r = self.run_bin('--import', DAY, '--from', str(f), '--into', str(self.out / 'x'), check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('checksum', r.stderr)
        with self.assertRaises(reader.ExportError):
            reader.LearnDay.parse(text)

    def test_allow_list(self):
        self.build()
        for bad in (self.tmp / 'elsewhere.txt', self.tmp / 'test_exports' / 'screeners' / 'x.txt'):
            r = self.run_bin('--export', DAY, '--to', str(bad), check=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn('refused', r.stderr)
            self.assertFalse(bad.exists())
        r = self.run_bin('--import', DAY, '--from', str(self.tmp / 'x'), '--into', str(self.tmp / 'not_allowed'),
                         check=False)
        self.assertIn('refused', r.stderr)

    def test_written_once(self):
        self.build()
        r1 = self.run_bin('--export', DAY).stdout
        r2 = self.run_bin('--export', DAY).stdout
        self.assertEqual(r1.split()[0], r2.split()[0])                  # unchanged: the same file
        self.make_day(DAY, 'ZZWIN', 'ZZLOS', 'chased the high')
        self.run_bin('--build', DAY, '--rebuild')
        r3 = self.run_bin('--export', DAY).stdout
        self.assertTrue(r3.split()[0].endswith('.v2.txt'))

    def test_review_hook(self):
        r = self.run_bin('--review', DAY)
        rep = json.loads(r.stdout)
        self.assertEqual((rep['check'], rep['roundtrip']), ('sound', 'identical'))
        self.assertTrue(Path(rep['export']).exists())


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_learn_db not built')
class TestAcrossDays(LearnDbTest):
    def test_similar_losses(self):
        self.make_day(DAY2, 'ZZWN2', 'ZZLS2', 'gap through the stop')
        self.build(DAY)
        self.build(DAY2)
        d1 = reader.LearnDay.parse(self.export_text(DAY))
        d2 = reader.LearnDay.parse(self.export_text(DAY2))
        l1 = d1.of('LossReview')[0]
        l2 = d2.of('LossReview')[0]
        self.assertEqual(l2.similar, [l1.event_id])
        self.assertEqual(len(l2.similar_dist), 1)
        self.assertEqual((l2.same_cause_count, l2.same_cause_pnl), (1, -110.0))
        self.assertIn('Same cause 1 time(s) before', l2.narrative)
        self.assertEqual(l2.refs('similar'), [('@', l1.event_id)])     # outside the day: by event id

    def test_torn_ledger_line(self):
        p = self.data / 'trading/webull/paper' / (DAY + '.jsonl')
        with open(p, 'a') as f:
            f.write('{"time": "%sT11:00:00", "event": "entry_levels", "ticker": "ZZTOR' % DAY)
        rep = self.build()
        self.assertEqual(rep['objects']['Decision'], 4)


def nan(v):
    return isinstance(v, float) and v != v


V1_EXPORT = HERE / 'testdata' / 'v1_2026-11-05.txt'    # the synthetic day as the 11/09 binary (body v1) exported it


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_learn_db not built')
class TestMissingValues(LearnDbTest):
    """A value the source did not give is NaN + its name on the object's missing list (body v2), never a 0."""

    def test_list_pick_missing_columns_and_empty_cells(self):
        hist = self.data / 'screeners/sip/reports/archive/history'
        (hist / ('sip_candidates_%s_093004.csv' % DAY.replace('-', ''))).write_text(
            'Ticker,SIP_Score,Action,Close,Change,Gap,Entry,Stop,Target_1,Target_2,Company,Reward_Risk\n'
            'ZZRUN,82,WATCH,9.9,0.15,,9.9,9.6,10.1,10.4,Runner Co,\n'          # empty cells: not available
            'SOXL,70,WATCH,30,0.05,0,30,29,31,32,Direxion Daily Semiconductor Bull 3X Shares,0\n')  # real zeros
        self.build()
        d = reader.LearnDay.parse(self.export_text())
        picks = {(p.list, p.ticker): p for p in d.of('ListPick')}
        run, soxl = picks[('candidates', 'ZZRUN')], picks[('candidates', 'SOXL')]
        self.assertTrue(nan(run.gap_pct) and nan(run.reward_risk))
        self.assertIn('gap_pct', run.missing)
        self.assertIn('reward_risk', run.missing)
        self.assertFalse(run.known('reward_risk'))
        self.assertEqual((soxl.gap_pct, soxl.reward_risk), (0.0, 0.0))     # a real 0 stays a known 0
        self.assertTrue(soxl.known('gap_pct') and soxl.known('reward_risk'))
        self.assertIn('rsi14', soxl.missing)                                 # no RSI_14 column in the list
        self.assertIn('Not available:', run.narrative)
        self.assertIn('reward / risk', run.narrative)
        nv = picks[('top10', 'NVDA')]
        self.assertTrue(nan(nv.reward_risk))                                 # the top 10 file has no Reward_Risk
        self.assertTrue(nv.known('price') and nv.known('score'))
        self.assertNotIn('price', nv.missing)

    def test_snapshots_and_loss_review(self):
        rows = [loss_review(DAY, 'ZZLOS', 'gap through the stop')]
        del rows[0]['tech_entry']['rsi14_5m']
        jl(self.data / 'journal/losses' / (DAY + '.jsonl'), rows)
        self.build()
        d = reader.LearnDay.parse(self.export_text())
        lr = d.of('LossReview')[0]
        self.assertTrue(nan(lr.rsi14))
        self.assertEqual(lr.missing, ['rsi14'])
        self.assertIn('RSI not available', lr.narrative)
        rsi = [a.split('|') for a in lr.avoidance if a.startswith('refuse entries with the 5m RSI')][0]
        self.assertEqual((rsi[1], rsi[2]), ('nan', '0'))                     # not known: never fires
        snaps = d.of('SetupSnapshot')
        rev = [s for s in snaps if s.source == 'loss_review'][0]
        for m in ('rsi14', 'sma50', 'ma200', 'psar', 'spy_vs_vwap_pct'):     # not in the review / no SPY bars
            self.assertIn(m, rev.missing)
            self.assertFalse(rev.known(m))
        self.assertAlmostEqual(rev.ema9, 4.1)
        self.assertTrue(rev.known('ema9') and rev.known('price'))
        self.assertIn('RSI not available', rev.narrative)
        self.assertIn('Not available:', rev.narrative)
        none = [s for s in snaps if s.source == 'none']
        self.assertTrue(none)
        self.assertTrue(all('rsi14' in s.missing and nan(s.rsi14) for s in none))
        self.assertEqual(self.run_bin('--check', DAY).stdout.strip(), 'sound')
        self.assertIn('identical', self.run_bin('--roundtrip', DAY).stdout)  # NaN exports and imports bit for bit

    def test_similarity_skips_unknown_terms(self):
        self.make_day(DAY2, 'ZZWN2', 'ZZLS2', 'gap through the stop')
        rows = [loss_review(DAY2, 'ZZLS2', 'gap through the stop')]
        rows[0]['tech_entry']['rsi14_5m'] = None                             # null = not available
        jl(self.data / 'journal/losses' / (DAY2 + '.jsonl'), rows)
        self.build(DAY)
        self.build(DAY2)
        l2 = reader.LearnDay.parse(self.export_text(DAY2)).of('LossReview')[0]
        self.assertIn('rsi14', l2.missing)
        # the same setup but for the RSI it does not have: distance 0 (as a 0 RSI it was 82 / 15 = 5.47)
        self.assertEqual(l2.similar_dist, ['0.0000'])


@unittest.skipUnless(BIN.exists() and V1_EXPORT.exists(), 'cpp/bin/osa_learn_db not built')
class TestVersion1Days(LearnDbTest):
    """A day exported before 11/10 (body v1, no missing lists) still imports, checks and exports byte-identical."""

    def test_v1_export_imports_and_exports_the_same(self):
        text = V1_EXPORT.read_text()
        self.assertNotIn('missing=', text)
        f = self.tmp / 'test_exports' / 'v1.txt'
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        into = self.out / DAY[:4] / DAY[5:7] / DAY[8:]
        self.run_bin('--import', DAY, '--from', str(f), '--into', str(into))
        self.assertEqual(self.run_bin('--check', DAY).stdout.strip(), 'sound')
        self.assertEqual(self.export_text(), text)                          # read back as v1, written as v1
        self.assertIn('identical', self.run_bin('--roundtrip', DAY).stdout)
        d = reader.LearnDay.parse(text)
        self.assertTrue(all(not hasattr(o, 'missing') for o in d.objects))

    def test_v1_day_in_the_similarity(self):
        f = self.tmp / 'test_exports' / 'v1.txt'
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(V1_EXPORT.read_text())
        self.run_bin('--import', DAY, '--from', str(f), '--into', str(self.out / DAY[:4] / DAY[5:7] / DAY[8:]))
        self.make_day(DAY2, 'ZZWN2', 'ZZLS2', 'gap through the stop')
        self.build(DAY2)                                                     # a v2 day reads the v1 day's loss
        l2 = reader.LearnDay.parse(self.export_text(DAY2)).of('LossReview')[0]
        self.assertEqual(len(l2.similar), 1)
        self.assertEqual(l2.similar_dist, ['0.0000'])
        self.assertEqual(l2.same_cause_count, 1)


if __name__ == '__main__':
    unittest.main()

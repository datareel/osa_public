# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP Trader Trades (osa_sip/trades_app.py, the DEV port of PROD's cpp/osa_trades): python3 -m unittest tests.test_trades_app
The expected --dump CSV below is what PROD's `osa_trades --dump --data=<fixture>` printed for this fixture (11/23/2026,
byte for byte the same as this port). The trader controls are checked by their command line only: nothing is run.
The window test needs an X display (DISPLAY); it is skipped without one.
"""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import trades_app as T  # noqa: E402

D1, D2 = '2026-11-19', '2026-11-20'


def placed(t, ticker, leg, side, qty, price, kind='LIMIT', purpose='entry', day=D1):
    return {'time': f'{day}T{t}', 'event': 'placed', 'intent': {
        'ticker': ticker, 'leg': leg, 'side': side, 'order_type': kind, 'quantity': qty,
        'client_order_id': f"osa{day[2:4]}{day[5:7]}{day[8:]}{ticker}{leg}",
        'limit_price': price if kind == 'LIMIT' else None, 'stop_price': price if kind == 'STOP_LOSS' else None,
        'purpose': purpose, 'session': 'ALL'}}


def status(t, ticker, leg, st, qty=0, price=0, day=D1):
    return {'time': f'{day}T{t}', 'event': 'status', 'ticker': ticker,
            'client_order_id': f"osa{day[2:4]}{day[5:7]}{day[8:]}{ticker}{leg}", 'status': st,
            'filled_qty': qty, 'filled_price': price}


def write_fixture(root: Path) -> None:
    mode = root / 'trading/webull/paper'
    mode.mkdir(parents=True, exist_ok=True)
    d1 = [
        {'time': f'{D1}T07:00:00', 'event': 'start_of_day', 'settled_cash': 10000},
        {'time': f'{D1}T07:01:00', 'event': 'goal', 'day_target': 250, 'target': 1250, 'remaining': 1000},
        {'time': f'{D1}T07:05:00', 'event': 'entry_mode', 'ticker': 'AAA', 'mode': 'full',
         'reads': {'Entry_State': 'Pullback', 'Intraday_Last': 2.1}, 'levels': {'Stop_Exit': 1.9, 'Sell_Target_1': 2.3,
                                                                                 'Sell_Target_2': 2.5, 'Direction': 'long'}},
        {'time': f'{D1}T07:05:00', 'event': 'exit_mode', 'ticker': 'AAA', 'mode': 'runner'},
        placed('07:05:01', 'AAA', 'b1', 'BUY', 500, 2.0),
        status('07:06:00', 'AAA', 'b1', 'PARTIALLY_FILLED', 200, 2.0),
        status('07:07:00', 'AAA', 'b1', 'FILLED', 500, 2.01),
        placed('07:07:05', 'AAA', 'x1t', 'SELL', 250, 2.3, purpose='exit'),
        placed('07:07:05', 'AAA', 'x2t', 'SELL', 250, 2.5, purpose='exit'),
        placed('07:07:05', 'AAA', 'x1s', 'SELL', 500, 1.9, 'STOP_LOSS', 'exit'),
        status('09:45:00', 'AAA', 'x1t', 'FILLED', 250, 2.3),
        {'time': f'{D1}T09:50:00', 'event': 'replaced', 'ticker': 'AAA',
         'client_order_id': 'osa261119AAAx2t', 'limit_price': 2.45},
        status('10:15:00', 'AAA', 'x2t', 'FILLED', 250, 2.45),
        {'time': f'{D1}T10:00:00', 'event': 'slot_entry', 'ticker': 'BBB', 'slot': 'surge', 'ratio': 3.2, 'source': 'tape'},
        {'time': f'{D1}T10:00:01', 'event': 'entry_mode', 'ticker': 'BBB', 'mode': 'scale_in'},
        placed('10:00:02', 'BBB', 'b1', 'BUY', 1000, 1.5),
        status('10:00:30', 'BBB', 'b1', 'FILLED', 1000, 1.5),
        status('10:40:00', 'BBB', 'x1s', 'FILLED', 1000, 1.37),        # placed before the file: leg from the id
        'not json at all',
        '{"time": "2026-11-19T10:41:00", "event": "cash", "value": NaN}',
        placed('11:00:00', 'CCC', 'b1', 'BUY', 300, 3.0),
        placed('11:00:00', 'CCC', 'b2', 'BUY', 300, 2.9),
        status('11:05:00', 'CCC', 'b1', 'FILLED', 300, 3.0),
        {'time': f'{D1}T11:06:00', 'event': 'cancel_requested', 'ticker': 'CCC',
         'client_order_id': 'osa261119CCCb2', 'reason': 'stale'},
        {'time': f'{D1}T15:30:00', 'event': 'kill', 'reason': 'daily loss'},
        placed('15:55:00', 'CCC', 'xf', 'SELL', 300, 3.1, purpose='flatten'),
        status('15:55:10', 'CCC', 'xf', 'FILLED', 300, 3.1),
        {'time': f'{D1}T15:56:00', 'event': 'flattened', 'reason': 'end of day'},
        {'time': f'{D1}T15:57:00', 'event': 'goal', 'day_target': 250, 'target': 1250, 'remaining': 900, 'stop': 'day goal met'},
    ]
    d2 = [
        {'time': f'{D2}T09:31:00', 'event': 'news_entry', 'ticker': 'DDD', 'book': 'news'},
        placed('09:31:05', 'DDD', 'b1', 'BUY', 100, 10.0, day=D2),
        status('09:32:00', 'DDD', 'b1', 'FILLED', 100, 10.0, day=D2),
        placed('09:32:05', 'DDD', 'x1s', 'SELL', 100, 9.5, 'STOP_LOSS', 'exit', day=D2),
        {'time': f'{D2}T16:30:00', 'event': 'entry_mode', 'ticker': 'EEE', 'mode': 'full'},
        placed('16:30:01', 'EEE', 'b1', 'BUY', 50, 4.0, day=D2),
        status('16:31:00', 'EEE', 'b1', 'FILLED', 50, 4.0, day=D2),
        placed('16:31:05', 'EEE', 'x1s', 'SELL', 50, 3.8, 'STOP_LOSS', 'exit', day=D2),
        status('16:50:00', 'EEE', 'x1s', 'FILLED', 50, 3.8, day=D2),
    ]
    for day, recs in ((D1, d1), (D2, d2)):
        (mode / f'{day}.jsonl').write_text(''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in recs))
    (mode / f'{D2}_short.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in [
        placed('10:00:00', 'SSS', 'b1', 'BUY', 10, 5.0, day=D2), status('10:01:00', 'SSS', 'b1', 'FILLED', 10, 5.0, day=D2)]))
    q = root / 'screeners/sip/quotes'
    q.mkdir(parents=True, exist_ok=True)
    (q / f'{D2}.csv').write_text('Time,Ticker,Price,Volume\n2026-11-20T09:40:00,DDD,10.20,100\n'
                                 '2026-11-20T10:00:00,DDD,10.50,100\n')


# PROD osa_trades --dump on the fixture (all days; --side=short)
CPP_DUMP = """Day,Ticker,Session,Entry,Exit_Mode,Result,Net,Net_Pct,Shares,Cost,Avg_Buy,Avg_Sell,Exits
2026-11-19,AAA,Pre-market,full,runner,Win,182.50,0.18159,500,1005.00,2.0100,2.3750,"T1, T2"
2026-11-19,BBB,Day · SLOT SURGE,scale_in,,Loss,-130.00,-0.08667,1000,1500.00,1.5000,1.3700,stop
2026-11-19,CCC,Day,,,Win,30.00,0.03333,300,900.00,3.0000,3.1000,flatten
2026-11-20,DDD,Day · NEWS BOOK,,,Open,0.00,0.00000,100,1000.00,10.0000,,
2026-11-20,EEE,After hours,full,,Loss,-10.00,-0.05000,50,200.00,4.0000,3.8000,stop
"""
CPP_DUMP_SHORT = """Day,Ticker,Session,Entry,Exit_Mode,Result,Net,Net_Pct,Shares,Cost,Avg_Buy,Avg_Sell,Exits
2026-11-20,SSS,Day,,,Open,0.00,0.00000,10,50.00,5.0000,,
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_fixture(self.root)
        # DEV's cores ($OSA_DEV_DATA/cores since 12/04/2026): the scratch main root here, as production's layout
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.root)})
        _dev.start()
        self.addCleanup(_dev.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def state(self, day, clock=20 * 3600):
        ts = T.TradesState()
        ts.clock = lambda: clock
        ts.today = lambda: D2
        ts.src.open(str(self.root), 'webull', 'paper', day)
        ts.rebuild()
        return ts


class Numbers(unittest.TestCase):
    def test_money_and_round(self):
        self.assertEqual(T.money(1234.5), '$1,234.50')
        self.assertEqual(T.money(-1234.5, True), '-$1,234.50')
        self.assertEqual(T.money(0, True), '$0.00')
        self.assertEqual(T.money(12.3, True), '+$12.30')
        self.assertEqual(T.money(2500000, True), '+$2.50M')
        self.assertEqual(T.c_round(2.5), 3.0)
        self.assertEqual(T.c_round(-2.5), -3.0)
        self.assertEqual(T.axis_money(-12000), '-$12K')
        self.assertEqual(T.nice_step(130, 4), 50)

    def test_clock(self):
        self.assertEqual(T.clock_seconds('2026-10-29T09:35:52.123-04:00'), 9 * 3600 + 35 * 60 + 52)
        self.assertEqual(T.clock_seconds('2026-10-29'), -1)
        self.assertEqual(T.clock_text(-1), '--:--')
        self.assertEqual(T.clock_text(3725, False), '01:02')
        self.assertEqual(T.session_name(9 * 3600 + 1799), 'Pre-market')
        self.assertEqual(T.session_name(16 * 3600), 'After hours')
        self.assertEqual(T.held_for(0, 3900), '1h 5m')
        self.assertEqual(T.week_start('2026-11-20'), '2026-11-16')


class Dump(Base):
    def run_dump(self, **kw):
        out, err = io.StringIO(), io.StringIO()
        rc = T.dump(str(self.root), 'webull', 'paper', out=out, err=err, **kw)
        return rc, out.getvalue(), err.getvalue()

    def test_dump_matches_prod(self):
        self.assertEqual(self.run_dump(), (0, CPP_DUMP, ''))
        self.assertEqual(self.run_dump(side='short'), (0, CPP_DUMP_SHORT, ''))

    def test_dump_one_day_and_missing_day(self):
        rc, out, _ = self.run_dump(day=D1)
        self.assertEqual(rc, 0)
        self.assertEqual(out.count('\n'), 4)
        rc, out, err = self.run_dump(day='2026-11-21')
        self.assertEqual((rc, out.count('\n'), err), (1, 1, 'ERROR - No trader file for 2026-11-21\n'))

    def test_main_dump(self):
        import contextlib
        import osa_trades_app
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = osa_trades_app.main(['--dump', f'--data={self.root}', '--mode=paper'])
        self.assertEqual((rc, out.getvalue()), (0, CPP_DUMP))

    def test_days_and_core(self):
        self.assertEqual(T.trader_days(str(self.root), 'webull', 'paper'), [D2, D1])
        self.assertEqual(T.trader_days(str(self.root), 'webull', 'paper', 'short'), [D2])
        cores = T.load_cores(str(self.root))
        self.assertEqual([c.label() for c in cores], ['public (production, paper)'])
        (self.root / 'cores/dev1').mkdir(parents=True)
        (self.root / 'cores/registry.json').write_text(json.dumps({'production': 'public', 'cores': {'public': {}, 'dev1': {}}}))
        c = T.find_core(str(self.root), 'dev1')
        self.assertEqual((c.label(), c.root), ('dev1 (dev, virtual)', f"{self.root}/cores/dev1"))
        opt = T.resolve_options(str(self.root), 'dev1')
        self.assertEqual((opt['mode'], opt['root']), ('virtual', f"{self.root}/cores/dev1"))


class Model(Base):
    def test_lanes(self):
        d = T.load_trader_day(str(self.root), 'webull', 'paper', D1)
        lanes = {ln.ticker: ln for ln in d.lanes}
        self.assertEqual(list(lanes), ['AAA', 'BBB', 'CCC'])
        aaa = lanes['AAA']
        self.assertEqual(aaa.levels['Stop_Exit'], 1.9)
        self.assertEqual(aaa.find_order('osa261119AAAx2t').versions, 2)
        self.assertEqual(aaa.find_order('osa261119AAAx1s').working(), True)
        self.assertEqual(lanes['BBB'].orders[1].leg, 'x1s')
        self.assertEqual(lanes['CCC'].find_order('osa261119CCCb2').cancel_reason, 'stale')
        self.assertEqual(d.kill_reason, 'daily loss')
        s = T.summarize(D1, d, T.day_trades(D1, d))
        self.assertEqual((s.trades, s.wins, s.closed, s.net, s.orders), (3, 2, 3, 82.5, 9))
        self.assertEqual(s.note, 'kill switch 15:30: daily loss; AGBRF: day goal met; flattened')

    def test_cards_tables_equity(self):
        ts = self.state(D2, clock=12 * 3600)
        cards = T.header_cards(ts)       # the whole file counts (C++ Build(-1)): EEE's -10 at 16:50 too
        self.assertEqual(cards[0]['value'], '+$40.00 today')        # DDD 100 held, quote 10.50 over 10.00
        self.assertEqual(cards[0]['lines'][0], 'closed -$10.00, open +$50.00, quotes 10:00')
        self.assertEqual(cards[1]['value'], '1 position')
        self.assertEqual(cards[2]['lines'], ['0 buys ($0.00)', '1 exits (targets and stops)'])
        self.assertEqual((cards[3]['label'], cards[3]['value']), ('Week of 2026-11-16', '+$72.50'))
        self.assertEqual(cards[4]['lines'][0], '5 trades, 2 won of 4 closed')
        t = T.table_rows(ts)
        self.assertEqual(t['open'][0][0][:8], ['DDD', 'Day · NEWS BOOK', '100', '10.00', '10.50', '10:00', '+$50.00', '+5.00%'])
        self.assertEqual(t['open'][0][0][11], 'x1s 100 @ 9.50')
        self.assertEqual(t['open'][0][0][12], '2h 28m')
        self.assertEqual([r[0] for r in t['working'][0]], ['DDD'])
        self.assertEqual(len(t['all'][0]), 5)
        self.assertEqual(t['days'][0][0][:6], [D2, '2', '0', '0%', '-$10.00', '+$72.50'])
        self.assertEqual(t['days'][1], ['down', 'up'])
        eq = ts.equity
        self.assertEqual((eq[0].secs, eq[-1].secs), (9 * 3600 + 31 * 60, 12 * 3600))
        at = {p.secs: p for p in eq}
        self.assertAlmostEqual(at[9 * 3600 + 35 * 60].total, 0.0)   # no quote yet: the fill price
        self.assertAlmostEqual(at[9 * 3600 + 41 * 60].total, 20.0)
        self.assertAlmostEqual(at[12 * 3600].total, 50.0)

    def test_tail_reads_growth(self):
        src = T.TraderSource()
        src.open(str(self.root), 'webull', 'paper', D2)
        n = len(src.events)
        path = self.root / 'trading/webull/paper' / f'{D2}.jsonl'
        with open(path, 'a') as f:
            f.write(json.dumps(status('17:00:00', 'DDD', 'x1s', 'FILLED', 100, 9.5, day=D2)))
        self.assertTrue(src.poll() is False or len(src.events) == n)   # no newline yet: not read
        with open(path, 'a') as f:
            f.write('\n')
        self.assertTrue(src.poll())
        self.assertEqual(len(src.events), n + 1)


class Controls(unittest.TestCase):
    def test_trader_commands(self):
        home = '/x/osa_public'
        kill = T.trader_command(home, T.TRADER_ACTIONS[0], 'paper', '')
        self.assertEqual(kill['argv'], [f'{home}/automate/osa_trader.sh', 'kill', '--mode', 'paper', '--reason',
                                        'human: monitor'])
        self.assertIn('Account: WeBull paper', kill['text'])
        self.assertIn('Command:\n/x/osa_public/automate/osa_trader.sh kill --mode paper --reason "human: monitor"', kill['text'])
        flat = T.trader_command(home, T.TRADER_ACTIONS[1], 'live', 'halt', api='alpaca', core='dev1')
        self.assertEqual(flat['argv'][1:], ['kill', '--core', 'dev1', '--api', 'alpaca', '--mode', 'live', '--flatten',
                                            '--reason', 'human: halt'])
        self.assertIn('Account: core dev1: Alpaca LIVE (real money)', flat['text'])
        self.assertEqual(T.trader_command(home, T.TRADER_ACTIONS[2], 'paper', 'x')['argv'][1:], ['flatten', '--mode', 'paper'])
        self.assertEqual(T.trader_command(home, T.TRADER_ACTIONS[3], 'dry_run', '')['argv'][1:], ['unkill', '--mode', 'dry_run'])
        every = T.trader_command(home, T.TRADER_ACTIONS[4], 'paper', '', api='alpaca')
        self.assertEqual(every['argv'][1:], ['kill', '--reason', 'human: monitor'])
        self.assertEqual((every['target'], every['mode']), ('every mode of every broker', 'all'))
        self.assertEqual(T.trader_command(home, T.TRADER_ACTIONS[5], 'paper', '')['argv'][1:], ['unkill'])

    def test_human_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            hdir = T.human_dir(tmp, 'webull', 'paper')
            doc = T.load_human_controls(hdir, '2026-11-23')
            self.assertEqual(T.human_summary(doc), 'none')
            doc['pause_entries']['pre'] = True
            doc['tickers']['IOVA'] = {'block': True, 'size_factor': 0.5, 'buy_offset_pct': -1.0}
            self.assertEqual(T.save_human_controls(hdir, doc), '')
            back = T.load_human_controls(hdir, '2026-11-23')
            self.assertEqual(T.human_summary(back), 'entries paused: pre\nIOVA: blocked, size x0.5, buy -1.0%')
            self.assertEqual(json.loads(Path(hdir, 'controls.json').read_text())['by'], 'osa_monitor')
            self.assertEqual(T.load_human_controls(hdir, '2026-11-24')['tickers'], {})    # another day: none
            cid, err = T.write_human_command(hdir, 'IOVA', 'reprice_buy', 'r', {'order': 'osaX', 'price': 1.5})
            self.assertEqual(err, '')
            cmd = json.loads(Path(hdir, 'commands', cid + '.json').read_text())
            self.assertEqual((cmd['action'], cmd['order'], cmd['price'], cmd['by']), ('reprice_buy', 'osaX', 1.5, 'osa_monitor'))
            self.assertTrue(cid.startswith('h') and 'IOVAr' in cid)
            # the trader's own reader takes the file
            from osa_sip.broker import human
            import datetime
            c = human.HumanControls.load(Path(tmp, 'trading/webull/paper'), datetime.date(2026, 11, 23))
            self.assertEqual((c.pause, c.tickers['IOVA'].size_factor), ({'pre': True}, 0.5))
            self.assertTrue(T.append_human_action(tmp, {'action': 'x'}))
            self.assertTrue(Path(tmp, 'db/monitor/human_actions.jsonl').exists())

    def test_kill_text_and_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp, 'KILL_paper')
            self.assertEqual(T.kill_text(T.read_kill_file(str(p))), 'clear')
            p.write_text(json.dumps({'reason': 'loss', 'time': '2026-11-23T10:05:00', 'auto_reset_at': None}))
            self.assertEqual(T.kill_text(T.read_kill_file(str(p))), 'TRIPPED 10:05: loss [manual, clear by hand]')
        ev = T.parse_trader_event(json.dumps({'time': '2026-11-23T10:00:05', 'event': 'human', 'ticker': 'IOVA',
                                              'id': 'h1', 'action': 'sell_now', 'status': 'done', 'result': 'sold 10'}), 1)
        rows = T.command_rows([('h2', 'ABC', 'cancel_buys', '2026-11-23T10:01:00')], [ev])
        self.assertEqual(rows, [('10:00', 'IOVA', 'sell_now', 'done: sold 10'),       # C++ order: the ledger's after
                                ('10:01', 'ABC', 'cancel_buys', 'sent, waiting for the trader')])


@unittest.skipUnless(os.environ.get('DISPLAY'), 'needs an X display (a headless mutter)')
class Window(Base):
    def test_window(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, 'python/osa_sip/osa_sip/broker').mkdir(parents=True)
            Path(home, 'python/osa_sip/osa_sip/broker/human.py').write_text('')
            opt = T.resolve_options(str(self.root), '', 'paper', day=D2, osa_home=home)
            app = T.App(opt)
            try:
                app.win.withdraw()
                app.win.update()
                app.paint()
                self.assertEqual(app.win.title(), f'{T.TITLE} - paper - {D2}')
                self.assertEqual(app.book.tab(0, 'text'), 'Open positions (1)')
                self.assertEqual(app.book.tab(3, 'text'), 'All trades (5)')
                self.assertEqual(app.win.winfo_class(), T.WM_CLASS.capitalize())
                self.assertTrue(app.control.human_ok)
                self.assertGreater(len(app.header.find_all()), 10)
                app.charts.delete('all')
                T.draw_charts(T.Painter(app.charts, app.pal), 1400, T.CHART_HEIGHT, app.ts)
                self.assertGreater(len(app.charts.find_all()), 40)
                self.assertIn('WeBull paper: clear', app.control.mode_kill.cget('text'))
            finally:
                app.close()


if __name__ == '__main__':
    unittest.main()

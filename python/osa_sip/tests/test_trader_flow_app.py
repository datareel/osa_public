# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP Trader Flow (osa_sip/trader_flow_app.py, the DEV port of PROD's osa_trader_flow):
python3 -m unittest tests.test_trader_flow_app

Offline, on a made-up ledger in a temp dir. The --dump text is the one PROD's `osa_trader_flow --dump` prints for
the same files (checked against the PROD binary when the port was made). The trader is never run: the control tests
check the command lines it would run (through a fake runner) and the files it writes in the temp dir.
The window test needs an X display (DISPLAY, e.g. a headless mutter); it is skipped without one.
"""
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import trader_flow_app as F  # noqa: E402
from osa_sip.broker import human  # noqa: E402

DAY = '2026-11-02'
CLOCK = datetime.datetime(2026, 11, 2, 10, 30, 0)


def write(path: Path, records) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in records))


def t(clock: str) -> str:
    return f'{DAY}T{clock}'


def placed(clock, ticker, leg, side, qty, price, kind='LIMIT', purpose='entry', combo='NORMAL'):
    return {'time': t(clock), 'event': 'placed', 'intent': {
        'ticker': ticker, 'leg': leg, 'side': side, 'order_type': kind, 'quantity': qty,
        'client_order_id': f'osa261102{ticker}{leg}', 'limit_price': price if kind == 'LIMIT' else None,
        'stop_price': price if kind == 'STOP_LOSS' else None, 'purpose': purpose, 'session': 'CORE',
        'combo_type': combo}}


def status(clock, ticker, leg, st, qty=0, price=None):
    return {'time': t(clock), 'event': 'status', 'ticker': ticker, 'client_order_id': f'osa261102{ticker}{leg}',
            'status': st, 'filled_qty': qty, 'filled_price': price}


def ledger():
    return [
        {'time': t('04:00:05'), 'event': 'start_of_day', 'settled_cash': 10000.0},
        {'time': t('04:00:05'), 'event': 'cash', 'settled': 10000.0, 'unsettled': 0.0, 'spendable': 10000.0,
         'working_buys': 0, 'bought_today': 0, 'sold_today': 0},
        {'time': t('04:00:06'), 'event': 'cycle_ok'},
        {'time': t('04:01:00'), 'event': 'goal', 'period': 'weekly', 'session': 'pre', 'today_pnl': 0,
         'period_pnl': -120.5, 'remaining': 5120.5, 'day_target': 1250.0, 'target': 5000.0, 'entries_today': 0,
         'entries_left': 10, 'risk_per_trade': 500.0},
        {'time': t('04:01:00'), 'event': 'refused', 'ticker': 'MEDS', 'reason': 'step2 score 20 < 50'},
        {'time': t('04:06:00'), 'event': 'refused', 'ticker': 'MEDS', 'reason': 'step2 score 20 < 50'},
        {'time': t('04:11:00'), 'event': 'refused', 'ticker': 'MEDS', 'reason': 'no break of the session high 1.85'},
        {'time': t('07:00:00'), 'event': 'entry_mode', 'ticker': 'IOVA', 'mode': 'scale_in',
         'reads': {'Entry_State': 'Runner pullback (+12%)', 'Intraday_Last': 2.51}},
        {'time': t('07:00:00'), 'event': 'entry_levels', 'ticker': 'IOVA',
         'levels': {'Buy_Start': 2.5, 'Add_Price': 2.4, 'Stop_Exit': 2.3, 'Sell_Target_1': 2.8, 'Sell_Target_2': 3.1,
                    'Reward_Risk': 1.5, 'Direction': 'up'}},
        placed('07:00:01', 'IOVA', 'b1', 'BUY', 400, 2.5),
        placed('07:00:01', 'IOVA', 'b2', 'BUY', 200, 2.4),
        {'time': t('07:10:00'), 'event': 'replaced', 'ticker': 'IOVA', 'client_order_id': 'osa261102IOVAb1',
         'limit_price': 2.52},
        status('07:12:00', 'IOVA', 'b1', 'FILLED', 400, 2.52),
        {'time': t('07:12:30'), 'event': 'cancel_requested', 'ticker': 'IOVA', 'client_order_id': 'osa261102IOVAb2',
         'reason': 'first leg filled'},
        status('07:12:31', 'IOVA', 'b2', 'CANCELLED'),
        {'time': t('07:12:40'), 'event': 'exit_mode', 'ticker': 'IOVA', 'mode': 'split'},
        placed('07:12:41', 'IOVA', 'x1t', 'SELL', 200, 2.8, purpose='exit'),
        placed('07:12:41', 'IOVA', 'x1s', 'SELL', 400, 2.3, kind='STOP_LOSS', purpose='exit'),
        status('08:00:00', 'IOVA', 'x1t', 'FILLED', 200, 2.8),
        {'time': t('08:00:00'), 'event': 'cycle_ok'},
        {'time': t('08:30:00'), 'event': 'error', 'message': 'quote timeout', 'error_class': 'Timeout', 'counts': False},
        {'time': t('09:00:00'), 'event': 'error', 'message': 'broker 500'},
        # TDOC: placed, filled, sold out (closed, a winner)
        placed('09:40:00', 'TDOC', 'b1', 'BUY', 100, 7.0),
        status('09:41:00', 'TDOC', 'b1', 'FILLED', 100, 7.0),
        placed('09:41:05', 'TDOC', 'xs', 'SELL', 100, 7.5, purpose='exit'),
        status('10:05:00', 'TDOC', 'xs', 'FILLED', 100, 7.42),
        # NUWE: a status of an order placed before the file started, then under its stop
        status('09:50:00', 'NUWE', 'b1', 'PARTIAL_FILLED', 50, 3.0),
        {'time': t('10:00:00'), 'event': 'ext_stop', 'ticker': 'NUWE', 'last': 2.7, 'stop': 2.8, 'session': 'regular'},
        # SURG: a surge slot, working buy
        {'time': t('10:10:00'), 'event': 'slot_entry', 'ticker': 'SURG', 'slot': 'surge', 'ratio': 4.25,
         'source': 'alpaca'},
        placed('10:10:01', 'SURG', 'b1', 'BUY', 300, 1.11, combo='OTO'),
        {'time': t('10:12:00'), 'event': 'human', 'ticker': 'SURG', 'id': 'h1', 'action': 'cancel_buys',
         'status': 'done', 'result': 'cancelled 1'},
        {'time': t('10:12:00'), 'event': 'reject', 'ticker': 'BADX', 'side': 'BUY', 'code': 'NO_BP'},
        {'time': t('10:15:00'), 'event': 'depth_sample', 'ticker': 'IOVA', 'bids': [1]},
        {'time': t('10:20:00'), 'event': 'kill', 'reason': 'human: news'},
        {'time': t('10:21:00'), 'event': 'flattened', 'reason': 'kill --flatten'},
        {'time': t('10:21:00'), 'event': 'human_controls', 'controls': {'pause_entries': ['all']}},
        '{"time": "2026-11-02T10:22:00", "event": "torn',
        '',
        '[1, 2]',
    ]


QUOTES = ['Time,Ticker,Price,Volume', f'{DAY}T09:00:00.1-05:00,IOVA,2.60,100', f'{DAY}T10:00:00.1-05:00,IOVA,2.70,200',
          f'{DAY}T10:01:00.1-05:00,NUWE,2.75x,10', 'bad line']

# The PROD binary's --dump of this ledger (cpp/bin/osa_trader_flow --dump --data=TMP --day=2026-11-02)
DUMP = (
    'paper 2026-11-02: 36 events to 10:21:00, 6 tickers, 2 cycles, 2 errors (1 counted), KILL 10:20:00 human: news, flattened 10:21:00\n'
    'goal: today $0.00, period -$120.50, remaining $5,120.50, entries left 10\n'
    'P&L from fills: realized +$98.00, open +$23.50\n'
    'Ticker State      Entry/exit           Bought   AvgBuy     Sold  AvgSell   Realized       Open  Orders\n'
    'MEDS   Refused    -                         0     0.00        0     0.00       0.00       0.00  refused x3: no break of the session high 1.85\n'
    'IOVA   Exiting    scale_in/split          400     2.52      200     2.80      56.00      36.00  b1:FILL(400) b2:CANC x1t:FILL(200) x1s:PLAC \n'
    'TDOC   Closed     -                       100     7.00      100     7.42      42.00       0.00  b1:FILL(100) xs:FILL(100) \n'
    'NUWE   Held       -                        50     3.00        0     0.00       0.00     -12.50  b1:PART(50) \n'
    'SURG   Working    - SLOT SURGE              0     0.00        0     0.00       0.00       0.00  b1:PLAC \n'
    'BADX   Refused    -                         0     0.00        0     0.00       0.00       0.00  \n'
)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write(self.root / 'trading' / 'webull' / 'paper' / f'{DAY}.jsonl', ledger())
        write(self.root / 'screeners' / 'sip' / 'quotes' / f'{DAY}.csv', QUOTES)

    def tearDown(self):
        self.tmp.cleanup()

    def source(self):
        s = F.TraderSource()
        s.open(self.root, 'webull', 'paper', DAY)
        return s


class TestHelpers(unittest.TestCase):
    def test_clock(self):
        self.assertEqual(F.clock_seconds('2026-10-29T09:35:52.5-04:00'), 9 * 3600 + 35 * 60 + 52)
        self.assertEqual(F.clock_seconds('2026-10-29 09:35:52'), 34552)
        self.assertEqual(F.clock_seconds('2026-10-29'), -1)
        self.assertEqual(F.clock_seconds('2026-10-29T9:35:52xx'), -1)
        self.assertEqual(F.clock_text(-1), '--:--')
        self.assertEqual(F.clock_text(25 * 3600 + 61), '25:01:01')
        self.assertEqual(F.clock_text(9 * 3600 + 5 * 60, False), '09:05')

    def test_money(self):
        self.assertEqual(F.money(1234567.891), '$1.23M')
        self.assertEqual(F.money(-1234.5, True), '-$1,234.50')
        self.assertEqual(F.money(1234.5, True), '+$1,234.50')
        self.assertEqual(F.money(0, True), '$0.00')
        self.assertEqual(F.money(999.999), '$1,000.00')
        self.assertEqual(F.money(100), '$100.00')

    def test_json_fields(self):
        self.assertEqual(F.jnum({'a': True}, 'a', 7), 7)          # a bool is no number (nlohmann)
        self.assertEqual(F.jnum({'a': 3}, 'a'), 3.0)
        self.assertEqual(F.jstr({'a': {'b': 1, 'a': [1.5]}}, 'a'), '{"a":[1.5],"b":1}')
        self.assertEqual(F.jstr({'a': None}, 'a'), '')
        self.assertEqual(F.jstr([], 'a'), '')

    def test_session_name(self):
        self.assertEqual(F.session_name(5 * 3600), 'Pre-market')
        self.assertEqual(F.session_name(10 * 3600), 'Day')
        self.assertEqual(F.session_name(17 * 3600), 'After hours')
        self.assertEqual(F.session_name(26 * 3600), 'Overnight')


class TestModel(Base):
    def test_dump_matches_prod(self):
        rc, text = F.dump(self.root, 'webull', 'paper', DAY)
        self.assertEqual(rc, 0)
        self.assertEqual(text, DUMP)

    def test_dump_cli_and_replay(self):
        from osa_trader_flow_app import main
        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(['--dump', '--data', str(self.root), '--day', DAY, '--at', '08:00'])
        self.assertEqual(rc, 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], 'paper 2026-11-02: 20 events to 08:00:00, 2 tickers, 2 cycles, 0 errors (0 counted)')
        self.assertEqual(lines[2], 'P&L from fills: realized +$56.00, open -$2.00')   # the entry_mode read 2.51, no quote yet
        rc, text = F.dump(self.root, 'webull', 'paper', '2026-11-03')
        self.assertEqual(rc, 1)
        self.assertIn('ERROR - No trader file: ', text)

    def test_lanes(self):
        s = self.source()
        self.assertEqual(len(s.events), 36)        # the torn line, the blank and the list are no events
        d = F.TraderDay().build(s.events, -1, s.quotes.series)
        lanes = {lane.ticker: lane for lane in d.lanes}
        iova = lanes['IOVA']
        self.assertEqual(iova.state(), 'Exiting')
        self.assertEqual(iova.entry_type, 'runner_pullback')
        self.assertEqual(iova.find_order('osa261102IOVAb1').versions, 2)
        self.assertEqual(iova.find_order('osa261102IOVAb1').limit_price, 2.52)
        self.assertEqual(iova.find_order('osa261102IOVAb2').cancel_reason, 'first leg filled')
        self.assertEqual(iova.last_price, 2.70)
        self.assertEqual([m.kind for m in iova.marks],
                         [F.MARK_CANDIDATE, F.MARK_BUY_PLACED, F.MARK_BUY_PLACED, F.MARK_REPLACED, F.MARK_BUY_FILLED,
                          F.MARK_CANCEL, F.MARK_EXIT_MODE, F.MARK_SELL_PLACED, F.MARK_SELL_PLACED, F.MARK_SELL_FILLED])
        self.assertEqual(lanes['MEDS'].refusals, 3)
        self.assertEqual(len(lanes['MEDS'].marks), 2)          # the same reason twice in a row is one mark
        nuwe = lanes['NUWE']
        self.assertTrue(nuwe.broken)
        self.assertEqual(F.lane_state_text(nuwe), 'Held!')
        self.assertEqual(nuwe.orders[0].side, 'BUY')            # from the leg of the order id
        self.assertEqual(nuwe.last_price, 2.75)                 # the 10:01 quote (2.75x reads 2.75, like atof)
        self.assertEqual(lanes['TDOC'].closed_secs, 10 * 3600 + 5 * 60)
        self.assertEqual(lanes['SURG'].slot_label(), 'SLOT SURGE')
        self.assertEqual(lanes['SURG'].marks[-1].kind, F.MARK_HUMAN)
        self.assertEqual(lanes['BADX'].last_refusal, 'broker rejected the buy: NO_BP')
        self.assertEqual(d.counted_errors, 1)
        self.assertEqual(d.human_controls, {'pause_entries': ['all']})
        self.assertEqual(d.held(), 2)
        self.assertEqual(d.working(), 3)       # IOVA x1s, NUWE b1 (partial), SURG b1

    def test_quotes_lenient_price(self):
        s = self.source()
        self.assertEqual(s.quotes.series['NUWE'], [(10 * 3600 + 60, 2.75)])     # atof: 2.75x reads 2.75
        self.assertEqual(len(s.quotes.series['IOVA']), 2)

    def test_tail_grows_and_restarts(self):
        s = self.source()
        n = len(s.events)
        path = self.root / 'trading' / 'webull' / 'paper' / f'{DAY}.jsonl'
        with open(path, 'a') as f:
            f.write(json.dumps({'time': t('11:00:00'), 'event': 'cycle_ok'}) + '\n{"time": "2026-11-02T11:01')
        self.assertTrue(s.poll())
        self.assertEqual(len(s.events), n + 1)
        with open(path, 'a') as f:
            f.write(':00", "event": "cycle_ok"}\n')
        s.poll()
        self.assertEqual(len(s.events), n + 2)
        self.assertEqual(s.events[-1].line, 41)
        self.assertFalse(s.poll())
        write(path, [{'time': t('04:00:00'), 'event': 'cycle_ok'}])      # rewritten shorter: read again
        self.assertTrue(s.poll())
        self.assertEqual(len(s.events), 1)

    def test_days_and_sides(self):
        mode = self.root / 'trading' / 'webull' / 'paper'
        write(mode / '2026-11-03_short.jsonl', [placed('10:00:00', 'SHRT', 'b1', 'BUY', 10, 5.0)])
        write(mode / 'night' / '2026-11-02.jsonl', [{'time': '2026-11-02T21:00:00', 'event': 'night_quote',
                                                     'ticker': 'NITE', 'price': 4.0},
                                                    {'time': '2026-11-03T01:30:00', 'event': 'night_quote',
                                                     'ticker': 'NITE', 'price': 4.2}])
        (mode / 'notes.txt').write_text('x')
        self.assertEqual(F.trader_days(self.root, 'webull', 'paper'), [DAY])
        self.assertEqual(F.trader_days(self.root, 'webull', 'paper', 'short'), ['2026-11-03'])
        self.assertEqual(F.trader_days(self.root, 'webull', 'paper', 'night'), [DAY])
        s = F.TraderSource()
        s.open(self.root, 'webull', 'paper', DAY, 'night')
        self.assertEqual(s.events[1].secs, 25 * 3600 + 1800)           # after midnight runs on from 24:00
        d = F.TraderDay().build(s.events)
        self.assertEqual(d.lanes[0].last_price, 4.2)
        rc, text = F.dump(self.root, 'webull', 'paper', DAY, side='night')
        self.assertIn('2 events to 25:30:00', text)

    def test_cores(self):
        from unittest import mock
        patcher = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.root)})     # DEV's cores ($OSA_DEV_DATA/cores since 12/04/2026): the scratch main root here
        patcher.start()
        self.addCleanup(patcher.stop)
        cores = self.root / 'cores'
        cores.mkdir()
        (cores / 'registry.json').write_text(json.dumps({'production': 'public', 'cores': {
            'public': {}, 'zeta': {}, 'alpha': {}}}))
        (cores / 'alpha').mkdir()
        (cores / 'alpha' / 'core.json').write_text(json.dumps({'run_mode': 'paper', 'owner': 'me'}))
        names = [(c.name, c.role, c.run_mode, c.root) for c in F.load_cores(self.root)]
        self.assertEqual(names, [('public', 'production', 'paper', str(self.root)),
                                 ('alpha', 'dev', 'paper', str(cores / 'alpha')),
                                 ('zeta', 'dev', 'virtual', str(cores / 'zeta'))])
        opt = F.options(self.root, core='zeta')
        self.assertEqual((opt['mode'], opt['root']), ('virtual', str(cores / 'zeta')))
        self.assertEqual(F.options(self.root, core='nope')['core'], 'public')
        with self.assertRaises(ValueError):
            F.options(self.root, mode='bogus')
        self.assertEqual(F.options(self.root, at='09:45')['at_secs'], 9 * 3600 + 45 * 60)


class TestViewText(Base):
    def view(self, cursor=-1, clock=CLOCK):
        vs = F.ViewState()
        vs.clock = lambda: clock
        vs.data.open(self.root, 'webull', 'paper', DAY)
        vs.cursor = cursor
        vs.rebuild()
        return vs

    def test_header_cards(self):
        vs = self.view()
        cards = F.header_cards(vs)
        self.assertEqual([c['label'] for c in cards], ['SIP trader flow', 'Goal (weekly, pre)', 'Cash at 04:00',
                                                       'P&L from fills and quotes', 'Trader'])
        self.assertEqual(cards[0]['value'], 'paper  2026-11-02')
        self.assertEqual(cards[0]['lines'][0], 'last cycle 08:00:00 (150 min ago)')
        self.assertEqual(cards[0]['fresh'], 'down')
        self.assertEqual(cards[1]['lines'][1], 'period -$120.50 of $5,000.00')
        self.assertEqual(cards[3]['value'], '+$121.50')
        self.assertEqual(cards[3]['lines'], ['realized +$98.00, open +$23.50', '2 held, 3 working orders',
                                             '1 closed (1 won)'])
        # live today: the kill files decide (none: the ledger's kill was removed)
        self.assertEqual(cards[4]['value'], 'flattened 10:21')
        self.assertIn('kill at 10:20 removed', cards[4]['lines'])
        (self.root / 'trading' / 'KILL_paper').write_text(json.dumps({'reason': 'human: halt', 'time': t('10:20:00')}))
        cards = F.header_cards(vs)
        self.assertEqual((cards[4]['value'], cards[4]['frame']), ('KILL 10:20', 'down'))
        self.assertIn('human: halt', cards[4]['lines'])
        self.assertEqual(cards[4]['lines'][-1], 'last error 09:00: broker 500')
        # a replay shows what the ledger said then
        cards = F.header_cards(self.view(cursor=9 * 3600))
        self.assertEqual(cards[0]['lines'][0], 'replay at 09:00')
        self.assertEqual(cards[4]['value'], 'running')
        cards = F.header_cards(self.view(clock=datetime.datetime(2026, 11, 5, 12, 0)))
        self.assertEqual(cards[0]['lines'][0], 'past day')
        self.assertEqual(cards[4]['value'], 'KILL 10:20')

    def test_event_log(self):
        vs = self.view()
        rows = F.event_rows(vs, 0)
        evs = vs.data.events
        self.assertEqual(evs[rows[0]].event, 'human_controls')
        self.assertNotIn('cycle_ok', [evs[i].event for i in rows])
        self.assertEqual(len(F.event_rows(vs, 1)), len(evs))
        self.assertEqual({evs[i].event for i in F.event_rows(vs, 4)}, {'error', 'kill', 'flattened'})
        vs.selected = 'TDOC'
        self.assertEqual(len(F.event_rows(vs, 2)), 4)
        vs.selected, vs.cursor = '', 4 * 3600 + 3600
        self.assertEqual(len(F.event_rows(vs, 1)), 7)
        by = {(e.event, e.ticker): e for e in evs}
        self.assertEqual(F.event_detail(by[('placed', 'SURG')]), 'b1 BUY LIMIT 300 @ 1.11  (entry, CORE, OTO)')
        self.assertEqual(F.event_detail(by[('placed', 'TDOC')]), 'xs SELL LIMIT 100 @ 7.50  (exit, CORE)')
        self.assertEqual(F.event_detail(by[('status', 'TDOC')]), 'osa261102TDOCxs FILLED 100 @ 7.42')
        self.assertEqual(F.event_detail(by[('replaced', 'IOVA')]), 'osa261102IOVAb1 -> 2.52')
        self.assertEqual(F.event_detail(by[('entry_levels', 'IOVA')]),
                         'buy 2.50, add 2.40, stop 2.30, T1 2.80, T2 3.10, R/R 1.50 up')
        self.assertEqual(F.event_detail(by[('entry_mode', 'IOVA')]), 'scale_in (Runner pullback (+12%))')
        self.assertEqual(F.event_detail(by[('error', '')]), 'broker 500')
        self.assertEqual(F.event_detail(by[('depth_sample', 'IOVA')]), 'order book (non-display data: not shown)')
        self.assertEqual(F.event_detail(by[('goal', '')]), 'today $0.00, period -$120.50, remaining $5,120.50, '
                                                           'day target $1,250.00, entries left 10, risk $500.00, pre')
        self.assertEqual(F.event_detail(by[('human', 'SURG')]), 'cancel_buys done: cancelled 1')
        self.assertEqual(F.event_detail(by[('reject', 'BADX')]), '{"code":"NO_BP","side":"BUY"}')
        self.assertEqual(F.event_tag(by[('ext_stop', 'NUWE')]), 'err')
        shadow = F.TraderEvent(event='x', data={'event': 'x', 'shadow': {'spread_pct': 1, 'tape_burst': 2, 'k': 3}})
        self.assertEqual(F.event_detail(shadow), '{"shadow":{"k":3}}')

    def test_lane_text(self):
        vs = self.view()
        lanes = {lane.ticker: lane for lane in vs.day.lanes}
        self.assertEqual(F.lane_position(lanes['IOVA']), ('200 @ 2.52  last 2.70  +$36.00', 'up'))
        self.assertEqual(F.lane_position(lanes['TDOC']), ('100 sold 7.00 -> 7.42  +$42.00', 'up'))
        self.assertEqual(F.lane_position(lanes['SURG']), ('1 buy order working', 'text2'))
        self.assertEqual(F.lane_position(lanes['MEDS']), ('refused x3', 'text2'))
        self.assertEqual(F.lane_modes(lanes['IOVA']), 'scale_in / split')
        self.assertEqual(F.lane_modes(lanes['SURG']), '- \u00b7 SLOT SURGE')
        self.assertEqual(F.levels_text(lanes['IOVA']), 'buy 2.50  add 2.40  stop 2.30  T1 2.80  T2 3.10')
        self.assertEqual(F.levels_text(lanes['MEDS']), 'no break of the session high 1.85')
        working, held = F.lane_spans(lanes['IOVA'], 36000)
        self.assertEqual(working, (7 * 3600 + 1, 7 * 3600 + 12 * 60))
        self.assertEqual(held, (7 * 3600 + 12 * 60, 36000))
        tip = F.lane_tooltip(lanes['IOVA'], lanes['IOVA'].marks[3])
        self.assertTrue(tip.startswith('IOVA  Exiting (Runner pullback (+12%))\n07:10:00  replaced @ 2.52\nb1   BUY  LIMIT'))
        self.assertIn('x1s  SELL STOP_LOSS  400 @ 2.30  PLACED', tip)
        self.assertIn(' v2', tip)


class FakeRunner:
    def __init__(self, outputs):
        self.outputs, self.calls = list(outputs), []

    def __call__(self, argv):
        self.calls.append(list(argv))
        return self.outputs.pop(0) if self.outputs else (0, 'ok\n', '')


class TestControl(Base):
    def control(self, mode='paper', api='webull', core=''):
        home = self.root / 'osa_public'
        (home / 'python' / 'osa_sip' / 'osa_sip' / 'broker').mkdir(parents=True)
        (home / 'python' / 'osa_sip' / 'osa_sip' / 'broker' / 'human.py').write_text('')
        tc = F.TraderControl(self.root, home, mode, api, core, clock=lambda: CLOCK)
        return tc, str(home / 'automate' / 'osa_trader.sh')

    def records(self):
        path = self.root / 'db' / 'monitor' / 'human_actions.jsonl'
        return [json.loads(x) for x in path.read_text().splitlines()]

    def test_commands(self):
        tc, sh = self.control()
        tc.reason = 'bad fills'
        c = tc.command(0)
        self.assertEqual(c['argv'], [sh, 'kill', '--mode', 'paper', '--reason', 'human: bad fills'])
        self.assertEqual(c['shown'], sh + ' kill --mode paper --reason "human: bad fills"')
        self.assertTrue(c['text'].startswith('Stop new buys (kill)\n\nAccount: WeBull paper\n\n'))
        self.assertTrue(c['text'].endswith('\n\nCommand:\n' + c['shown']))
        tc.reason = ''
        self.assertEqual(tc.command(1)['argv'][1:], ['kill', '--mode', 'paper', '--flatten', '--reason', 'human: monitor'])
        self.assertEqual(tc.command(2)['argv'][1:], ['flatten', '--mode', 'paper'])
        self.assertEqual(tc.command(3)['argv'][1:], ['unkill', '--mode', 'paper'])
        c = tc.command(4)
        self.assertEqual((c['argv'][1:], c['target'], c['mode']), (['kill', '--reason', 'human: monitor'],
                                                                  'every mode of every broker', 'all'))
        self.assertEqual(tc.command(5)['argv'][1:], ['unkill'])
        tc.api, tc.core = 'alpaca', 'personal'
        c = tc.command(0)
        self.assertEqual(c['argv'][1:], ['kill', '--core', 'personal', '--api', 'alpaca', '--mode', 'paper', '--reason',
                                         'human: monitor'])
        self.assertEqual(c['target'], 'core personal: Alpaca paper')
        self.assertEqual(tc.command(5)['argv'][1:], ['unkill', '--core', 'personal'])
        live, _ = F.TraderControl(self.root, self.root, 'live'), None
        self.assertIn('Account: WeBull LIVE (real money)', live.command(0)['text'])
        self.assertTrue(live.command(0)['warn'])

    def test_run_retries_on_the_lock(self):
        tc, sh = self.control()
        busy = (0, 'another trader run holds the lock: exiting\n', '')
        runner = FakeRunner([busy, busy, (0, 'kill switch tripped\n', 'INFO x\nWARNING slow\n')])
        sleeps = []
        rc, text, tries = tc.run(tc.command(0), runner, sleeps.append)
        self.assertEqual((rc, tries, sleeps), (0, 3, [2.0, 2.0]))
        self.assertEqual(text, 'kill switch tripped\nWARNING slow')
        self.assertEqual(len(runner.calls), 3)
        rec = self.records()[-1]
        self.assertEqual((rec['action'], rec['mode'], rec['reason'], rec['rc'], rec['tries'], rec['command']),
                         ('Stop new buys (kill)', 'paper', 'human: monitor', 0, 3, runner.calls[0]))
        rc, text, tries = tc.run(tc.command(3), FakeRunner([busy] * F.MAX_TRIES), lambda s: None)
        self.assertEqual((tries, text), (F.MAX_TRIES, 'gave up: the lock was busy for 180 s'))

    def test_pause_and_ticker_controls(self):
        tc, _sh = self.control()
        tc.reason = 'news'
        self.assertTrue(tc.human_ok())
        ok, line = tc.set_pause('pre', True)
        self.assertTrue(ok)
        self.assertEqual(line, '10:30:00  pause the pre session')
        hdir = self.root / 'trading' / 'webull' / 'paper' / 'human'
        doc = json.loads((hdir / 'controls.json').read_text())
        self.assertEqual(doc['day'], DAY)
        self.assertEqual(doc['pause_entries'], {'all': False, 'pre': True, 'regular': False, 'post': False,
                                                'reason': 'news'})
        self.assertEqual((doc['by'], doc['updated']), ('osa_monitor', '2026-11-02T10:30:00'))
        tc.set_ticker('IOVA', 'block', True, 'no new entry today')
        tc.set_ticker('IOVA', 'size_factor', 0.5, 'new entries sized x0.5')
        tc.set_ticker('TDOC', 'buy_offset_pct', -1.0, 'lower')
        self.assertEqual(F.human_summary(tc.controls()), 'entries paused: pre\nIOVA: blocked, size x0.5\nTDOC: buy -1.0%')
        # the trader's own reader sees the same controls
        hc = human.HumanControls.load(self.root / 'trading' / 'webull' / 'paper', datetime.date(2026, 11, 2))
        self.assertEqual(hc.paused('pre'), 'human: entries paused (the pre session): news')
        self.assertEqual(hc.blocked('IOVA'), 'human: blocked (news)')
        self.assertEqual(hc.size('IOVA'), 0.5)
        self.assertEqual(hc.buy_price('TDOC', 10.0), 9.9)
        tc.set_ticker('TDOC', 'buy_offset_pct', 0.0, 'back')       # back at the defaults: leaves the file
        self.assertNotIn('TDOC', tc.controls()['tickers'])
        # another day's file means no controls today
        tc.clock = lambda: CLOCK + datetime.timedelta(days=1)
        self.assertEqual(F.human_summary(tc.controls()), 'none')
        recs = self.records()
        self.assertEqual([r['action'] for r in recs], ['pause_entries', 'set_block', 'set_size_factor',
                                                       'set_buy_offset_pct', 'set_buy_offset_pct'])
        self.assertEqual((recs[2]['ticker'], recs[2]['detail'], recs[2]['file']), ('IOVA', '0.5', str(hdir)))

    def test_commands_files(self):
        tc, _sh = self.control()
        ok, cid, line = tc.send_command('SURG', 'reprice_buy', {'order': 'osa261102SURGb1', 'price': 1.05})
        self.assertTrue(ok)
        self.assertTrue(cid.startswith('h20261102103000SURGr'))
        self.assertIn('reprice_buy sent, waiting for the trader (' + cid + ')', line)
        path = self.root / 'trading' / 'webull' / 'paper' / 'human' / 'commands' / f'{cid}.json'
        cmd = json.loads(path.read_text())
        self.assertEqual((cmd['ticker'], cmd['action'], cmd['order'], cmd['price'], cmd['by']),
                         ('SURG', 'reprice_buy', 'osa261102SURGb1', 1.05, 'osa_monitor'))
        self.assertRegex(cmd['time'], r'^2026-11-02T10:30:00[+-]\d\d:\d\d$')
        pending = human.pending_commands(self.root / 'trading' / 'webull' / 'paper', set())
        self.assertEqual([(p.id, p.action, p.order, p.price) for p in pending],
                         [(cid, 'reprice_buy', 'osa261102SURGb1', 1.05)])
        evs = [F.TraderEvent(event='human', ticker='SURG', time=t('10:31:00'),
                             data={'id': cid, 'status': 'started'}),
               F.TraderEvent(event='human', ticker='TDOC', time=t('10:20:00'),
                             data={'id': 'x', 'action': 'sell_now', 'status': 'done', 'result': 'sold 100'})]
        rows = tc.command_rows(evs)
        self.assertEqual([(r['time'], r['ticker'], r['action'], r['status']) for r in rows],
                         [('10:20', 'TDOC', 'sell_now', 'done: sold 100'), ('10:30', 'SURG', 'reprice_buy',
                                                                            'started (working)')])

    def test_ticker_menu(self):
        tc, _sh = self.control()
        s = self.source()
        d = F.TraderDay().build(s.events, -1, s.quotes.series)
        lanes = {lane.ticker: lane for lane in d.lanes}
        items = F.ticker_menu_items(tc, lanes['IOVA'])
        labels = [(p, label, en) for p, label, en, kind, _a in items if kind not in ('sep',)]
        self.assertEqual(labels[0], ('', 'IOVA', False))
        self.assertIn(('Size new entries down', 'x0.75', True), labels)
        self.assertIn(('Size new entries down', 'back to full size', False), labels)
        self.assertIn(('', 'Raise the stop... (now 2.30, last 2.70)', True), labels)
        self.assertIn(('', 'Cancel working buys', False), labels)
        self.assertIn(('', 'Sell now', True), labels)
        surg = F.ticker_menu_items(tc, lanes['SURG'])
        sub = 'Pending b1: buy 300 @ 1.11'
        self.assertEqual([(lb, en) for p, lb, en, _k, _a in surg if p == sub],
                         [('Cancel this buy', True), ('Reprice lower...', True)])
        cancel = next(a for p, lb, _e, k, a in surg if p == sub and k == 'command')
        self.assertEqual(cancel, ('SURG', 'cancel_order', 'Cancels the pending buy b1 (300 @ 1.11). The other orders '
                                                          'stay.', {'order': 'osa261102SURGb1'}))
        self.assertEqual(F.reprice_check(1.2, 1.11), 'A buy only moves lower.')
        self.assertEqual(F.reprice_check(1.05, 1.11), '')
        self.assertTrue(F.stop_check(2.75, 2.3, 2.7))
        self.assertEqual(F.stop_check(2.5, 2.3, 2.7), '')
        tc.set_ticker('IOVA', 'size_factor', 0.5, 'x')
        items = F.ticker_menu_items(tc, lanes['IOVA'])
        self.assertIn(('Size new entries down', 'x0.5  (now)', False), [(p, lb, en) for p, lb, en, _k, _a in items])
        # a checkout without broker/human.py: every control is off
        old = F.TraderControl(self.root, self.root / 'none', 'paper')
        self.assertFalse(any(en for _p, _l, en, _k, _a in F.ticker_menu_items(old, lanes['IOVA'])))

    def test_kill_file(self):
        p = self.root / 'trading' / 'KILL'
        self.assertEqual(F.read_kill_file(p).text(), 'clear')
        p.write_text(json.dumps({'reason': 'loss', 'time': t('10:00:00'), 'category': 'auto',
                                 'auto_reset_at': '2026-11-03T04:00:00'}))
        self.assertEqual(F.read_kill_file(p).text(), 'TRIPPED 10:00: loss [auto, auto reset 2026-11-03T04:00:00]')
        p.write_text('not json')
        self.assertEqual(F.read_kill_file(p).text(), 'TRIPPED : kill file present [manual, clear by hand]')


class TestEntry(unittest.TestCase):
    def test_version_and_wrapper(self):
        from osa_trader_flow_app import main
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(['--version']), 0)
        self.assertEqual(out.getvalue(), 'OSA monitor: SIP trader flow version 0.20 (Tk)\n')
        sh = HERE.parents[2] / 'automate' / 'osa_trader_flow_gui.sh'
        self.assertTrue(os.access(sh, os.X_OK))
        self.assertIn('osa_trader_flow_app.py', sh.read_text())


@unittest.skipUnless(os.environ.get('DISPLAY'), 'needs an X display (a headless mutter)')
class TestWindow(Base):
    def test_smoke(self):
        opt = F.options(self.root, day=DAY, osa_home=str(self.root))
        app = F.App(opt)
        try:
            app.root.update()
            self.assertEqual(len(app.events.get_children()), len(F.event_rows(app.vs, 0)))
            self.assertEqual(app.root.title(), 'OSA SIP trader flow - paper - 2026-11-02')
            app.set_time(9 * 3600)
            self.assertEqual(app.time_l.cget('text'), '09:00')
            app.vs.selected = 'IOVA'
            app.draw_events()
            self.assertTrue(all(app.events.item(i, 'values')[2] == 'IOVA' for i in app.events.get_children()))
            self.assertIsNotNone(app.control)
            self.assertIn('none', app.control.human_state.cget('text'))
        finally:
            app.root.destroy()


if __name__ == '__main__':
    unittest.main()

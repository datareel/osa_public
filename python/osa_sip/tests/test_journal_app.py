# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA Journal (osa_sip/journal_view.py, journal_app.py): python3 -m unittest tests.test_journal_app
The window tests need an X display (DISPLAY, e.g. a headless mutter); they are skipped without one.
"""
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import journal_view as J  # noqa: E402

DAY = '2026-11-02'


def write(path: Path, records) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r) + '\n' for r in records))


def placed(t, ticker, leg, side, qty, price, kind='LIMIT', purpose='entry'):
    return {'time': t, 'event': 'placed', 'intent': {
        'ticker': ticker, 'leg': leg, 'side': side, 'order_type': kind, 'quantity': qty,
        'client_order_id': f"osa{ticker}{leg}", 'limit_price': price if kind == 'LIMIT' else None,
        'stop_price': price if kind == 'STOP_LOSS' else None, 'purpose': purpose, 'session': 'CORE'}}


def filled(t, ticker, leg, qty, price):
    return {'time': t, 'event': 'status', 'client_order_id': f"osa{ticker}{leg}", 'ticker': ticker,
            'status': 'FILLED', 'filled_qty': qty, 'filled_price': price}


class JournalBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        # DEV's cores ($OSA_DEV_DATA/cores since 12/04/2026): the scratch main root here, as production's layout
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.data)})
        _dev.start()
        self.addCleanup(_dev.stop)
        paper = [  # a loser (LOSS: 100 @ 10.00 -> stop 9.50) and a winner (WIN: 50 @ 4.00 -> target 4.40)
            {'time': f'{DAY}T10:00:00', 'event': 'entry_levels', 'ticker': 'LOSS',
             'levels': {'Buy_Start': 10.0, 'Stop_Exit': 9.5, 'Sell_Target_1': 11.0, 'Sell_Target_2': 11.5}},
            placed(f'{DAY}T10:00:01', 'LOSS', 'b1', 'BUY', 100, 10.0), filled(f'{DAY}T10:01:00', 'LOSS', 'b1', 100, 10.0),
            placed(f'{DAY}T10:02:00', 'LOSS', 'x1s', 'SELL', 100, 9.5, 'STOP_LOSS', 'exit'),
            filled(f'{DAY}T10:30:00', 'LOSS', 'x1s', 100, 9.5),
            {'time': f'{DAY}T11:00:00', 'event': 'entry_levels', 'ticker': 'WIN',
             'levels': {'Buy_Start': 4.0, 'Stop_Exit': 3.8, 'Sell_Target_1': 4.4, 'Sell_Target_2': 4.4}},
            placed(f'{DAY}T11:00:01', 'WIN', 'b1', 'BUY', 50, 4.0), filled(f'{DAY}T11:01:00', 'WIN', 'b1', 50, 4.0),
            placed(f'{DAY}T11:02:00', 'WIN', 'x1t', 'SELL', 50, 4.4, 'LIMIT', 'exit'),
            filled(f'{DAY}T11:40:00', 'WIN', 'x1t', 50, 4.4)]
        write(self.data / 'trading/webull/paper' / f'{DAY}.jsonl', paper)
        core = [{'time': f'{DAY}T12:00:00', 'event': 'entry_levels', 'ticker': 'OPEN', 'model': 'candle',
                 'levels': {'Buy_Start': 2.0, 'Stop_Exit': 1.9, 'Model': 'candle'}},
                placed(f'{DAY}T12:00:01', 'OPEN', 'b1', 'BUY', 1000, 2.0), filled(f'{DAY}T12:01:00', 'OPEN', 'b1', 1000, 2.0)]
        write(self.data / 'cores/candles/trading/webull/virtual' / f'{DAY}.jsonl', core)
        for c in ('candles', 'claude_ai'):
            (self.data / 'cores' / c).mkdir(parents=True, exist_ok=True)
            (self.data / 'cores' / c / 'core.json').write_text('{}')
        (self.data / 'cores/claude_ai/var').mkdir(parents=True)
        (self.data / 'cores/claude_ai/var/managers.off').write_text('x')
        (self.data / 'cores/registry.json').write_text(json.dumps(
            {'production': 'public', 'cores': {'public': {}, 'candles': {}, 'claude_ai': {}}}))
        write(self.data / 'journal/losses' / f'{DAY}.jsonl', [{
            'account': 'paper', 'ticker': 'LOSS', 'exit_reason': 'stop', 'toxicity': 40,
            'toxicity_reasons': 'price under $2', 'likely_cause': ['chased extended'],
            'tech_entry': {'vwap': 9.8, 'ema9_5m': 9.9, 'ema20_5m': 9.7, 'sma50_5m': 9.0, 'macd_hist_5m': -0.01,
                           'macd_hist_slope3_5m': -0.002, 'rsi14_5m': 71.0, 'pct_from_hod': -1.5,
                           'rel_volume_1m': 2.5},
            'patterns_entry': [{'name': 'shooting_star', 'tf': '1m', 'direction': 'short', 'verdict': 'UNTESTED',
                                'book_ref': 'Aziz-HTDTL 1.6'}],
            'news': [{'time': '2026-11-02 09:55', 'source': 'Benzinga', 'headline': 'LOSS beats', 'rating': 'up_lot'}],
            'after': {'max_up_30m_pct': 1.2}}])

    def tearDown(self):
        self.tmp.cleanup()


class ViewTests(JournalBase):
    def test_cores_picker_list(self):
        self.assertEqual(J.cores(self.data), [('public', True), ('candles', True), ('claude_ai', False)])
        self.assertEqual(J.core_label('claude_ai', False), 'claude_ai (off)')
        self.assertEqual(J.core_label('public', True), 'public (production)')

    def test_fills_trips_and_review(self):
        fills, trips = J.day_trades(self.data, 'all', DAY)
        self.assertEqual([(f['ticker'], f['side'], f['kind']) for f in fills],
                         [('LOSS', 'BUY', 'buy'), ('LOSS', 'SELL', 'stop'), ('WIN', 'BUY', 'buy'),
                          ('WIN', 'SELL', 'target'), ('OPEN', 'BUY', 'buy')])
        by = {t['ticker']: t for t in trips}
        self.assertEqual((by['LOSS']['result'], by['LOSS']['net'], by['LOSS']['r_multiple']), ('Loss', -50.0, -1.0))
        self.assertEqual((by['WIN']['result'], by['WIN']['net']), ('Win', 20.0))
        self.assertEqual((by['OPEN']['result'], by['OPEN']['entry_type'], by['OPEN']['account']),
                         ('Open', 'candle', 'core:candles'))
        self.assertEqual(by['LOSS']['hold_min'], 29.0)
        rows = J.rows(fills, trips)
        loss = next(r for r in rows if r['ticker'] == 'LOSS')
        self.assertEqual((loss['vwap'], loss['rsi'], loss['toxicity']), (9.8, 71.0, 40))
        self.assertEqual(loss['patterns'], 'shooting_star@1m')
        self.assertIn('09:55', loss['news'])
        detail = ''.join(t for t, _ in J.detail_lines(loss['trip']))
        for part in ('chased extended', 'Aziz-HTDTL 1.6', 'LOSS beats', 'Technicals at entry', 'max_up_30m_pct'):
            self.assertIn(part, detail)
        s = J.summary(trips)
        self.assertEqual((s['all']['trades'], s['all']['wins'], s['all']['losses']), (3, 1, 1))
        self.assertAlmostEqual(s['all']['payoff'], 20.0 / 50.0)
        self.assertEqual(set(s['by_type']), {'plan_limit', 'candle'})

    def test_core_selection(self):
        self.assertEqual({a for a, _ in J.ledger_paths(self.data, 'public', DAY)}, {'paper'})
        self.assertEqual({a for a, _ in J.ledger_paths(self.data, 'candles', DAY)}, {'core:candles'})
        self.assertEqual(J.ledger_days(self.data, 'all'), [DAY])

    def test_formatting(self):
        self.assertEqual(J.money(1234.5), '$1,234.50')
        self.assertEqual(J.money(-1234.5), '-$1,234.50')
        self.assertEqual(J.signed_money(20), '+$20.00')
        self.assertEqual(J.pct(0.0512), '+5.12%')
        self.assertEqual(J.pct(-1.5, frac=False), '-1.50%')
        self.assertEqual(J.num(4912.0, 0), '4,912')

    def test_notes(self):
        self.assertEqual(J.load_notes(self.data, DAY), {})
        self.assertFalse(J.notes_path(self.data, DAY).exists())          # only written on a save
        J.save_note(self.data, DAY, 'paper|LOSS|x', 'chased the top')
        self.assertEqual(J.load_notes(self.data, DAY)['paper|LOSS|x']['text'], 'chased the top')
        J.save_note(self.data, DAY, 'paper|LOSS|x', '  ')
        self.assertEqual(J.load_notes(self.data, DAY), {})

    def test_dump(self):
        text = J.dump(self.data, 'all', DAY)
        self.assertIn('== OSA Journal 2026-11-02 all', text)
        self.assertIn('== fills (5)', text)
        self.assertIn('core:candles', text)

    def test_read_only_on_trading_data(self):
        before = {p: p.stat().st_mtime for p in self.data.rglob('*.jsonl')}
        J.day_trades(self.data, 'all', DAY)
        J.dump(self.data, 'all', DAY)
        self.assertEqual(before, {p: p.stat().st_mtime for p in self.data.rglob('*.jsonl')})


class ExportTests(JournalBase):
    def test_export_reads_the_output_line(self):
        from osa_sip import journal_app
        script = self.data / 'fake_export.sh'
        script.write_text('#!/bin/bash\necho working\necho "OUTPUT /tmp/journal_2026-11-02_all.docx"\n')
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        self.assertEqual(journal_app.run_export([str(script)]), (0, '/tmp/journal_2026-11-02_all.docx', ''))
        nodata = self.data / 'nodata.sh'
        nodata.write_text('#!/bin/bash\nexit 2\n')
        nodata.chmod(nodata.stat().st_mode | stat.S_IEXEC)
        rc, path, msg = journal_app.run_export([str(nodata)])
        self.assertEqual((rc, path), (2, ''))
        self.assertIn('no trades', msg)
        self.assertEqual(journal_app.run_export([str(self.data / 'missing.sh')])[0], 127)


@unittest.skipUnless(os.environ.get('DISPLAY'), 'needs an X display (a headless mutter)')
class WindowTests(JournalBase):
    def test_table_filters_and_tags(self):
        from osa_sip import journal_app
        app = journal_app.App(self.data, 'all', DAY)
        try:
            app.update()
            kids = app.tree.get_children()
            self.assertEqual(kids[0], f'day-{DAY}')
            self.assertEqual(kids[-1], f'sub-{DAY}')
            self.assertEqual(len([k for k in kids if k.isdigit()]), 5)
            loss = next(k for k in kids if k.isdigit() and app.rows[int(k)]['ticker'] == 'LOSS')
            self.assertIn('loss', app.tree.item(loss, 'tags'))
            self.assertIn('-$30.00', app.tree.item(kids[-1], 'values'))       # the day: -50 + 20 (OPEN not counted)
        finally:
            app.destroy()

    def test_losses_only_and_ticker_filter(self):
        from osa_sip import journal_app
        app = journal_app.App(self.data, 'all', DAY)
        try:
            app.losses_only.set(True)
            app.render()
            self.assertEqual({r['ticker'] for r in app.rows}, {'LOSS'})
            app.losses_only.set(False)
            app.ticker.set('win')
            app.render()
            self.assertEqual({r['ticker'] for r in app.rows}, {'WIN'})
            app.ticker.set('')
            app.result.set('open')
            app.render()
            self.assertEqual({r['ticker'] for r in app.rows}, {'OPEN'})
        finally:
            app.destroy()


if __name__ == '__main__':
    unittest.main()

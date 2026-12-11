# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The manual trade window started from osa_news (--ticker / --side): the command line passes them to the window,
long fills the ticker on Buy, short shows that manual tickets cannot short and keeps Send off until Buy or Sell is
picked, and nothing is ever sent by the prefill. The window tests need an X display (skipped without DISPLAY).
Offline: python3 -m unittest tests.test_manual_prefill (python/osa_sip).
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stderr
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import osa_sip_manual_trade  # noqa: E402
from osa_sip import manual_gui  # noqa: E402
from osa_sip.broker import manual_form  # noqa: E402


class CommandLineTest(unittest.TestCase):
    def test_passes_ticker_and_side(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(manual_gui, 'run', return_value=0) as run:
            self.assertEqual(osa_sip_manual_trade.main(['gui', '--ticker', 'xrx', '--side', 'short', '--mode',
                                                        'dry_run', '--data-dir', tmp]), 0)
            run.assert_called_once_with(Path(tmp), 'dry_run', 'webull', '', 'XRX', 'short')

    def test_default_no_prefill(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(manual_gui, 'run', return_value=0) as run:
            osa_sip_manual_trade.main(['--data-dir', tmp])
            run.assert_called_once_with(Path(tmp), 'paper', 'webull', '', '', '')

    def test_bad_side(self):
        for side in ('sideways', 'buy', ''):
            with self.subTest(side=side), self.assertRaises(SystemExit), mock.patch('sys.stderr'), \
                    mock.patch.object(manual_gui, 'run', return_value=0) as run:
                osa_sip_manual_trade.main(['gui', '--side', side] if side else ['gui', '--side='])
            run.assert_not_called()

    def test_bad_ticker_refuses_to_start(self):
        for bad in ('X;rm', 'A B', 'TOOLONGTICKER1', '$XRX', 'X\nY'):
            err = io.StringIO()
            with self.subTest(ticker=bad), self.assertRaises(SystemExit) as ex, redirect_stderr(err), \
                    mock.patch.object(manual_gui, 'run', return_value=0) as run:
                osa_sip_manual_trade.main(['gui', '--ticker', bad])
            self.assertEqual(ex.exception.code, 2)
            self.assertIn('bad ticker', err.getvalue())
            run.assert_not_called()

    def test_ticker_rule(self):
        for good, want in (('xrx', 'XRX'), (' brk.b ', 'BRK.B'), ('BF-B', 'BF-B'), ('A' * 12, 'A' * 12)):
            self.assertEqual(manual_form.checked_ticker(good), want)
        for bad in ('', ' ', 'A' * 13, 'X;Y', 'X/Y', 'ÄBC', 'X_Y'):
            with self.subTest(ticker=bad), self.assertRaises(ValueError):
                manual_form.checked_ticker(bad)
        self.assertEqual(manual_form.checked_side('LONG'), 'long')
        with self.assertRaises(ValueError):
            manual_form.checked_side('buy')

    def test_run_refuses_before_a_window(self):
        err = io.StringIO()
        with mock.patch.object(manual_gui, 'App') as app, redirect_stderr(err):
            self.assertEqual(manual_gui.run('/nonexistent', ticker='X;rm'), 2)
            self.assertEqual(manual_gui.run('/nonexistent', ticker='XRX', side='sideways'), 2)
        app.assert_not_called()
        self.assertIn('ERROR - bad ticker', err.getvalue())
        self.assertIn('ERROR - bad side', err.getvalue())


class FakeCommands:
    """The trader commands without the trader: an empty account, and a record of every call."""
    def __init__(self):
        self.calls = []

    def run(self, command, mode, *extra, timeout=120):
        self.calls.append(command)
        return 0, '{}'

    def status(self, mode, quote=''):
        self.calls.append('manual-status')
        return {}


@unittest.skipUnless(os.environ.get('DISPLAY'), 'needs an X display')
class WindowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.commands = FakeCommands()
        self.app = manual_gui.App(Path(self.tmp.name), 'dry_run', commands=self.commands)
        self.app.withdraw()
        self.form = self.app.form

    def tearDown(self):
        self.app.destroy()
        self.tmp.cleanup()

    def preview(self):
        return self.form.preview.get('1.0', 'end')

    def test_long(self):
        self.form.prefill('xrx', 'long')
        self.app.update()
        self.assertEqual(self.form.vars['ticker'].get(), 'XRX')
        self.assertEqual(self.form.vars['side'].get(), 'BUY')
        self.assertEqual(str(self.form.send_button['state']), 'normal')
        self.assertNotIn('Sell short', self.preview())

    def test_short_refused_until_a_side_is_picked(self):
        self.form.prefill('abc', 'short')
        self.app.update()
        self.assertEqual(self.form.vars['ticker'].get(), 'ABC')
        self.assertEqual(str(self.form.send_button['state']), 'disabled')
        self.assertIn('Sell short ABC: not available', self.preview())
        with mock.patch.object(manual_gui.messagebox, 'showerror') as err, \
                mock.patch.object(manual_gui.messagebox, 'askyesno') as ask:
            self.form.send()
            err.assert_called_once()
            ask.assert_not_called()                     # never got as far as the confirmation
        self.assertNotIn('manual', self.commands.calls)
        self.form.vars['side'].set('BUY')               # the Buy radio button: an ordinary ticket from here
        self.form.side_chosen()
        self.app.update()
        self.assertEqual(str(self.form.send_button['state']), 'normal')
        self.assertNotIn('Sell short', self.preview())

    def test_prefill_refuses_bad_input(self):
        self.form.prefill('xrx', 'long')
        for ticker, side in (('X;rm', 'long'), ('XRX', 'sideways')):
            with self.subTest(ticker=ticker, side=side), self.assertRaises(ValueError):
                self.form.prefill(ticker, side)
        self.assertEqual(self.form.vars['ticker'].get(), 'XRX')      # unchanged
        self.assertEqual(self.form.short_request, '')


if __name__ == '__main__':
    unittest.main()

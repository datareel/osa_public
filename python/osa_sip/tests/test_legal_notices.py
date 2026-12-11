# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_sip.legal_notices: the NOTICE text the Tk windows show, and Help > About / Legal Notices on a window's
menu bar (the menu part needs a display; it is skipped without one)."""

from __future__ import annotations

import tkinter as tk
import unittest

from osa_sip import legal_notices


class TestNoticeText(unittest.TestCase):
    def test_repo_notice(self):
        root = legal_notices.repo_root()
        self.assertIsNotNone(root)
        text = legal_notices.notice_text()
        self.assertEqual(text, (root / 'NOTICE').read_text(encoding='utf-8'))
        self.assertIn('Open Stock Analysis (OSA)', text)
        self.assertIn('GNU General Public License', text)
        self.assertIn('not financial advice', text)

    def test_summary(self):
        self.assertIn('version 3', legal_notices.SUMMARY)
        self.assertIn('NOTICE', legal_notices.SUMMARY)


class TestMenu(unittest.TestCase):
    def setUp(self):
        try:
            self.win = tk.Tk()
        except tk.TclError:
            self.skipTest('no display')
        self.win.withdraw()

    def tearDown(self):
        self.win.destroy()

    def help_labels(self):
        bar = self.win.nametowidget(str(self.win.cget('menu')))
        return [bar.entrycget(i, 'label') for i in range(bar.index('end') + 1)], bar

    def test_new_menu_bar(self):
        menu = legal_notices.add_legal_menu(self.win)
        labels, _ = self.help_labels()
        self.assertEqual(labels, ['Help'])
        self.assertEqual(menu.entrycget(0, 'label'), 'About / Legal Notices...')

    def test_existing_menu_bar(self):
        bar = tk.Menu(self.win, tearoff=False)
        bar.add_cascade(label='View', menu=tk.Menu(bar, tearoff=False))
        self.win.configure(menu=bar)
        legal_notices.add_legal_menu(self.win)
        labels, _ = self.help_labels()
        self.assertEqual(labels, ['View', 'Help'])

    def test_embedded_frame_left_alone(self):
        self.assertIsNone(legal_notices.add_legal_menu(tk.Frame(self.win)))


if __name__ == '__main__':
    unittest.main()

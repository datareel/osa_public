# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Help > About / Legal Notices for every OSA Tk window (NOTICE 7(b): an interactive program shows the NOTICE).
The Python twin of osa_prod's cpp/osamon/legal_notices.cpp: one helper, called next to set_window_icon.

  add_legal_menu(win)        adds Help > About / Legal Notices to win's menu bar (a menu bar is made when win has
                             none); a win that is not a top-level window (a window embedded in another) is left alone
  show_legal_notices(win)    the dialog: program, version, copyright, the license summary and the repo's NOTICE
"""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

COPYRIGHT = 'Copyright (C) 2022-2026 DataReel Software Development'

SUMMARY = ('Open Stock Analysis (OSA) is free software: you can redistribute it and/or modify it under the terms of the '
           'GNU General Public License as published by the Free Software Foundation, either version 3 of the License, '
           'or (at your option) any later version, with the additional terms in NOTICE (below).\n\n'
           'It comes with ABSOLUTELY NO WARRANTY. It is not financial advice: it is only for data analysis.\n\n'
           'The full license text is in the file LICENSE (https://www.gnu.org/licenses/gpl-3.0.html). The vendored '
           'DataReel library is GNU LGPL v3 or later (COPYING.LESSER); the other third-party components and their '
           'licenses are in THIRD_PARTY_NOTICES.txt. OSA is released as source code only (the osa_public repository).')

FALLBACK_NOTICE = ('Open Stock Analysis (OSA)\n' + COPYRIGHT + '\n\n'
                   'Licensed under the GNU General Public License version 3 or later with the additional terms in the '
                   'NOTICE file of the source repository. Not financial advice: for data analysis only.\n')


def repo_root() -> Path | None:
    """The osa_public checkout this module runs from (the first parent folder with NOTICE and LICENSE)"""
    for d in Path(__file__).resolve().parents:
        if (d / 'NOTICE').is_file() and (d / 'LICENSE').is_file():
            return d
    return None


def notice_text() -> str:
    root = repo_root()
    try:
        return (root / 'NOTICE').read_text(encoding='utf-8') if root else FALLBACK_NOTICE
    except OSError:
        return FALLBACK_NOTICE


def version_text() -> str:
    root = repo_root()
    try:
        return (root / 'version.txt').read_text(encoding='utf-8').strip() if root else ''
    except OSError:
        return ''


def program_name() -> str:
    return Path(sys.argv[0]).stem if sys.argv and sys.argv[0] else 'osa'


def show_legal_notices(win) -> None:
    """The About / Legal Notices dialog over win (modal)"""
    dlg = tk.Toplevel(win)
    dlg.title('About / Legal Notices')
    dlg.transient(win)
    frame = ttk.Frame(dlg, padding=14)
    frame.pack(fill='both', expand=True)
    title = f'{program_name()} - Open Stock Analysis (OSA) {version_text()}'.rstrip()
    ttk.Label(frame, text=title, font=('TkDefaultFont', 12, 'bold')).pack(anchor='w')
    ttk.Label(frame, text=COPYRIGHT).pack(anchor='w', pady=(6, 0))
    ttk.Label(frame, text=SUMMARY, wraplength=640, justify='left').pack(anchor='w', pady=(12, 12))
    box = ttk.Frame(frame)
    box.pack(fill='both', expand=True)
    text = tk.Text(box, width=78, height=18, wrap='word', font=('TkFixedFont', 9))
    bar = ttk.Scrollbar(box, orient='vertical', command=text.yview)
    text.configure(yscrollcommand=bar.set)
    text.insert('1.0', notice_text())
    text.configure(state='disabled')
    text.pack(side='left', fill='both', expand=True)
    bar.pack(side='right', fill='y')
    ttk.Button(frame, text='OK', command=dlg.destroy).pack(anchor='e', pady=(10, 0))
    dlg.bind('<Escape>', lambda _e: dlg.destroy())
    try:
        dlg.wait_visibility()
        dlg.grab_set()
    except tk.TclError:
        pass
    dlg.wait_window()


def add_legal_menu(win) -> tk.Menu | None:
    """Help > About / Legal Notices on win's menu bar; returns the Help menu (None when win is not top-level)"""
    if not isinstance(win, (tk.Tk, tk.Toplevel)):
        return None
    bar = None
    try:
        name = str(win.cget('menu'))
        bar = win.nametowidget(name) if name else None
    except (tk.TclError, KeyError):
        bar = None
    if bar is None:
        bar = tk.Menu(win, tearoff=False)
        win.configure(menu=bar)
    help_menu = tk.Menu(bar, tearoff=False)
    help_menu.add_command(label='About / Legal Notices...', command=lambda: show_legal_notices(win))
    bar.add_cascade(label='Help', menu=help_menu)
    return help_menu

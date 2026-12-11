# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The "Hot picks" tab of the manual trade window (manual_gui.py): add and remove the manual hot picks (picks.py) and
see every active pick, manual and from the feeds. It writes the same files as automate/osa_sip_picks.sh
($OSA_DATA/picks/requests.jsonl + active.json, a dev core's under its own root); the next SIP run analyzes the picks
and holds up to sip.pick_slots spots for them. Nothing here trades: the SIP trader trades a listed pick like any
other, sized by the pick's size factor (capped by its pick_size_factor_max).
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from . import picks

EXPIRES = ('day', 'pre', 'regular', 'post')


class HotPicksTab(ttk.Frame):
    COLUMNS = (('ticker', 70), ('source', 170), ('until', 110), ('sessions', 120), ('priority', 60),
               ('size', 50), ('side', 50), ('reason', 420))

    def __init__(self, parent, root: Path, say=None, user: str | None = None):
        super().__init__(parent)
        self.root = Path(root)
        self.say = say or (lambda text: None)
        self.user = user
        form = ttk.LabelFrame(self, text='Add a hot pick (the next SIP run analyzes it and holds it a list spot)',
                              padding=8)
        form.pack(fill='x', padx=6, pady=6)
        self.v = {'ticker': tk.StringVar(), 'reason': tk.StringVar(), 'expires': tk.StringVar(value='day'),
                  'size': tk.StringVar(value='1.0'), 'priority': tk.StringVar(value=str(picks.MANUAL_PRIORITY)),
                  'pre': tk.BooleanVar(value=True), 'regular': tk.BooleanVar(value=True),
                  'post': tk.BooleanVar(value=True)}
        r = 0
        for label, key, width in (('Ticker', 'ticker', 10), ('Reason', 'reason', 60)):
            ttk.Label(form, text=label).grid(row=r, column=0, sticky='w')
            ttk.Entry(form, textvariable=self.v[key], width=width).grid(row=r, column=1, columnspan=5, sticky='w')
            r += 1
        ttk.Label(form, text='Until').grid(row=r, column=0, sticky='w')
        ttk.Combobox(form, textvariable=self.v['expires'], values=EXPIRES, width=12).grid(row=r, column=1, sticky='w')
        ttk.Label(form, text='(day = 20:00, pre = 9:30, regular = 16:00, post = 20:00, or 2026-11-05T15:30)').grid(
            row=r, column=2, columnspan=4, sticky='w')
        r += 1
        ttk.Label(form, text='Sessions').grid(row=r, column=0, sticky='w')
        for i, s in enumerate(picks.SESSIONS):
            ttk.Checkbutton(form, text=s, variable=self.v[s]).grid(row=r, column=1 + i, sticky='w')
        r += 1
        ttk.Label(form, text='Size factor').grid(row=r, column=0, sticky='w')
        ttk.Entry(form, textvariable=self.v['size'], width=6).grid(row=r, column=1, sticky='w')
        ttk.Label(form, text='Priority 0-9').grid(row=r, column=2, sticky='e')
        ttk.Entry(form, textvariable=self.v['priority'], width=4).grid(row=r, column=3, sticky='w')
        r += 1
        buttons = ttk.Frame(form)
        buttons.grid(row=r, column=0, columnspan=6, sticky='w', pady=(8, 0))
        ttk.Button(buttons, text='Add hot pick', command=self.add).pack(side='left')
        ttk.Button(buttons, text='Remove the selected', command=self.remove).pack(side='left', padx=6)
        ttk.Button(buttons, text='Refresh', command=self.refresh).pack(side='left')
        self.tree = ttk.Treeview(self, columns=[c for c, _ in self.COLUMNS], show='headings', selectmode='browse')
        for name, width in self.COLUMNS:
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, stretch=name == 'reason')
        self.tree.tag_configure('feed', foreground='#555555')
        self.tree.pack(fill='both', expand=True, padx=6, pady=(0, 6))
        self.note = ttk.Label(self, text='', padding=(6, 0, 6, 6))
        self.note.pack(fill='x')
        self.refresh()

    def prefill(self, ticker: str = ''):
        self.v['ticker'].set((ticker or '').strip().upper())

    def request(self) -> dict:
        sessions = [s for s in picks.SESSIONS if self.v[s].get()]
        if not sessions:
            raise picks.PickError('choose at least one session')
        return dict(ticker=self.v['ticker'].get(), reason=self.v['reason'].get(), expires=self.v['expires'].get(),
                    size_factor=self.v['size'].get(), sessions=sessions, priority=self.v['priority'].get())

    def add(self):
        try:
            r = picks.add(self.root, source=picks.manual_source(self.user), **self.request())
        except (picks.PickError, OSError) as error:
            messagebox.showerror('Hot pick', str(error), parent=self)
            return
        extra = ' (above 1: capped by pick_size_factor_max)' if r['size_factor'] > 1 else ''
        self.say(f"hot pick {r['ticker']} added until {r['expires_at'][5:16].replace('T', ' ')}{extra}")
        self.v['reason'].set('')
        self.refresh()

    def remove(self):
        sel = self.tree.selection()
        if not sel:
            return
        pid = sel[0]
        values = self.tree.item(pid, 'values')
        if not messagebox.askyesno('Hot pick', f"Remove {values[0]}? The feeds stay out of it for the rest of the day.",
                                   parent=self):
            return
        try:
            picks.remove(self.root, values[0], '', 'removed in the manual trade window', picks.manual_source(self.user))
        except (picks.PickError, OSError) as error:
            messagebox.showerror('Hot pick', str(error), parent=self)
            return
        self.say(f"hot pick {values[0]} removed")
        self.refresh()

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        try:
            active, blocked = picks.fold_state(picks.read_requests(self.root), picks.eastern_now())
        except OSError as error:
            self.note.configure(text=f"picks not read: {error}")
            return
        for p in active:
            self.tree.insert('', 'end', iid=p['id'], tags=('' if picks.is_manual(p['source']) else 'feed',), values=(
                p['ticker'], p['source'], p['expires_at'][5:16].replace('T', ' '), ','.join(p.get('sessions') or []),
                p.get('priority'), f"{float(p.get('size_factor') or 1):g}", p.get('side'), p.get('reason') or ''))
        text = f"{len(active)} active hot pick(s) in {picks.folder(self.root)}"
        if blocked:
            text += '; kept out of the feeds: ' + ', '.join(f"{t} until {u[11:16]}" for t, u in blocked.items())
        self.note.configure(text=text)

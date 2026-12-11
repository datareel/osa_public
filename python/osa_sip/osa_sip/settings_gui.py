# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The OSA settings GUI (Tk): view and change every SIP process manager and SIP trader setting.

  automate/osa_settings_gui.sh            (or python/osa_sip/osa_sip_settings.py gui)

Tabs:
  SIP trader       trade_settings.json, by group; each setting explains itself and shows its default
  SIP process manager the manager's config.json, with table editors for the schedule and profiles
  Change history      every recorded change, its note, old and new values; restore any earlier version

The impact panel on the right shows what the edited settings do next to what the saved ones do: sizing
and an example trade, AGBRF today, positions by market conditions and the trading day (trader), or the
simulated day of SIP runs (manager). Saving goes through settings_store: checks, a note, a backup of the
old file and a change record. Nothing is written until Save.
"""

from __future__ import annotations

import copy
import datetime
import json
import os
import subprocess
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import messagebox, ttk

from . import manager as mgr
from . import settings_catalog as catalog
from . import settings_impact as impact
from . import settings_store as store
from .window_icon import set_window_icon

WEEKDAYS = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')
PROFILE_COLORS = ('#2f6fb3', '#2a9d8f', '#e9a03b', '#9b5de5', '#e76f51', '#6c757d')
TIMELINE_COLORS = {'entry': '#2a9d8f', 'manage': '#a8c5e6', 'flatten': '#d62828', 'idle': '#d9d9d9'}
CHANGED_BG = '#fff4ce'
ERROR_BG = '#ffd6d6'


# ------------------------------------------------------------------------------------------------
# Values as text
# ------------------------------------------------------------------------------------------------
def to_text(kind: str, value) -> str:
    if value is None:
        return ''
    if kind == 'symbols':
        return ', '.join(value)
    if kind in ('ints', 'sessions'):
        return ', '.join(str(v) for v in value)
    if kind == 'float':
        return f"{value:g}" if isinstance(value, (int, float)) else str(value)
    return str(value)


def from_text(kind: str, text: str):
    """Parse an entry's text for a setting kind; raises ValueError with a readable message."""
    text = text.strip()
    if kind == 'float':
        try:
            return float(text)
        except ValueError:
            raise ValueError(f"{text!r} is not a number") from None
    if kind == 'int':
        try:
            f = float(text)
        except ValueError:
            raise ValueError(f"{text!r} is not a whole number") from None
        if f != int(f):
            raise ValueError(f"{text!r} is not a whole number")
        return int(f)
    if kind == 'time':
        if store.hhmm_minutes(text) is None:
            raise ValueError(f"{text!r} is not a time HH:MM (24 hour, US Eastern)")
        return text
    if kind == 'date':
        if text:
            try:
                datetime.date.fromisoformat(text)
            except ValueError:
                raise ValueError(f"{text!r} is not a date YYYY-MM-DD") from None
        return text
    if kind == 'symbols':
        return [s.upper() for s in text.replace(',', ' ').split() if s]
    if kind == 'sessions':
        out = [s.lower() for s in text.replace(',', ' ').split() if s]
        bad = [s for s in out if s not in ('pre', 'regular', 'post')]
        if bad:
            raise ValueError(f"{', '.join(bad)}: sessions are pre, regular, post")
        return out
    if kind == 'ints':
        try:
            return [int(s) for s in text.replace(',', ' ').split() if s]
        except ValueError:
            raise ValueError(f"{text!r} is not a list of whole numbers") from None
    if kind == 'text':
        if not text:
            raise ValueError("must not be empty")
        return text
    return text


# ------------------------------------------------------------------------------------------------
# Small widgets
# ------------------------------------------------------------------------------------------------
class Scrolled(ttk.Frame):
    """A vertically scrolling frame: put widgets in .inner."""

    def __init__(self, parent, **kw):
        super().__init__(parent, **kw)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        bar = ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas)
        self.inner.bind('<Configure>', lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.window = self.canvas.create_window((0, 0), window=self.inner, anchor='nw')
        self.canvas.bind('<Configure>', lambda e: self.canvas.itemconfigure(self.window, width=e.width))
        self.canvas.configure(yscrollcommand=bar.set)
        self.canvas.pack(side='left', fill='both', expand=True)
        bar.pack(side='right', fill='y')
        for seq in ('<Button-4>', '<Button-5>', '<MouseWheel>'):
            self.bind_all(seq, self._wheel, add='+')

    def _wheel(self, event):
        w = self.winfo_containing(event.x_root, event.y_root)
        while w is not None and w is not self:
            w = w.master
        if w is None:
            return
        step = -1 if getattr(event, 'num', 0) == 4 or getattr(event, 'delta', 0) > 0 else 1
        self.canvas.yview_scroll(step * 3, 'units')

    def top(self):
        self.canvas.yview_moveto(0)


def text_widget(parent, height=10, wrap='word'):
    frame = ttk.Frame(parent)
    t = tk.Text(frame, height=height, wrap=wrap, borderwidth=1, relief='solid', padx=6, pady=4)
    bar = ttk.Scrollbar(frame, orient='vertical', command=t.yview)
    t.configure(yscrollcommand=bar.set)
    t.pack(side='left', fill='both', expand=True)
    bar.pack(side='right', fill='y')
    t.tag_configure('h', font=('TkDefaultFont', 11, 'bold'), spacing1=6, spacing3=2)
    t.tag_configure('b', font=('TkDefaultFont', 10, 'bold'))
    t.tag_configure('dim', foreground='#666666')
    t.tag_configure('warn', foreground='#9a5b00')
    t.tag_configure('err', foreground='#b00020')
    t.tag_configure('new', foreground='#0b6e4f', font=('TkDefaultFont', 10, 'bold'))
    t.tag_configure('mono', font=('TkFixedFont', 9))
    return frame, t


def fill(t: tk.Text, parts):
    """Replace a Text's content with [(text, tag)] parts."""
    t.configure(state='normal')
    t.delete('1.0', 'end')
    for text, tag in parts:
        t.insert('end', text, tag or ())
    t.configure(state='disabled')


class TableEditor(ttk.Frame):
    """
    A list of rows (a Treeview) with Add / Edit / Delete / Up / Down. columns: [(name, kind, width)];
    kinds: text, time, int, float, bool, nint (whole number or empty), choice:<callable>, args.
    get/set work on lists of row lists; on_change(rows) runs after every edit.
    """

    def __init__(self, parent, columns, on_change, height=6, fixed_rows=False, row_help=''):
        super().__init__(parent)
        self.columns, self.on_change, self.rows = columns, on_change, []
        self.row_help = row_help
        self.tree = ttk.Treeview(self, columns=[c[0] for c in columns], show='headings', height=height,
                                 selectmode='browse')
        for name, kind, width in columns:
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, stretch=(kind == 'args'))
        self.tree.grid(row=0, column=0, sticky='nsew')
        self.tree.bind('<Double-1>', lambda e: self.edit())
        buttons = ttk.Frame(self)
        buttons.grid(row=0, column=1, sticky='n', padx=(4, 0))
        names = ('Edit',) if fixed_rows else ('Add', 'Edit', 'Delete', 'Up', 'Down')
        for name in names:
            ttk.Button(buttons, text=name, width=7, command=getattr(self, name.lower())).pack(pady=1)
        self.columnconfigure(0, weight=1)

    def set(self, rows):
        self.rows = [list(r) for r in rows]
        self._show()

    def _show(self, select=None):
        self.tree.delete(*self.tree.get_children())
        for i, row in enumerate(self.rows):
            vals = []
            for (name, kind, _), v in zip(self.columns, row):
                if kind == 'bool':
                    v = 'yes' if v else 'no'
                elif kind == 'args':
                    v = ' '.join(v)
                elif v is None:
                    v = ''
                vals.append(v)
            self.tree.insert('', 'end', iid=str(i), values=vals)
        if select is not None and 0 <= select < len(self.rows):
            self.tree.selection_set(str(select))

    def _sel(self):
        s = self.tree.selection()
        return int(s[0]) if s else None

    def _changed(self, select=None):
        self._show(select)
        self.on_change([list(r) for r in self.rows])

    def add(self):
        blank = []
        for name, kind, _ in self.columns:
            blank.append({'bool': False, 'int': 1, 'float': 1.0, 'args': [], 'nint': None, 'time': '09:30'}
                         .get(kind, ''))
        row = RowDialog(self, 'Add a row', self.columns, blank, self.row_help).result
        if row is not None:
            self.rows.append(row)
            self._changed(len(self.rows) - 1)

    def edit(self):
        i = self._sel()
        if i is None:
            return
        row = RowDialog(self, 'Edit the row', self.columns, self.rows[i], self.row_help).result
        if row is not None:
            self.rows[i] = row
            self._changed(i)

    def delete(self):
        i = self._sel()
        if i is not None:
            del self.rows[i]
            self._changed(min(i, len(self.rows) - 1))

    def up(self):
        i = self._sel()
        if i:
            self.rows[i - 1], self.rows[i] = self.rows[i], self.rows[i - 1]
            self._changed(i - 1)

    def down(self):
        i = self._sel()
        if i is not None and i < len(self.rows) - 1:
            self.rows[i + 1], self.rows[i] = self.rows[i], self.rows[i + 1]
            self._changed(i + 1)


class RowDialog(tk.Toplevel):
    """Edit one table row; .result is the new row or None (cancelled)."""

    def __init__(self, parent, title, columns, row, help_text=''):
        super().__init__(parent)
        self.title(title)
        self.transient(parent.winfo_toplevel())
        self.columns, self.result, self.vars = columns, None, []
        body = ttk.Frame(self, padding=10)
        body.pack(fill='both', expand=True)
        if help_text:
            ttk.Label(body, text=help_text, wraplength=460, foreground='#555').grid(row=0, column=0, columnspan=2,
                                                                                  sticky='w', pady=(0, 8))
        for i, ((name, kind, _), value) in enumerate(zip(columns, row), start=1):
            ttk.Label(body, text=name).grid(row=i, column=0, sticky='nw', padx=(0, 8), pady=2)
            if kind == 'bool':
                var = tk.BooleanVar(value=bool(value))
                ttk.Checkbutton(body, variable=var).grid(row=i, column=1, sticky='w')
            elif kind.startswith('choice:'):
                var = tk.StringVar(value=value or '')
                ttk.Combobox(body, textvariable=var, values=getattr(self, '_choices', None) or
                             columns_choices(kind), state='readonly').grid(row=i, column=1, sticky='we')
            elif kind == 'args':
                var = ArgsVar(value)
                ArgsEditor(body, var).grid(row=i, column=1, sticky='nsew')
                body.rowconfigure(i, weight=1)
            else:
                var = tk.StringVar(value='' if value is None else to_text('float' if kind == 'float' else 'text',
                                                                           value))
                ttk.Entry(body, textvariable=var, width=30).grid(row=i, column=1, sticky='we')
            self.vars.append(var)
        body.columnconfigure(1, weight=1)
        self.error = ttk.Label(body, foreground='#b00020', wraplength=460)
        self.error.grid(row=len(columns) + 1, column=0, columnspan=2, sticky='w')
        buttons = ttk.Frame(body)
        buttons.grid(row=len(columns) + 2, column=0, columnspan=2, sticky='e', pady=(8, 0))
        ttk.Button(buttons, text='OK', command=self.ok).pack(side='left', padx=2)
        ttk.Button(buttons, text='Cancel', command=self.destroy).pack(side='left', padx=2)
        self.bind('<Escape>', lambda e: self.destroy())
        self.wait_visibility()
        self.grab_set()
        self.wait_window()

    def ok(self):
        row = []
        try:
            for (name, kind, _), var in zip(self.columns, self.vars):
                v = var.get()
                if kind == 'bool' or kind == 'args':
                    row.append(v)
                elif kind == 'nint':
                    row.append(None if not str(v).strip() else from_text('int', v))
                elif kind in ('int', 'float', 'time'):
                    row.append(from_text(kind, v))
                else:
                    if not str(v).strip():
                        raise ValueError(f"{name} must not be empty")
                    row.append(str(v).strip())
        except ValueError as error:
            self.error.configure(text=str(error))
            return
        self.result = row
        self.destroy()


_CHOICES = {}


def columns_choices(kind):
    fn = _CHOICES.get(kind)
    return fn() if fn else []


class ArgsVar:
    """Holds an analyzer option list for ArgsEditor (get/set like a Tk variable)."""

    def __init__(self, value):
        self.value = list(value or [])

    def get(self):
        return list(self.value)

    def set(self, value):
        self.value = list(value)


class ArgsEditor(ttk.Frame):
    """osa_sip_analyzer.py options as (option, value) rows, with each option's help."""

    def __init__(self, parent, var: ArgsVar, on_change=None):
        super().__init__(parent)
        self.var, self.on_change = var, on_change
        self.known = store.analyzer_options()
        self.tree = ttk.Treeview(self, columns=('option', 'value'), show='headings', height=4, selectmode='browse')
        self.tree.heading('option', text='option')
        self.tree.heading('value', text='value')
        self.tree.column('option', width=200)
        self.tree.column('value', width=90)
        self.tree.grid(row=0, column=0, rowspan=2, sticky='nsew')
        self.tree.bind('<<TreeviewSelect>>', self._selected)
        form = ttk.Frame(self)
        form.grid(row=0, column=1, sticky='nw', padx=6)
        self.opt = tk.StringVar()
        self.val = tk.StringVar()
        ttk.Label(form, text='option').grid(row=0, column=0, sticky='w')
        box = ttk.Combobox(form, textvariable=self.opt, values=sorted(self.known), width=28)
        box.grid(row=0, column=1, sticky='w')
        box.bind('<<ComboboxSelected>>', lambda e: self._describe())
        ttk.Label(form, text='value').grid(row=1, column=0, sticky='w')
        ttk.Entry(form, textvariable=self.val, width=16).grid(row=1, column=1, sticky='w')
        bf = ttk.Frame(form)
        bf.grid(row=2, column=0, columnspan=2, sticky='w', pady=2)
        ttk.Button(bf, text='Add / update', command=self.put).pack(side='left')
        ttk.Button(bf, text='Remove', command=self.remove).pack(side='left', padx=2)
        self.help = ttk.Label(self, wraplength=360, foreground='#555', justify='left')
        self.help.grid(row=1, column=1, sticky='nw', padx=6)
        self.columnconfigure(0, weight=1)
        self._show()

    def _pairs(self):
        return store.args_to_pairs(self.var.get())

    def _show(self):
        self.tree.delete(*self.tree.get_children())
        for i, (k, v) in enumerate(self._pairs()):
            self.tree.insert('', 'end', iid=str(i), values=(k, v))

    def _selected(self, _e=None):
        s = self.tree.selection()
        if s:
            k, v = self._pairs()[int(s[0])]
            self.opt.set(k)
            self.val.set(v)
            self._describe()

    def _describe(self):
        info = self.known.get(self.opt.get())
        if not info:
            self.help.configure(text='Not an analyzer option.' if self.opt.get() else '')
            return
        extra = f" Choices: {', '.join(info['choices'])}." if info['choices'] else ''
        extra += '' if info['takes_value'] else ' (a switch: no value)'
        self.help.configure(text=info['help'] + extra)

    def put(self):
        k, v = self.opt.get().strip(), self.val.get().strip()
        if k not in self.known:
            self.help.configure(text=f"{k or '(empty)'} is not an osa_sip_analyzer.py option")
            return
        if self.known[k]['takes_value'] and not v:
            self.help.configure(text=f"{k} needs a value")
            return
        if not self.known[k]['takes_value']:
            v = ''
        pairs = [(a, b) for a, b in self._pairs() if a != k] + [(k, v)]
        self.var.set(store.pairs_to_args(pairs))
        self._show()
        if self.on_change:
            self.on_change(self.var.get())

    def remove(self):
        s = self.tree.selection()
        if not s:
            return
        pairs = self._pairs()
        del pairs[int(s[0])]
        self.var.set(store.pairs_to_args(pairs))
        self._show()
        if self.on_change:
            self.on_change(self.var.get())

    def set(self, value):
        self.var.set(value)
        self._show()


# ------------------------------------------------------------------------------------------------
# One settings file
# ------------------------------------------------------------------------------------------------
class ConfigTab(ttk.Frame):
    """Settings of one target: the list, the group form, and the about / impact / changes panels."""

    def __init__(self, parent, app, target: store.Target):
        super().__init__(parent)
        self.app, self.target = app, target
        self.spec = target.catalog
        self.defaults = target.defaults()
        self.loaded = target.read()
        self.overrides = copy.deepcopy(self.loaded.overrides)
        self.invalid = {}                   # key -> message of an entry that doesn't parse
        self.rows = {}                      # key -> {'frame', 'set', 'label', ...} of the shown group
        self.group = None
        self.focus_key = None
        self._impact_job = None
        self._build()
        self.show_group(target.groups[0].name)
        self.refresh_all()

    # -- layout --
    def _build(self):
        top = ttk.Frame(self, padding=(6, 4))
        top.pack(fill='x')
        self.banner = ttk.Label(top, font=('TkDefaultFont', 10, 'bold'))
        self.banner.pack(side='left')
        ttk.Button(top, text='Save…', command=self.save).pack(side='right', padx=2)
        ttk.Button(top, text='Check', command=self.check).pack(side='right', padx=2)
        ttk.Button(top, text='Discard edits', command=self.discard).pack(side='right', padx=2)
        ttk.Button(top, text='Reload from disk', command=self.reload).pack(side='right', padx=2)
        self.extra_buttons(top)
        self.notice = ttk.Label(self, foreground='#9a5b00', padding=(8, 0))
        self.notice.pack(fill='x')

        panes = ttk.PanedWindow(self, orient='horizontal')
        panes.pack(fill='both', expand=True, padx=4, pady=4)

        left = ttk.Frame(panes)
        self.search = tk.StringVar()
        row = ttk.Frame(left)
        row.pack(fill='x')
        ttk.Label(row, text='Find').pack(side='left')
        entry = ttk.Entry(row, textvariable=self.search)
        entry.pack(side='left', fill='x', expand=True, padx=4)
        self.search.trace_add('write', lambda *a: self.refresh_tree())
        self.tree = ttk.Treeview(left, columns=('value', 'state'), show='tree headings', selectmode='browse')
        self.tree.heading('#0', text='Setting')
        self.tree.heading('value', text='Value')
        self.tree.heading('state', text='')
        self.tree.column('#0', width=230)
        self.tree.column('value', width=150)
        self.tree.column('state', width=70)
        self.tree.tag_configure('edited', background=CHANGED_BG)
        self.tree.tag_configure('invalid', background=ERROR_BG)
        self.tree.tag_configure('group', font=('TkDefaultFont', 10, 'bold'))
        self.tree.pack(fill='both', expand=True, pady=(4, 0))
        self.tree.bind('<<TreeviewSelect>>', self._tree_select)
        legend = ttk.Label(left, foreground='#555', wraplength=400, justify='left',
                           text="set = in the file   ● = edited, not saved   ✖ = not valid")
        legend.pack(fill='x')
        panes.add(left, weight=2)

        mid = ttk.Frame(panes)
        self.group_title = ttk.Label(mid, font=('TkDefaultFont', 12, 'bold'))
        self.group_title.pack(anchor='w')
        self.group_about = ttk.Label(mid, wraplength=520, justify='left', foreground='#444')
        self.group_about.pack(anchor='w', fill='x', pady=(0, 4))
        mid.bind('<Configure>', lambda e: self.group_about.configure(wraplength=max(200, e.width - 20)))
        self.form = Scrolled(mid)
        self.form.pack(fill='both', expand=True)
        panes.add(mid, weight=4)

        right = ttk.Notebook(panes)
        f, self.about = text_widget(right, height=12)
        right.add(f, text='About this setting')
        self.impact_frame = ttk.Frame(right)
        right.add(self.impact_frame, text='Impact')
        self.build_impact(self.impact_frame)
        f, self.pending = text_widget(right)
        right.add(f, text='Edits')
        f, self.preview = text_widget(right, wrap='none')
        right.add(f, text='File to write')
        self.right = right
        panes.add(right, weight=4)

    def extra_buttons(self, frame):
        pass

    def build_impact(self, frame):
        pass

    # -- values --
    def effective(self, overrides=None):
        return self.target.effective(self.overrides if overrides is None else overrides)

    def saved_effective(self):
        return self.target.effective(self.loaded.overrides)

    def value(self, key):
        return self.effective().get(key)

    def is_edited(self, key):
        return self.overrides.get(key, '<unset>') != self.loaded.overrides.get(key, '<unset>')

    def unsaved(self) -> int:
        keys = set(self.overrides) | set(self.loaded.overrides)
        return sum(1 for k in keys if self.is_edited(k))

    def set_value(self, key, value):
        self.invalid.pop(key, None)
        self.overrides[key] = value
        self.after_edit(key)

    def set_invalid(self, key, message):
        self.invalid[key] = message
        self.after_edit(key)

    def reset(self, key):
        self.invalid.pop(key, None)
        self.overrides.pop(key, None)
        self.after_edit(key)
        self.show_group(self.group, keep_scroll=True)

    def after_edit(self, key):
        self.refresh_tree_row(key)
        self.refresh_row(key)
        self.refresh_pending()
        self.refresh_about(key)
        self.app.refresh_status()
        if self._impact_job:
            self.after_cancel(self._impact_job)
        self._impact_job = self.after(500, self.refresh_impact)

    # -- the list --
    def refresh_tree(self):
        open_groups = {self.tree.item(i, 'text') for i in self.tree.get_children() if self.tree.item(i, 'open')}
        self.tree.delete(*self.tree.get_children())
        q = self.search.get().strip().lower()
        for g in self.target.groups:
            match = [s for s in g.settings if not q or q in (s.key + s.label + s.help + s.impact).lower()]
            if not match:
                continue
            gid = self.tree.insert('', 'end', text=g.name, values=('', ''), tags=('group',),
                                   open=bool(q) or g.name in open_groups or g.name == self.group)
            for s in match:
                self.tree.insert(gid, 'end', iid=f"k:{s.key}", text=s.label)
                self.refresh_tree_row(s.key)

    def refresh_tree_row(self, key):
        iid = f"k:{key}"
        if not self.tree.exists(iid):
            return
        spec = self.spec[key]
        v = self.value(key)
        text = summary(spec.kind, v)
        state = '✖' if key in self.invalid else ('●' if self.is_edited(key) else ('set' if key in self.overrides else ''))
        tags = ('invalid',) if key in self.invalid else ('edited',) if self.is_edited(key) else ()
        self.tree.item(iid, values=(text, state), tags=tags)

    def _tree_select(self, _e=None):
        s = self.tree.selection()
        if not s:
            return
        iid = s[0]
        if iid.startswith('k:'):
            key = iid[2:]
            group = next(g.name for g in self.target.groups if any(x.key == key for x in g.settings))
            if group != self.group:
                self.show_group(group)
            self.focus(key)
        else:
            self.show_group(self.tree.item(iid, 'text'))

    def focus(self, key):
        self.focus_key = key
        self.refresh_about(key)
        row = self.rows.get(key)
        if row:
            self.update_idletasks()
            y = row['frame'].winfo_y()
            h = max(1, self.form.inner.winfo_height())
            self.form.canvas.yview_moveto(max(0.0, (y - 10) / h))
            for k, r in self.rows.items():
                r['frame'].configure(style='Focus.TFrame' if k == key else 'TFrame')

    # -- the group form --
    def show_group(self, name, keep_scroll=False):
        self.group = name
        g = next(g for g in self.target.groups if g.name == name)
        self.group_title.configure(text=g.name)
        self.group_about.configure(text=g.about)
        for w in self.form.inner.winfo_children():
            w.destroy()
        self.rows = {}
        for spec in g.settings:
            self.rows[spec.key] = self.make_row(self.form.inner, spec)
            self.rows[spec.key]['frame'].pack(fill='x', pady=3, padx=2)
        if not keep_scroll:
            self.form.top()

    def make_row(self, parent, spec):
        frame = ttk.Frame(parent, padding=(4, 3))
        head = ttk.Frame(frame)
        head.pack(fill='x')
        label = ttk.Label(head, text=spec.label, font=('TkDefaultFont', 10, 'bold'))
        label.pack(side='left')
        ttk.Label(head, text=f"  {spec.key}", foreground='#777').pack(side='left')
        ttk.Button(head, text='Reset to default', command=lambda k=spec.key: self.reset(k)).pack(side='right')
        badge = ttk.Label(head, foreground='#9a5b00', width=12, anchor='e')
        badge.pack(side='right', padx=6)
        body = ttk.Frame(frame)
        body.pack(fill='x', pady=(2, 0))
        editor = self.make_editor(body, spec)
        editor.pack(side='left', fill='x', expand=spec.kind in ('windows', 'anchors', 'profiles', 'args', 'json',
                                                                 'profile_minutes', 'profile_order', 'dates'))
        if spec.unit:
            ttk.Label(body, text=spec.unit).pack(side='left', padx=4)
        default = ttk.Label(frame, foreground='#555', wraplength=560, justify='left')
        default.pack(fill='x')
        frame.bind('<Configure>', lambda e, w=default: w.configure(wraplength=max(200, e.width - 20)), add='+')
        error = ttk.Label(frame, foreground='#b00020')
        error.pack(fill='x')
        for w in (frame, head, body, label):
            w.bind('<Button-1>', lambda e, k=spec.key: self.focus(k), add='+')
        row = {'frame': frame, 'badge': badge, 'default': default, 'error': error}
        self.rows[spec.key] = row
        self.refresh_row(spec.key, row)
        return row

    def make_editor(self, parent, spec):
        key, kind, value = spec.key, spec.kind, self.value(spec.key)

        def focus_in(_e=None, k=key):
            self.focus_key = k
            self.refresh_about(k)

        if kind == 'bool':
            var = tk.BooleanVar(value=bool(value))
            w = ttk.Checkbutton(parent, text='on', variable=var,
                                command=lambda: self.set_value(key, bool(var.get())))
        elif kind == 'choice':
            var = tk.StringVar(value=catalog.choice_value(key, value))
            w = ttk.Combobox(parent, textvariable=var, values=spec.choices, state='readonly', width=14)
            w.bind('<<ComboboxSelected>>', lambda e: self.set_value(key, var.get()))
        elif kind in ('float', 'int', 'time', 'date', 'symbols', 'text'):
            var = tk.StringVar(value=to_text(kind, value))
            if kind in ('float', 'int'):
                lo = spec.min if spec.min is not None else -1e9
                hi = spec.max if spec.max is not None else 1e9
                inc = 1 if kind == 'int' else step_for(value)
                w = ttk.Spinbox(parent, textvariable=var, from_=lo, to=hi, increment=inc, width=14)
            else:
                width = {'symbols': 50, 'text': 50, 'date': 14, 'time': 8}[kind]
                w = ttk.Entry(parent, textvariable=var, width=width)

            def changed(*_a, k=key, kd=kind, v=var):
                text = v.get()
                if text == to_text(kd, self.value(k)) and k not in self.invalid:
                    return
                try:
                    self.set_value(k, from_text(kd, text))
                except ValueError as error:
                    self.set_invalid(k, str(error))
            var.trace_add('write', changed)
        elif kind == 'weekdays':
            w = ttk.Frame(parent)
            vars_ = []

            def days_changed():
                self.set_value(key, [i for i, v in enumerate(vars_) if v.get()])
            for i, name in enumerate(WEEKDAYS):
                v = tk.BooleanVar(value=i in (value or []))
                vars_.append(v)
                ttk.Checkbutton(w, text=name, variable=v, command=days_changed).pack(side='left')
        elif kind == 'checks':
            w = ttk.Frame(parent)
            cvars = []

            def checks_changed():
                self.set_value(key, [c for c, v in zip(catalog.TECH_CHECKS, cvars) if v.get()])
            for c in catalog.TECH_CHECKS:
                v = tk.BooleanVar(value=c in (value or []))
                cvars.append(v)
                ttk.Checkbutton(w, text=c, variable=v, command=checks_changed).pack(side='left')
        elif kind == 'ratings':
            w = ttk.Frame(parent)
            rvars = []

            def ratings_changed():
                self.set_value(key, [r for r, v in zip(catalog.NEWS_RATINGS, rvars) if v.get()])
            for r in catalog.NEWS_RATINGS:
                v = tk.BooleanVar(value=r in (value or []))
                rvars.append(v)
                ttk.Checkbutton(w, text=r, variable=v, command=ratings_changed).pack(side='left')
        elif kind == 'json':
            w = ttk.Frame(parent)
            t = tk.Text(w, height=8, width=70, borderwidth=1, relief='solid', font='TkFixedFont')
            t.insert('1.0', json.dumps(value, indent=1))
            t.pack(side='left', fill='x', expand=True)

            def json_changed(_e=None):
                t.edit_modified(False)
                try:
                    v = json.loads(t.get('1.0', 'end').strip() or '{}')
                except ValueError as error:
                    self.set_invalid(key, f"not valid JSON: {error}")
                    return
                why = catalog.json_check(key, v)
                if why:
                    self.set_invalid(key, why)
                elif v != self.value(key) or key in self.invalid:
                    self.set_value(key, v)
            t.bind('<<Modified>>', json_changed)
            t.bind('<FocusIn>', focus_in, add='+')
        elif kind == 'dates':
            w = ttk.Frame(parent)
            t = tk.Text(w, height=5, width=14, borderwidth=1, relief='solid')
            t.insert('1.0', '\n'.join(value or []))
            t.pack(side='left')
            ttk.Label(w, text='One date per line (YYYY-MM-DD).\nSorted when saved.', foreground='#555',
                      justify='left').pack(side='left', padx=6, anchor='n')

            def dates_changed(_e=None):
                t.edit_modified(False)
                items = [x.strip() for x in t.get('1.0', 'end').replace(',', '\n').split('\n') if x.strip()]
                bad = [x for x in items if not _is_date(x)]
                if bad:
                    self.set_invalid(key, f"not a date YYYY-MM-DD: {', '.join(bad)}")
                elif items != (self.value(key) or []) or key in self.invalid:
                    self.set_value(key, sorted(set(items)))
            t.bind('<<Modified>>', dates_changed)
            t.bind('<FocusIn>', focus_in, add='+')
        elif kind == 'windows':
            w = TableEditor(parent, [('from', 'time', 70), ('to', 'time', 70), ('every N min', 'int', 90)],
                            lambda rows: self.set_value(key, rows), height=7,
                            row_help="Runs start at from, from + N, ... up to (not at) to. US Eastern.")
            w.set(value)
        elif kind == 'anchors':
            w = TableEditor(parent, [('name', 'text', 120), ('at', 'time', 60), ('finish_before', 'bool', 90),
                                     ('preempt', 'bool', 70), ('publish_within_min', 'nint', 120)],
                            lambda rows: self.set_value(key, [
                                {'name': r[0], 'at': r[1], 'finish_before': r[2], 'preempt': r[3],
                                 'publish_within_min': r[4]} for r in rows]), height=4,
                            row_help="finish_before: earlier runs end before 'at'. preempt: a run still going "
                                     "is stopped. publish_within_min: empty = the richest profile.")
            w.set([[a.get('name'), a.get('at'), a.get('finish_before', False), a.get('preempt', False),
                    a.get('publish_within_min')] for a in value])
        elif kind == 'profiles':
            w = TableEditor(parent, [('profile', 'text', 90), ('analyzer options', 'args', 360)],
                            lambda rows: self.set_value(key, {r[0]: r[1] for r in rows}), height=4,
                            row_help="Options added to run_osa_sip_model.sh's defaults for runs of this profile. "
                                     "Pick an option to see what it does.")
            w.set([[k, v] for k, v in value.items()])
        elif kind == 'profile_order':
            _CHOICES['choice:profiles'] = lambda: list(self.value('profiles'))
            w = TableEditor(parent, [('profile', 'choice:profiles', 120)],
                            lambda rows: self.set_value(key, [r[0] for r in rows]), height=4,
                            row_help="Richest first. Use Up / Down to change the order.")
            w.set([[p] for p in value])
        elif kind == 'profile_minutes':
            w = TableEditor(parent, [('profile', 'text', 100), ('minutes', 'float', 80)],
                            lambda rows: self.set_value(key, {r[0]: r[1] for r in rows}), height=4)
            w.set([[k, v] for k, v in value.items()])
        elif kind == 'args':
            var = ArgsVar(value)
            w = ArgsEditor(parent, var, on_change=lambda v: self.set_value(key, v))
        else:
            w = ttk.Label(parent, text=json.dumps(value))
        w.bind('<FocusIn>', focus_in, add='+')
        for child in w.winfo_children():
            child.bind('<FocusIn>', focus_in, add='+')
        return w

    def refresh_row(self, key, row=None):
        row = row or self.rows.get(key)
        if not row:
            return
        spec = self.spec[key]
        d = self.defaults.get(key)
        saved = self.saved_effective().get(key)
        parts = [f"Default {summary(spec.kind, d)}"]
        if saved != d:
            parts.append(f"saved {summary(spec.kind, saved)}")
        if spec.live and self.target.shared:
            parts.append(f"live mode uses {spec.live} instead")
        row['default'].configure(text='  ·  '.join(parts))
        if key in self.invalid:
            row['badge'].configure(text='not valid', foreground='#b00020')
        elif self.is_edited(key):
            row['badge'].configure(text='● edited', foreground='#9a5b00')
        elif key in self.overrides:
            row['badge'].configure(text='set in file', foreground='#2f6fb3')
        else:
            row['badge'].configure(text='default', foreground='#777')
        row['error'].configure(text=self.invalid.get(key, ''))

    # -- right panels --
    def refresh_about(self, key):
        if key is None or key not in self.spec:
            return
        s = self.spec[key]
        parts = [(s.label + '\n', 'h'), (f"{s.key}", 'dim'), (f"   ({s.kind}{', ' + s.unit if s.unit else ''})\n\n", 'dim'),
                 ('What it is\n', 'b'), (s.help + '\n\n', None)]
        if s.impact:
            parts += [('What changing it does\n', 'b'), (s.impact + '\n\n', None)]
        if s.caution:
            parts += [('Careful: ', 'warn'), (s.caution + '\n\n', 'warn')]
        if s.live and self.target.shared:
            parts += [(f"Live mode replaces it with {s.live}.\n\n", 'dim')]
        rng = []
        if s.min is not None:
            rng.append(f"lowest {s.min:g}")
        if s.max is not None:
            rng.append(f"highest {s.max:g}")
        if s.choices:
            rng.append('one of ' + ', '.join(s.choices))
        if rng:
            parts += [('Allowed: ' + ', '.join(rng) + '\n', 'dim')]
        parts += [('Default: ', 'b'), (summary(s.kind, self.defaults.get(key), full=True) + '\n', None),
                  ('Saved:   ', 'b'), (summary(s.kind, self.saved_effective().get(key), full=True) + '\n', None),
                  ('Now:     ', 'b'), (summary(s.kind, self.value(key), full=True) + '\n',
                                       'new' if self.is_edited(key) else None)]
        if key in self.invalid:
            parts += [('\n' + self.invalid[key] + '\n', 'err')]
        fill(self.about, parts)

    def refresh_pending(self):
        changes = store.diff(self.saved_effective(), self.effective())
        parts = []
        if self.invalid:
            parts.append(('Not valid (fix before saving)\n', 'err'))
            for k, msg in self.invalid.items():
                parts.append((f"  {k}: {msg}\n", 'err'))
            parts.append(('\n', None))
        if not changes and not self.invalid:
            parts.append(('No edits. The settings match the file on disk.\n', 'dim'))
        for c in changes:
            spec = self.spec.get(c['key'])
            parts += [(f"{spec.label if spec else c['key']}", 'b'), (f"  {c['key']}\n", 'dim'),
                      (f"   {summary(spec.kind if spec else '', c['old'], full=True)}  →  ", None),
                      (summary(spec.kind if spec else '', c['new'], full=True) + '\n', 'new')]
        resets = [k for k in self.loaded.overrides if k not in self.overrides]
        if resets:
            parts.append((f"\nBack to the default (removed from the file): {', '.join(resets)}\n", 'dim'))
        fill(self.pending, parts)
        fill(self.preview, [(self.target.render(self.overrides, self.loaded.comments), 'mono')])

    def refresh_impact(self):
        pass

    def refresh_all(self):
        self.refresh_tree()
        self.refresh_pending()
        self.refresh_about(self.focus_key or self.target.groups[0].settings[0].key)
        self.refresh_banner()
        self.refresh_impact()
        self.app.refresh_status()

    def refresh_banner(self):
        live = self.app.live_paths
        self.banner.configure(text=f"{self.target.title}: {self.target.path}" + ('   (LIVE)' if live else ''),
                              foreground='#b00020' if live else '#2f6fb3')
        notes = []
        if self.loaded.error:
            notes.append(f"⚠ {self.loaded.error}")
        if not self.loaded.exists:
            notes.append("The file does not exist yet: every setting is at its default. Saving creates it.")
        if self.app.store.changed_outside(self.target):
            notes.append("⚠ The file was changed outside this GUI since its last recorded save "
                         "(the change history doesn't have that edit).")
        self.notice.configure(text='\n'.join(notes))

    def poll_disk(self):
        """Warn when the file changes on disk under unsaved edits."""
        now = self.target.read().sha
        if now != self.loaded.sha:
            if not self.unsaved():
                self.reload(ask=False)
            else:
                self.notice.configure(text="⚠ The file changed on disk since it was loaded. Your edits can't be "
                                           "saved over it: Reload from disk (your edits are lost) or redo them.")

    # -- actions --
    def check(self):
        result = self.target.check(self.overrides)
        errors = [f"{k}: {m}" for k, m in self.invalid.items()] + result.errors
        if errors:
            messagebox.showerror('Check', 'Not valid:\n\n' + '\n'.join(f"• {e}" for e in errors), parent=self)
        elif result.warnings:
            messagebox.showwarning('Check', 'Valid, with warnings:\n\n' +
                                   '\n'.join(f"• {w}" for w in result.warnings), parent=self)
        else:
            messagebox.showinfo('Check', 'The settings are valid.', parent=self)

    def discard(self):
        if self.unsaved() and not messagebox.askyesno('Discard edits', f"Discard {self.unsaved()} edit(s)?",
                                                       parent=self):
            return
        self.overrides = copy.deepcopy(self.loaded.overrides)
        self.invalid = {}
        self.show_group(self.group)
        self.refresh_all()

    def reload(self, ask=True):
        if ask and self.unsaved() and not messagebox.askyesno(
                'Reload', 'Reload the file from disk and lose your edits?', parent=self):
            return
        self.loaded = self.target.read()
        self.overrides = copy.deepcopy(self.loaded.overrides)
        self.invalid = {}
        self.show_group(self.group, keep_scroll=True)
        self.refresh_all()

    def save(self):
        if self.invalid:
            messagebox.showerror('Save', 'Fix the settings marked not valid first:\n\n' +
                                 '\n'.join(f"• {k}: {m}" for k, m in self.invalid.items()), parent=self)
            return
        result = self.target.check(self.overrides)
        changes = store.diff(self.saved_effective(), self.effective())
        set_changes = store.diff(self.loaded.overrides, self.overrides)
        if not changes and not set_changes and self.loaded.exists:
            messagebox.showinfo('Save', 'Nothing to save: no edits.', parent=self)
            return
        dialog = SaveDialog(self, self.target, changes, set_changes, result, self.impact_changes())
        if dialog.note is None:
            return
        try:
            rec = self.app.store.save(self.target, self.overrides, dialog.note, self.loaded.sha,
                                      comments=self.loaded.comments)
        except store.SaveError as error:
            messagebox.showerror('Not saved', str(error), parent=self)
            return
        self.loaded = self.target.read()
        self.overrides = copy.deepcopy(self.loaded.overrides)
        self.show_group(self.group, keep_scroll=True)
        self.refresh_all()
        self.app.history.refresh()
        self.after_save(rec)

    def after_save(self, rec):
        msg = f"Saved {self.target.path}\n\nBackup of the old file: {rec['backup'] or '(none: new file)'}\n" \
              f"Change recorded in {self.app.store.log}\n\n{self.target.apply_note()}"
        messagebox.showinfo('Saved', msg, parent=self)

    def impact_changes(self) -> list:
        return []


def summary(kind, v, full=False) -> str:
    if v is None:
        return '(none)'
    if kind == 'bool':
        return 'on' if v else 'off'
    if kind == 'weekdays':
        return ', '.join(WEEKDAYS[d] for d in v if isinstance(d, int) and 0 <= d < 7) or '(none)'
    if kind == 'symbols':
        return ', '.join(v) or '(none)'
    if kind == 'date' and not v:
        return '(not set)'
    if kind == 'dates':
        return (', '.join(v) if full else f"{len(v)} date(s)") if v else '(none)'
    if kind == 'windows':
        return '; '.join(f"{a}-{b} every {n}" for a, b, n in v) if full else f"{len(v)} window(s)"
    if kind == 'anchors':
        return '; '.join(f"{a['name']} {a['at']}" for a in v) if full else ', '.join(a['at'] for a in v)
    if kind in ('profiles', 'profile_minutes'):
        return json.dumps(v) if full else ', '.join(v)
    if kind in ('profile_order',):
        return ' > '.join(v)
    if kind == 'args':
        return ' '.join(v) or '(none)'
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def step_for(value) -> float:
    try:
        v = abs(float(value))
    except (TypeError, ValueError):
        return 1
    if v == 0 or v >= 100:
        return 10 if v >= 1000 else 1
    if v >= 10:
        return 1
    if v >= 1:
        return 0.5
    return 0.05


def _is_date(text) -> bool:
    try:
        datetime.date.fromisoformat(text)
        return True
    except ValueError:
        return False


class SaveDialog(tk.Toplevel):
    """Confirm a save: the edits, the checks, what changes, and the note (required). .note None = cancelled."""

    def __init__(self, parent, target, changes, set_changes, check, impact_changes):
        super().__init__(parent)
        self.title(f"Save {target.title} settings")
        self.transient(parent.winfo_toplevel())
        self.note = None
        body = ttk.Frame(self, padding=10)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text=f"Write {target.path}", font=('TkDefaultFont', 10, 'bold')).pack(anchor='w')
        f, t = text_widget(body, height=16)
        f.pack(fill='both', expand=True, pady=4)
        parts = []
        if check.errors:
            parts.append(('Not valid: this can\'t be saved\n', 'err'))
            parts += [(f"  • {e}\n", 'err') for e in check.errors]
            parts.append(('\n', None))
        parts.append(('Changes\n', 'h'))
        spec = target.catalog
        for c in changes:
            s = spec.get(c['key'])
            parts += [(f"  {s.label if s else c['key']} ({c['key']}): ", 'b'),
                      (f"{summary(s.kind if s else '', c['old'], True)} → ", None),
                      (f"{summary(s.kind if s else '', c['new'], True)}\n", 'new')]
        only_set = [c for c in set_changes if c['key'] not in {x['key'] for x in changes}]
        for c in only_set:
            parts.append((f"  {c['key']}: {'written to the file' if c['new'] is not None else 'removed from the file'}"
                          f" (same value as the default)\n", 'dim'))
        if impact_changes:
            parts.append(('\nWhat that changes\n', 'h'))
            for name, old, new in impact_changes:
                parts += [(f"  {name}: ", None), (f"{old} → ", 'dim'), (f"{new}\n", 'new')]
        if check.warnings:
            parts.append(('\nWarnings\n', 'h'))
            parts += [(f"  • {w}\n", 'warn') for w in check.warnings]
        parts.append(('\n' + target.apply_note() + '\n', 'dim'))
        parts.append(('The old file is backed up and the change is recorded in the change history.\n', 'dim'))
        fill(t, parts)
        ttk.Label(body, text='Why are you making this change? (required, kept in the change history)').pack(anchor='w')
        self.text = tk.Text(body, height=3, borderwidth=1, relief='solid')
        self.text.pack(fill='x')
        self.ack = tk.BooleanVar(value=not check.warnings)
        if check.warnings:
            ttk.Checkbutton(body, text='I read the warnings', variable=self.ack).pack(anchor='w', pady=2)
        self.error = ttk.Label(body, foreground='#b00020')
        self.error.pack(anchor='w')
        buttons = ttk.Frame(body)
        buttons.pack(anchor='e', pady=(6, 0))
        self.save_button = ttk.Button(buttons, text='Save', command=self.ok)
        self.save_button.pack(side='left', padx=2)
        if check.errors:
            self.save_button.state(['disabled'])
        ttk.Button(buttons, text='Cancel', command=self.destroy).pack(side='left', padx=2)
        self.geometry('720x620')
        self.text.focus_set()
        self.wait_visibility()
        self.grab_set()
        self.wait_window()

    def ok(self):
        note = self.text.get('1.0', 'end').strip()
        if not note:
            self.error.configure(text='Write a short note saying why.')
            return
        if not self.ack.get():
            self.error.configure(text='Read the warnings and tick the box.')
            return
        self.note = note
        self.destroy()


# ------------------------------------------------------------------------------------------------
# The trader tab
# ------------------------------------------------------------------------------------------------
class TraderTab(ConfigTab):
    def refresh_banner(self):
        super().refresh_banner()
        running = ', '.join(store.ACCOUNTS.get(m, m) for m in store.trader_cron_modes()) or 'no account'
        if self.target.shared:
            who = (f"Used by every account. Trading now from the crontab: {running}. "
                   "Live replaces the live_* limits and the goal with its own.")
        elif self.target.mode == 'live':
            who = f"Read ONLY by the live trader: real money. Trading now from the crontab: {running}."
        else:
            who = f"Read only by the paper (and dry run) trader. Trading now from the crontab: {running}."
        self.banner.configure(text=self.banner.cget('text') + '\n' + who,
                              foreground='#b00020' if self.target.mode == 'live' else '#2f6fb3')

    def build_impact(self, frame):
        bar = ttk.Frame(frame)
        bar.pack(fill='x', pady=2)
        ttk.Label(bar, text='Numbers for account').pack(side='left')
        self.cron_modes = store.trader_cron_modes()
        first = next((m for m in self.cron_modes if m in store.ACCOUNTS), 'paper')
        self.account = tk.StringVar(value=store.ACCOUNTS[first])
        box = ttk.Combobox(bar, textvariable=self.account, values=list(store.ACCOUNTS.values()), width=20,
                           state='readonly')
        box.pack(side='left', padx=2)
        box.bind('<<ComboboxSelected>>', lambda e: self.refresh_impact())
        if not self.target.shared:                     # an account's own file: that account only
            self.account.set(store.ACCOUNTS[self.target.mode])
            box.state(['disabled'])
        self.who = ttk.Label(frame, wraplength=520, justify='left', foreground='#2f6fb3')
        self.who.pack(fill='x', pady=(0, 2))
        frame.bind('<Configure>', lambda e: self.who.configure(wraplength=max(200, e.width - 20)), add='+')
        ttk.Label(bar, text='  Example price $').pack(side='left')
        self.ex_price = tk.StringVar(value='5.00')
        ttk.Entry(bar, textvariable=self.ex_price, width=7).pack(side='left')
        ttk.Label(bar, text=' stop $').pack(side='left')
        self.ex_stop = tk.StringVar(value='4.75')
        ttk.Entry(bar, textvariable=self.ex_stop, width=7).pack(side='left')
        ttk.Button(bar, text='Update', command=self.refresh_impact).pack(side='left', padx=4)
        self.timeline = tk.Canvas(frame, height=200, background='white', highlightthickness=0)
        self.timeline.pack(fill='x', pady=4)
        self._timeline_w = 0
        self.timeline.bind('<Configure>', self._timeline_resized)
        f, self.impact_text = text_widget(frame, height=20)
        f.pack(fill='both', expand=True)

    def _timeline_resized(self, event):
        if abs(event.width - self._timeline_w) > 2:            # width changes only: height is set by the drawing
            self._timeline_w = event.width
            self.draw_timeline()

    def _metrics(self, overrides):
        try:
            s = self.target.settings(overrides)
            price, stop = float(self.ex_price.get()), float(self.ex_stop.get())
        except (TypeError, ValueError):
            return None
        mode = self.mode()
        if mode == 'live' and self.target.shared:      # what live really runs with: its own limits and goal
            s = s.live_settings()
        mode_dir = self.app.data_dir / 'trading' / 'webull' / mode
        return impact.trader_metrics(s, mode_dir, example_price=price, example_stop=stop, shared=self.target.shared)

    def mode(self) -> str:
        if not self.target.shared:
            return self.target.mode
        label = self.account.get()
        return next((m for m, text in store.ACCOUNTS.items() if text == label), 'paper')

    def impact_changes(self):
        old, new = self._metrics(self.loaded.overrides), self._metrics(self.overrides)
        return impact.compare(old, new) if old and new else []

    def refresh_impact(self):
        self._impact_job = None
        if self.invalid:
            fill(self.impact_text, [('Fix the settings marked not valid to see their impact.\n', 'err')])
            return
        try:
            old, new = self._metrics(self.loaded.overrides), self._metrics(self.overrides)
        except Exception as error:                     # keep the GUI up whatever the settings
            fill(self.impact_text, [(f"Impact not available: {error}\n", 'err')])
            return
        if new is None:
            fill(self.impact_text, [('Impact not available for these values.\n', 'err')])
            return
        mode = self.mode()
        self.who.configure(text=store.who_reads_trader_settings(self.cron_modes) if self.target.shared else
                           self.target.apply_note())
        parts = [(f"What these settings do for the {store.ACCOUNTS[mode]} account", 'h'),
                 ('   (saved → edited where they differ)\n', 'dim'),
                 (f"Ledger read (read-only): {self.app.data_dir / 'trading' / 'webull' / mode}\n", 'dim')]
        if mode == 'live' and self.target.shared:
            parts.append(('Live numbers apply the live_* limits and the live goal over the shared settings.\n',
                          'warn'))
        elif mode == 'live':
            parts.append(('Live always trades full size in every session with positions by market conditions, '
                          'never more exposure than its positions at full size.\n', 'warn'))
        section = None
        for k, v in new.items():
            head = k.split(':')[0] if ':' in k else k.split(' ')[0]
            if head != section:
                section = head
                parts.append(('\n', None))
            o = old.get(k) if old else None
            if old is not None and o != v:
                parts += [(f"{k}: ", 'b'), (f"{fmt(o)} → ", 'dim'), (f"{fmt(v)}\n", 'new')]
            else:
                parts += [(f"{k}: ", None), (f"{fmt(v)}\n", 'warn' if v in ('NO', 'MISSED') else None)]
        parts.append(('\nAGBRF reads the past ledgers of the chosen mode (read-only). The example trade sizes one '
                      'full position the way the trader does: the smaller of risk / (price - stop) and position '
                      'cost / price, with AGBRF\'s risk for today.\n', 'dim'))
        fill(self.impact_text, parts)
        self.draw_timeline()

    def draw_timeline(self):
        """The trading day of the saved settings next to the edited one, one line per window. Sized from
        the canvas' real width and the font's real size, and redrawn when the panel is resized."""
        c = self.timeline
        c.delete('all')
        rows = []
        for label, overrides in (('saved', self.loaded.overrides), ('edited', self.overrides)):
            try:
                rows.append((label, impact.trader_timeline(self.target.settings(overrides))))
            except Exception:                                  # settings that don't parse: skip that row
                pass
        small, bold = tkfont.nametofont('TkDefaultFont').copy(), tkfont.nametofont('TkDefaultFont').copy()
        small.configure(size=max(8, small.cget('size') - 1))
        bold.configure(weight='bold')
        line = small.metrics('linespace')
        band, head = line + 4, bold.metrics('linespace') + 4
        names = [name for _label, segs in rows for name, *_rest in segs] or ['Flatten']
        x0 = max(small.measure(n) for n in names) + 12          # the window names fit left of the bars
        width = c.winfo_width()
        if width < 50:                                         # not laid out yet: drawn again on <Configure>
            width = 600
        x1, top = width - 12, line + 6
        lo, hi = 4 * 60, 20 * 60
        height = top + sum(head + band * len(segs) + 4 for _label, segs in rows) + 4
        if int(c.cget('height')) != height:
            c.configure(height=height)

        def x(minute):
            return x0 + (x1 - x0) * (minute - lo) / (hi - lo)
        label_w = small.measure('20:00') + 8                   # every 1, 2 or 4 hours: as many as fit
        step = next((h for h in (1, 2, 4, 8) if (x1 - x0) * h / 16 >= label_w), 8)
        for hour in range(4, 21, step):
            c.create_line(x(hour * 60), top, x(hour * 60), height, fill='#eeeeee')
            c.create_text(x(hour * 60), 3, text=f"{hour}:00", anchor='ne' if hour == 20 else 'n', font=small,
                          fill='#555')
        for edge in (9 * 60 + 30, 16 * 60):                    # the open and the close
            c.create_line(x(edge), top, x(edge), height, fill='#999999', dash=(3, 2))
        y = top
        for label, segs in rows:
            c.create_text(4, y + 2, text=label, anchor='nw', font=bold)
            y += head
            for name, a, b, kind in segs:
                c.create_rectangle(x(a), y + 2, max(x(b), x(a) + 4), y + band - 2, fill=TIMELINE_COLORS[kind],
                                   outline='')
                c.create_text(x0 - 6, y + band / 2, text=name, anchor='e', font=small, fill='#333')
                y += band
            y += 4
        self._fonts = (small, bold)                            # Tk drops a font object nobody holds


def fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:,.2f}"
    return str(v)


# ------------------------------------------------------------------------------------------------
# The SIP manager tab
# ------------------------------------------------------------------------------------------------
class ManagerTab(ConfigTab):
    def extra_buttons(self, frame):
        ttk.Button(frame, text='Reload the manager', command=self.reload_manager).pack(side='right', padx=8)

    def build_impact(self, frame):
        bar = ttk.Frame(frame)
        bar.pack(fill='x', pady=2)
        ttk.Label(bar, text='Plan for').pack(side='left')
        self.day = tk.StringVar(value='')
        ttk.Entry(bar, textvariable=self.day, width=11).pack(side='left', padx=2)
        ttk.Label(bar, text='(YYYY-MM-DD, empty = next run day)', foreground='#555').pack(side='left')
        ttk.Button(bar, text='Update', command=self.refresh_impact).pack(side='left', padx=4)
        self.plan_canvas = tk.Canvas(frame, height=170, background='white', highlightthickness=0)
        self.plan_canvas.pack(fill='x', pady=4)
        self._plan_w = 0
        self.plan_canvas.bind('<Configure>', self._plan_resized)
        f, self.impact_text = text_widget(frame, height=18)
        f.pack(fill='both', expand=True)

    def _plan_resized(self, event):
        if abs(event.width - self._plan_w) > 2:
            self._plan_w = event.width
            self.draw_plan()

    def _history(self):
        return mgr.read_history(str(self.app.manager_dir / 'history.jsonl'))

    def _day(self, config):
        text = self.day.get().strip()
        if text:
            return datetime.date.fromisoformat(text)
        return store.next_active_day(config, datetime.date.today())

    def _metrics(self, overrides):
        if self.target.check(overrides).errors:
            return None, None, None
        config = self.target.effective(overrides)
        day = self._day(config)
        hist = self._history()
        runs = impact.manager_plan(config, day, hist) if day else []
        return impact.manager_metrics(config, day, hist), runs, config

    def impact_changes(self):
        try:
            old, new = self._metrics(self.loaded.overrides)[0], self._metrics(self.overrides)[0]
        except Exception:
            return []
        return impact.compare(old, new) if old and new else []

    def refresh_impact(self):
        self._impact_job = None
        if self.invalid:
            fill(self.impact_text, [('Fix the settings marked not valid to see the day plan.\n', 'err')])
            return
        try:
            old, old_runs, config = self._metrics(self.loaded.overrides)
            if self.overrides == self.loaded.overrides:     # nothing edited (the window opening): one simulation
                new, new_runs = old, old_runs
            else:
                new, new_runs, config = self._metrics(self.overrides)
        except Exception as error:
            fill(self.impact_text, [(f"Day plan not available: {error}\n", 'err')])
            return
        if new is None:
            errors = self.target.check(self.overrides).errors
            fill(self.impact_text, [('Not valid, so there is no day plan:\n', 'err')] +
                 [(f"  • {e}\n", 'err') for e in errors])
            self.plan_canvas.delete('all')
            return
        parts = [('Simulated day of SIP runs', 'h'), ('   (saved → edited where they differ)\n\n', 'dim')]
        for k, v in new.items():
            o = old.get(k) if old else None
            if old is not None and o != v:
                parts += [(f"{k}: ", 'b'), (f"{o} → ", 'dim'), (f"{v}\n", 'new')]
            else:
                parts += [(f"{k}: ", None), (f"{v}\n", 'err' if v == 'MISSED' else None)]
        parts += [('\nRun times come from the manager\'s run history (', 'dim'),
                  (str(self.app.manager_dir / 'history.jsonl'), 'dim'),
                  ('), the same estimates the manager uses. Edited runs:\n\n', 'dim'),
                  (mgr.format_runs(new_runs) + '\n', 'mono')]
        fill(self.impact_text, parts)
        self.draw_plan([('saved', old_runs or []), ('edited', new_runs)], config)

    def draw_plan(self, rows=None, config=None):
        """The day of runs, saved above edited, at the canvas' real width (redrawn when it is resized)."""
        if rows is None:
            if not getattr(self, '_plan_args', None):
                return
            rows, config = self._plan_args
        self._plan_args = (rows, config)
        c = self.plan_canvas
        c.delete('all')
        small, bold = tkfont.nametofont('TkDefaultFont').copy(), tkfont.nametofont('TkDefaultFont').copy()
        small.configure(size=max(8, small.cget('size') - 1))
        bold.configure(weight='bold')
        line = small.metrics('linespace')
        width = c.winfo_width()
        if width < 50:                                         # not laid out yet: drawn again on <Configure>
            width = 600
        x0 = max(bold.measure(label) for label, _runs in rows) + 12 if rows else 60
        x1, top, bar = width - 12, line + 6, max(18, line + 6)
        legend_y = top + len(rows) * (bar + line) + 8
        height = legend_y + line + 6
        if int(c.cget('height')) != height:
            c.configure(height=height)
        lo, hi = 4 * 60, 20 * 60 + 45

        def xm(minute):
            return x0 + (x1 - x0) * (minute - lo) / (hi - lo)

        def x(ts):
            d = datetime.datetime.fromtimestamp(ts)
            return xm(d.hour * 60 + d.minute + d.second / 60)
        label_w = small.measure('20:00') + 8                   # every 1, 2 or 4 hours: as many as fit
        step = next((h for h in (1, 2, 4, 8) if (x1 - x0) * h / 16.75 >= label_w), 8)
        for hour in range(4, 21, step):
            c.create_line(xm(hour * 60), top, xm(hour * 60), legend_y - 4, fill='#eeeeee')
            c.create_text(xm(hour * 60), 3, text=f"{hour}:00", anchor='n', font=small, fill='#555')
        for a in config['anchors']:
            m = store.hhmm_minutes(a['at'])
            c.create_line(xm(m), top, xm(m), legend_y - 4, fill='#d62828', dash=(3, 2))
        colors = {p: PROFILE_COLORS[i % len(PROFILE_COLORS)] for i, p in enumerate(config['profile_order'])}
        y = top + 4
        for label, runs in rows:
            c.create_text(4, y + bar / 2, text=label, anchor='w', font=bold)
            for r in runs:
                end = r.get('end') or r['start'] + 60
                c.create_rectangle(x(r['start']), y, max(x(end), x(r['start']) + 1), y + bar,
                                   fill=colors.get(r['profile'], '#888'),
                                   outline='#d62828' if r.get('outcome') == 'stopped' else 'white')
            y += bar + line
        lx = x0
        for p, col in colors.items():
            c.create_rectangle(lx, legend_y, lx + line - 2, legend_y + line - 2, fill=col, outline='')
            c.create_text(lx + line + 2, legend_y + line / 2 - 1, text=p, anchor='w', font=small)
            lx += line + small.measure(p) + 18
        c.create_text(lx + 4, legend_y + line / 2 - 1, text='red dashes: anchors', anchor='w', font=small,
                      fill='#d62828')
        self._fonts = (small, bold)

    def after_save(self, rec):
        super().after_save(rec)
        if messagebox.askyesno('Reload the SIP manager',
                               'Tell the running SIP manager to reload its settings now?\n\n'
                               '(No: it keeps the old settings until the next reload or restart.)', parent=self):
            self.reload_manager()

    def reload_manager(self):
        script = self.app.repo / 'automate' / 'osa_sip_manager.sh'
        env = dict(os.environ, OSA_SIP_MANAGER_DIR=str(self.app.manager_dir))
        try:
            out = subprocess.run([str(script), 'reload'], env=env, capture_output=True, text=True, timeout=30)
            text = (out.stdout + out.stderr).strip() or f"exit {out.returncode}"
        except (OSError, subprocess.SubprocessError) as error:
            text = str(error)
        messagebox.showinfo('SIP manager', text, parent=self)


# ------------------------------------------------------------------------------------------------
# The news stack tabs: the closed-market queue (news manager) and the hot list
# ------------------------------------------------------------------------------------------------
class NewsTab(ConfigTab):
    def extra_buttons(self, frame):
        ttk.Button(frame, text='Reload the news manager', command=self.reload_news_manager).pack(side='right', padx=8)

    def after_save(self, rec):
        super().after_save(rec)
        if messagebox.askyesno('Reload the news manager',
                               'Tell the running news manager to reload its settings now?\n\n'
                               '(No: it keeps the old settings until the next reload or restart.)', parent=self):
            self.reload_news_manager()

    def reload_news_manager(self):
        script = self.app.repo / 'automate' / 'osa_news_manager.sh'
        try:
            out = subprocess.run([str(script), 'reload'], capture_output=True, text=True, timeout=30)
            text = (out.stdout + out.stderr).strip() or f"exit {out.returncode}"
        except (OSError, subprocess.SubprocessError) as error:
            text = str(error)
        messagebox.showinfo('News manager', text, parent=self)


# ------------------------------------------------------------------------------------------------
# The change history tab
# ------------------------------------------------------------------------------------------------
class ApiTab(ConfigTab):
    """One broker API's own settings (trading/<api>/api_settings.json), shared by paper and live."""

    def refresh_banner(self):
        super().refresh_banner()
        from .broker import apis
        note = ("Read by the paper AND the live trader each time a run connects to this API." if apis.implemented(self.target.api)
                else "A framework in the API stack, not built yet: no trading through it until its broker code is written.")
        self.banner.configure(text=self.banner.cget('text') + "\n" + note,
                              foreground='#b00020' if apis.implemented(self.target.api) else '#666666')


class HistoryTab(ttk.Frame):
    def __init__(self, parent, app, targets=None):
        super().__init__(parent)
        self.app = app
        self.targets = targets          # the settings files whose changes are listed (None: all)
        top = ttk.Frame(self, padding=(6, 4))
        top.pack(fill='x')
        ttk.Label(top, text=f"Every save is recorded in {app.store.log}; old files are kept in "
                            f"{app.store.root / 'backups'}").pack(side='left')
        ttk.Button(top, text='Refresh', command=self.refresh).pack(side='right')
        panes = ttk.PanedWindow(self, orient='vertical')
        panes.pack(fill='both', expand=True, padx=4, pady=4)
        self.tree = ttk.Treeview(panes, columns=('time', 'target', 'user', 'action', 'changes', 'note'),
                                 show='headings', selectmode='browse')
        for name, width in (('time', 150), ('target', 70), ('user', 80), ('action', 120), ('changes', 280),
                            ('note', 400)):
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, stretch=name == 'note')
        self.tree.bind('<<TreeviewSelect>>', self.show)
        panes.add(self.tree, weight=2)
        lower = ttk.Frame(panes)
        buttons = ttk.Frame(lower)
        buttons.pack(fill='x')
        self.b_before = ttk.Button(buttons, text='Restore the settings from before this change',
                                   command=lambda: self.restore('before'))
        self.b_before.pack(side='left', padx=2)
        self.b_after = ttk.Button(buttons, text='Restore the settings this change saved',
                                  command=lambda: self.restore('after'))
        self.b_after.pack(side='left', padx=2)
        f, self.detail = text_widget(lower, height=14)
        f.pack(fill='both', expand=True, pady=4)
        panes.add(lower, weight=3)
        self.records = {}
        self.refresh()

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self.records = {}
        for rec in self.app.store.history():
            if self.targets is not None and rec.get('target') not in self.targets:
                continue
            keys = ', '.join(c['key'] for c in rec.get('changes', [])) or '(no value change)'
            self.records[rec['id']] = rec
            self.tree.insert('', 'end', iid=rec['id'], values=(rec['time'].replace('T', ' '), rec['target'],
                                                               rec.get('user', ''), rec.get('action', ''), keys,
                                                               rec.get('note', '').replace('\n', ' ')))
        fill(self.detail, [('Pick a change to see it.\n', 'dim')])

    def _selected(self):
        s = self.tree.selection()
        return self.records.get(s[0]) if s else None

    def show(self, _e=None):
        rec = self._selected()
        if not rec:
            return
        if rec['target'].startswith('api-'):
            spec = catalog.all_settings(catalog.API_GROUPS.get(rec['target'][4:], ()))
        else:
            spec = store.target_class(rec['target'])(rec['file']).catalog
        parts = [(f"{rec['time'].replace('T', ' ')}  {rec['target']}  by {rec.get('user')}@{rec.get('host')}\n", 'h'),
                 (f"{rec['file']}\n", 'dim'), (f"{rec.get('action')}\n\n", 'dim'),
                 ('Note\n', 'b'), (rec.get('note', '') + '\n\n', None), ('Changes\n', 'b')]
        for c in rec.get('changes', []):
            s = spec.get(c['key'])
            parts += [(f"  {s.label if s else c['key']} ({c['key']}): ", None),
                      (f"{summary(s.kind if s else '', c['old'], True)} → ", 'dim'),
                      (f"{summary(s.kind if s else '', c['new'], True)}\n", 'new')]
        if rec.get('warnings'):
            parts.append(('\nWarnings at the time\n', 'b'))
            parts += [(f"  • {w}\n", 'warn') for w in rec['warnings']]
        parts += [('\nBackup of the file before: ', 'b'), (f"{rec.get('backup') or '(none: new file)'}\n", None),
                  ('\nSettings in the file after\n', 'b'), (json.dumps(rec.get('after'), indent=2) + '\n', 'mono')]
        fill(self.detail, parts)

    def restore(self, side):
        rec = self._selected()
        if not rec:
            return
        tab = self.app.tabs.get(rec['target'])
        if tab is None or str(tab.target.path) != rec['file']:
            window = 'api' if rec['target'].startswith('api-') else \
                ('trader' if rec['target'].startswith('trader') else {'manager': 'sip'}.get(rec['target'], rec['target']))
            where = WINDOWS.get(window, (None, ''))[1]
            messagebox.showerror('Restore', f"This change was to {rec['file']}, which is not the file open here."
                                 + (f"\n\nRestore it from the {where} window." if where else ''), parent=self)
            return
        if tab.unsaved():
            messagebox.showerror('Restore', f"The {tab.target.title} tab has unsaved edits: save or discard them "
                                            "first.", parent=self)
            return
        target = tab.target
        current = target.effective(target.read().overrides)
        changes = store.diff(current, target.effective(rec[side]))
        if not changes:
            messagebox.showinfo('Restore', 'The file already has those settings.', parent=self)
            return
        dialog = SaveDialog(self, target, changes, store.diff(target.read().overrides, rec[side]),
                            target.check(rec[side]), [])
        if dialog.note is None:
            return
        try:
            new = self.app.store.restore(target, rec['id'], side, dialog.note, tab.loaded.sha)
        except store.SaveError as error:
            messagebox.showerror('Not restored', str(error), parent=self)
            return
        tab.reload(ask=False)
        self.refresh()
        tab.after_save(new)


# ------------------------------------------------------------------------------------------------
# The window
# ------------------------------------------------------------------------------------------------
WM_CLASS = 'osa_settings'   # matches osa_settings.desktop, so GNOME shows the OSA icon

# The settings windows (personal, 2026-10-29: "split this into multiple GUIs", "SIP Settings and SIP Trader
# Settings"): each opens on its own with its own task bar entry (WM class = desktop file name) and lists the
# change history of its own files. window: (WM class, title); 'all' is the original window with every tab.
# 'sip' = the SIP process manager, 'trader' = the SIP trader (paper and live tabs once the files are split);
# 'api' = the SIP trader's API stack, one tab per broker API (Webull first); 'paper' / 'live' open one
# trader account alone.
WINDOWS = {
    'sip': ('osa_settings_sip', 'SIP Settings'),
    'trader': ('osa_settings_trader', 'SIP Trader Settings'),
    'api': ('osa_settings_api', 'SIP Trader API Settings'),
    'paper': ('osa_settings_paper', 'SIP Trader Settings: paper'),
    'live': ('osa_settings_live', 'SIP Trader Settings: live (REAL MONEY)'),
    'news': ('osa_settings_news', 'OSA news queue and hot list settings'),
    'history': ('osa_settings_history', 'OSA settings change history'),
    'all': (WM_CLASS, 'OSA settings: SIP manager and SIP trader'),
}


class App(tk.Tk):
    def __init__(self, data_dir: Path, manager_dir: Path, store_dir: Path, repo: Path, live_paths: bool,
                 window: str = 'all'):
        split = store.split_files_exist(data_dir)       # one trader file per account
        if window == 'manager':
            window = 'sip'
        if window in ('paper', 'live') and not split:
            window = 'trader'                           # one shared trader file: it is both
        if window not in WINDOWS:
            raise ValueError(f"unknown settings window {window!r}: one of {', '.join(WINDOWS)}")
        super().__init__(className=WINDOWS[window][0])
        self.window = window
        self.data_dir, self.manager_dir, self.repo, self.live_paths = data_dir, manager_dir, repo, live_paths
        self.store = store.ChangeStore(store_dir)
        self.title(WINDOWS[window][1])
        set_window_icon(self)
        from .legal_notices import add_legal_menu
        add_legal_menu(self)   # Help > About / Legal Notices
        self.geometry('1500x900' if window != 'history' else '1300x800')
        style = ttk.Style(self)
        if 'clam' in style.theme_names():
            style.theme_use('clam')
        style.configure('Focus.TFrame', background='#e3eefb')
        style.configure('TNotebook.Tab', padding=(12, 4))
        self.core_bar()
        nb = ttk.Notebook(self)
        nb.pack(fill='both', expand=True)
        self.tabs = {}
        every = window == 'all'
        # The trading profiles: WeBull's (as before), then one paper and one live profile for every other broker
        # in the API stack, each broker in its own tab of a broker notebook in the trader window
        brokers = every or window == 'trader'
        holder = nb
        if brokers:
            holder = ttk.Notebook(nb)
            nb.add(holder, text='Trading profiles by broker' if every else 'Brokers')
            webull_nb = ttk.Notebook(holder)
            holder.add(webull_nb, text=f"SIP trader {catalog.API_TITLES['webull']}")
        else:
            webull_nb = nb
        if split:
            for mode, text in (('paper', 'Paper trader'), ('live', 'Live trader (real money)')):
                if brokers or window == mode:
                    target = store.AccountTarget(store.AccountTarget.path_for(mode, data_dir), mode)
                    tab = TraderTab(webull_nb, self, target)
                    webull_nb.add(tab, text=text)
                    self.tabs[target.name] = tab
        elif brokers:
            trader = TraderTab(webull_nb, self, store.TraderTarget(store.TraderTarget.default_path(data_dir)))
            webull_nb.add(trader, text='SIP trader')
            self.tabs['trader'] = trader
        if brokers:
            for api in store.other_apis():
                sub = ttk.Notebook(holder)
                holder.add(sub, text=f"SIP trader {catalog.API_TITLES.get(api, api)}")
                for mode, text in (('paper', 'Paper trader'), ('live', 'Live trader (real money)')):
                    target = store.AccountTarget(store.AccountTarget.path_for(mode, data_dir, api), mode, api)
                    tab = TraderTab(sub, self, target)
                    sub.add(tab, text=text)
                    self.tabs[target.name] = tab
        if every or window == 'api':
            for target in store.api_targets(data_dir):
                tab = ApiTab(nb, self, target)
                nb.add(tab, text=f"SIP trader {target.title}")
                self.tabs[target.name] = tab
        if every or window == 'sip':
            manager = ManagerTab(nb, self, store.ManagerTarget(store.ManagerTarget.default_path(manager_dir)))
            nb.add(manager, text='SIP process manager')
            self.tabs['manager'] = manager
        if every or window == 'news':
            news = ttk.Notebook(nb)
            nb.add(news, text='News queue and hot list')
            for target, text in zip(store.news_targets(data_dir, Path(manager_dir).parent),   # $OSAvar: the SIP
                                    ('Closed-market queue', 'Hot list')):                      # manager's parent
                tab = NewsTab(news, self, target)
                news.add(tab, text=text)
                self.tabs[target.name] = tab
        own = None if window in ('all', 'history') else set(self.tabs)
        self.history = HistoryTab(nb, self, own)
        nb.add(self.history, text='Change history' if own is None else 'Change history of these settings')
        self.notebook = nb
        self.status = ttk.Label(self, relief='sunken', anchor='w', padding=(6, 2))
        self.status.pack(fill='x', side='bottom')
        self.refresh_status()
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.poll_job = self.after(5000, self.poll)

    # -- the SIP model core whose settings these are --
    def core_bar(self):
        """Core: [public (production, paper)]: picking another core opens its settings in this window
        (the program starts again with --core, so every path follows the core's data root)."""
        try:
            from .cores import registry
            core = registry.resolve()
            reg = registry.load_registry(core.main)
        except Exception as error:      # noqa: BLE001 - no usable registry: just the production paths
            self.core_name = ''
            ttk.Label(self, text=f"SIP model cores: {error}", foreground='#9a5b00').pack(fill='x', padx=8)
            return
        self.core_name = core.name
        names = [reg['production']] + sorted(n for n in reg['cores'] if n != reg['production'])
        labels = []
        for n in names:
            c = registry.resolve(n, {**os.environ, 'OSA_CORE': n})
            labels.append(f"{n} ({c.role}, {c.manifest.get('run_mode')})")
        bar = ttk.Frame(self, padding=(8, 4))
        bar.pack(fill='x')
        ttk.Label(bar, text='Core').pack(side='left')
        self.core_var = tk.StringVar(value=labels[names.index(core.name)])
        box = ttk.Combobox(bar, textvariable=self.core_var, values=labels, state='readonly', width=34)
        box.pack(side='left', padx=6)
        box.bind('<<ComboboxSelected>>', lambda _e: self.switch_core(names[labels.index(self.core_var.get())]))
        note = ("the production core: today's settings files" if core.production else
                f"a dev core: its own settings in {core.root}")
        ttk.Label(bar, text=note, foreground='#b00020' if core.production else '#2f6fb3').pack(side='left', padx=8)

    def switch_core(self, name):
        if name == self.core_name:
            return
        n = sum(t.unsaved() for t in self.tabs.values())
        if n and not messagebox.askyesno('Core', f"{n} unsaved edit(s) will be lost. Open the {name} core anyway?", parent=self):
            return
        import sys
        from .cores import registry
        env = dict(os.environ)
        main = registry.main_data_dir(env)
        for var in (*registry.ROOT_VARS, *registry.MANAGER_DIR_VARS, 'OSA_CORE', 'OSA_CORE_MAIN_DATA', 'OSA_UPLOAD',
                    'OSA_UPLOAD_PREFIX', 'OSA_CORE_NO_BROKER', 'OSA_SETTINGS_DIR'):
            env.pop(var, None)
        env['OSA_DATA'] = env['OSAdata'] = main
        argv = [a for i, a in enumerate(sys.argv) if a != '--core' and (i == 0 or sys.argv[i - 1] != '--core')
                and not a.startswith('--core=')]
        self.destroy()
        os.execvpe(sys.executable, [sys.executable, argv[0], '--core', name, *argv[1:]], env)

    def refresh_status(self):
        if not hasattr(self, 'status'):
            return
        parts = []
        for tab in self.tabs.values():
            n = tab.unsaved()
            bad = len(tab.invalid)
            parts.append(f"{tab.target.title}: " + (f"{n} unsaved edit(s)" if n else 'no edits') +
                         (f", {bad} not valid" if bad else ''))
        parts.append(f"change history: {self.store.log}")
        self.status.configure(text='     '.join(parts))

    def poll(self):
        for tab in self.tabs.values():
            tab.poll_disk()
        self.poll_job = self.after(5000, self.poll)

    def destroy(self):
        if self.poll_job:
            self.after_cancel(self.poll_job)
            self.poll_job = None
        super().destroy()

    def close(self):
        n = sum(t.unsaved() for t in self.tabs.values())
        if n and not messagebox.askyesno('Quit', f"{n} unsaved edit(s) will be lost. Quit anyway?", parent=self):
            return
        self.destroy()


def run(data_dir=None, manager_dir=None, store_dir=None, repo=None, window='all') -> int:
    defaults = (store.default_data_dir(), store.default_manager_dir())
    data_dir = Path(data_dir or defaults[0]).expanduser()
    manager_dir = Path(manager_dir or defaults[1]).expanduser()
    live = (data_dir, manager_dir) == defaults and not os.environ.get('OSA_SETTINGS_TEST')
    repo = Path(repo or os.environ.get('OSA_PUBLIC_REPO') or Path(__file__).resolve().parents[3])
    app = App(data_dir, manager_dir, Path(store_dir or store.default_store_dir()).expanduser(), repo, live, window)
    app.mainloop()
    return 0

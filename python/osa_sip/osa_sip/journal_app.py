# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA Journal (Tk): the trading journal of one model (core) - every fill by date and time with its round trip, plan,
entry type, technicals, patterns, toxicity and news, the day and to-date results by account and entry type, a loss
review per losing trade, notes, and the Word / Claude exports. Read only on trading data (journal_view.py). Notes,
Word exports and trade packets are written under DEV's $OSA_DEV_DATA/journal/{notes,exports,packets} (12/04/2026).

  automate/osa_journal_gui.sh [--core NAME] [--day YYYY-MM-DD] [--data-dir DIR]   (or python/osa_sip/osa_journal_app.py)

It opens by model like the cockpit: a picker of production ('public') and each dev core (a core turned off is
listed as off); --core skips it. Refreshes every 60 s while a session is open (04:00-20:00 ET, weekdays).
"""
from __future__ import annotations

import datetime
import os
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from . import journal_view as J
from .settings_gui import fill, text_widget
from .window_icon import set_window_icon

WM_CLASS = 'osa_journal_tk'      # matches osa_journal_tk.desktop, so GNOME shows the OSA icon
TITLE = 'OSA Journal'
VERSION = '1.0'
REPO = Path(__file__).resolve().parents[3]

# (id, heading, width, anchor, shown by default)
COLUMNS = [
    ('day', 'Date', 86, 'w', True), ('clock', 'Time ET', 68, 'w', True), ('account', 'Account / core', 130, 'w', True),
    ('ticker', 'Ticker', 62, 'w', True), ('side', 'Side', 60, 'w', True), ('qty', 'Shares', 74, 'e', True),
    ('price', 'Fill', 74, 'e', True), ('value', '$ value', 92, 'e', True), ('entry_type', 'Entry type', 120, 'w', True),
    ('leg', 'Order', 90, 'w', True), ('plan', 'Plan buy / stop / T1 / T2', 190, 'w', True),
    ('exit_reason', 'Exit reason', 150, 'w', True), ('net', 'Trip P&L', 92, 'e', True),
    ('net_pct', 'Trip %', 70, 'e', True), ('r_multiple', 'R', 50, 'e', True), ('hold_min', 'Held min', 66, 'e', True),
    ('vwap', 'VWAP', 66, 'e', False), ('ema9', 'EMA9', 66, 'e', False), ('ema20', 'EMA20', 66, 'e', False),
    ('sma50', 'SMA50', 66, 'e', False), ('macd_hist', 'MACD hist', 76, 'e', False),
    ('macd_slope', 'MACD slope', 76, 'e', False), ('rsi', 'RSI', 50, 'e', False),
    ('from_hod', '% from HOD', 80, 'e', False), ('rel_vol', 'Rel vol', 60, 'e', False),
    ('patterns', 'Patterns', 220, 'w', True), ('toxicity', 'Tox', 44, 'e', True), ('news', 'News', 120, 'w', True),
    ('drv_technical', 'Tech', 48, 'e', True), ('drv_fundamentals', 'Fund', 48, 'e', True), ('drv_news', 'NewsS', 52, 'e', True),
    ('drv_cone', 'Cone', 48, 'e', True), ('drv_learned', 'Learn', 50, 'e', True), ('drv_instinct', 'Instinct', 60, 'e', True),
    ('drv_intuition', 'Intuit', 52, 'e', True), ('drv_discipline', 'Discip', 54, 'e', True),
]
RESULTS = ('all', 'winners', 'losers', 'open')


def cell(r: dict, col: str) -> str:
    v = r.get(col)
    if col == 'side':
        return ('▲ BUY' if r['side'] == 'BUY' else f"▼ {r['kind']}")
    if col == 'qty':
        return J.num(v, 0)
    if col in ('price', 'vwap', 'ema9', 'ema20', 'sma50'):
        return J.num(v)
    if col == 'value':
        return J.money(v)
    if col == 'net':
        return J.signed_money(v) if r.get('result') != 'Open' else 'open'
    if col == 'net_pct':
        return J.pct(v) if r.get('result') != 'Open' else ''
    if col == 'plan':
        p = r.get('plan') or {}
        return ' / '.join(J.num(p.get(k)) or '-' for k in ('buy', 'stop', 't1', 't2')) if p else ''
    if col == 'leg':
        return f"{r.get('leg') or ''} {r.get('order_type') or ''}".strip()
    if col in ('macd_hist', 'macd_slope'):
        return '' if v is None else f"{v:+.4f}"
    if col in ('rsi', 'rel_vol'):
        return '' if v is None else f"{v:.1f}"
    if col == 'from_hod':
        return J.pct(v, frac=False)
    if col in ('r_multiple', 'hold_min', 'toxicity'):
        return '' if v is None else str(v)
    return '' if v is None else str(v)


def session_open(now: datetime.datetime | None = None) -> bool:
    now = now or datetime.datetime.now()
    return now.weekday() < 5 and datetime.time(4, 0) <= now.time() < datetime.time(20, 0)


def run_export(argv: list[str], timeout: float = 300) -> tuple[int, str, str]:
    """(exit code, the OUTPUT path from the last 'OUTPUT <path>' line, the message)."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, '', f"not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, '', 'timed out'
    out = [ln for ln in (p.stdout or '').splitlines() if ln.strip()]
    path = out[-1][7:].strip() if out and out[-1].startswith('OUTPUT ') else ''
    msg = (p.stderr or '').strip().splitlines()[-1] if p.returncode and (p.stderr or '').strip() else \
        ('no trades or data for that day / core' if p.returncode == 2 else '')
    return p.returncode, path, msg


def open_folder(path: str) -> None:
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    try:
        subprocess.Popen(['xdg-open', folder], start_new_session=True, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError:
        pass


def pick_core(data: Path, master=None) -> str | None:
    """The cockpit's model picker: production preselected, cores turned off shown as off."""
    choices = J.cores(data)
    root = master or tk.Tk(className=WM_CLASS)
    top = tk.Toplevel(root) if master else root
    top.title(f"{TITLE}: choose a model")
    if not master:
        set_window_icon(root)
    picked = {'core': None}
    ttk.Label(top, text='Model (core):', padding=(12, 10, 12, 4)).pack(anchor='w')
    var = tk.StringVar(value=choices[0][0])
    for name, on in choices:
        ttk.Radiobutton(top, text=J.core_label(name, on), value=name, variable=var).pack(anchor='w', padx=20)
    ttk.Radiobutton(top, text='all (every account and core)', value=J.ALL, variable=var).pack(anchor='w', padx=20)

    def ok(_e=None):
        picked['core'] = var.get()
        (top.destroy() if master else root.quit())

    bar = ttk.Frame(top, padding=10)
    bar.pack(fill='x')
    ttk.Button(bar, text='Open', command=ok).pack(side='right')
    ttk.Button(bar, text='Cancel', command=(top.destroy if master else root.quit)).pack(side='right', padx=6)
    top.bind('<Return>', ok)
    if master:
        top.transient(master)
        top.grab_set()
        master.wait_window(top)
    else:
        root.mainloop()
        root.destroy()
    return picked['core']


class App(tk.Tk):
    def __init__(self, data: Path, core: str, day: str | None = None):
        super().__init__(className=WM_CLASS)
        set_window_icon(self)
        from .legal_notices import add_legal_menu
        add_legal_menu(self)   # Help > About / Legal Notices
        self.data, self.core = Path(data), core
        self.geometry('1600x950')
        style = ttk.Style(self)
        if 'clam' in style.theme_names():
            style.theme_use('clam')
        style.configure('Treeview', rowheight=22)
        style.configure('Treeview.Heading', font=('TkDefaultFont', 9, 'bold'))
        self.days = J.ledger_days(self.data, core)
        self.day = tk.StringVar(value=day or (self.days[-1] if self.days else datetime.date.today().isoformat()))
        self.shown = [c[0] for c in COLUMNS if c[4]]
        self.result = tk.StringVar(value='all')
        self.losses_only = tk.BooleanVar(value=False)
        self.ticker = tk.StringVar(value='')
        self.etype = tk.StringVar(value='all')
        self.days_back = tk.IntVar(value=1)
        self.rows: list[dict] = []
        self._build()
        self.refresh()
        self.after(60_000, self._tick)

    # ---- layout ----
    def _build(self):
        top = ttk.Frame(self, padding=(6, 4))
        top.pack(fill='x')
        ttk.Button(top, text='◀', width=3, command=lambda: self.step(-1)).pack(side='left')
        ttk.Entry(top, textvariable=self.day, width=11).pack(side='left', padx=2)
        ttk.Button(top, text='▶', width=3, command=lambda: self.step(1)).pack(side='left')
        ttk.Label(top, text=' days shown').pack(side='left')
        ttk.Spinbox(top, from_=1, to=60, width=3, textvariable=self.days_back, command=self.refresh).pack(side='left')
        ttk.Button(top, text='Refresh', command=self.refresh).pack(side='left', padx=6)
        ttk.Label(top, text='ticker').pack(side='left')
        e = ttk.Entry(top, textvariable=self.ticker, width=7)
        e.pack(side='left')
        e.bind('<Return>', lambda _e: self.render())
        ttk.Label(top, text=' entry type').pack(side='left')
        self.etype_box = ttk.Combobox(top, textvariable=self.etype, width=15, state='readonly', values=['all'])
        self.etype_box.pack(side='left')
        self.etype_box.bind('<<ComboboxSelected>>', lambda _e: self.render())
        for v in RESULTS:
            ttk.Radiobutton(top, text=v, value=v, variable=self.result, command=self.render).pack(side='left')
        ttk.Checkbutton(top, text='Losses only', variable=self.losses_only, command=self.render).pack(side='left', padx=6)
        ttk.Button(top, text='Columns...', command=self.choose_columns).pack(side='left', padx=4)
        ttk.Button(top, text='Switch model', command=self.switch).pack(side='right')
        ttk.Button(top, text='Export for Claude', command=self.export_claude).pack(side='right', padx=4)
        ttk.Button(top, text='Export to Word', command=self.export_word).pack(side='right')
        self.summary = tk.Text(self, height=7, wrap='none', borderwidth=1, relief='solid', padx=6, pady=3,
                               font=('TkFixedFont', 9))
        self.summary.pack(fill='x', padx=6)
        self.summary.tag_configure('h', font=('TkFixedFont', 9, 'bold'))
        self.summary.tag_configure('up', foreground='#0b6e4f')
        self.summary.tag_configure('down', foreground='#b00020')
        panes = ttk.PanedWindow(self, orient='vertical')
        panes.pack(fill='both', expand=True, padx=6, pady=4)
        holder = ttk.Frame(panes)
        self.tree = ttk.Treeview(holder, columns=[c[0] for c in COLUMNS], show='headings', selectmode='browse')
        ys = ttk.Scrollbar(holder, orient='vertical', command=self.tree.yview)
        xs = ttk.Scrollbar(holder, orient='horizontal', command=self.tree.xview)
        self.tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        ys.grid(row=0, column=1, sticky='ns')
        xs.grid(row=1, column=0, sticky='ew')
        holder.rowconfigure(0, weight=1)
        holder.columnconfigure(0, weight=1)
        for cid, head, width, anchor, _ in COLUMNS:
            self.tree.heading(cid, text=head, command=lambda c=cid: self.sort_by(c))
            self.tree.column(cid, width=width, anchor=anchor, stretch=False)
        self.tree.configure(displaycolumns=self.shown)
        for tag, kw in (('win', {'foreground': '#0b6e4f'}), ('loss', {'foreground': '#b00020'}),
                        ('open', {'foreground': '#777777'}), ('odd', {'background': '#f4f6f9'}),
                        ('buy', {'font': ('TkDefaultFont', 9, 'bold')}),
                        ('dayhead', {'background': '#d9e2f3', 'font': ('TkDefaultFont', 9, 'bold')}),
                        ('subtotal', {'background': '#eef1f5', 'font': ('TkDefaultFont', 9, 'italic')})):
            self.tree.tag_configure(tag, **kw)
        self.tree.bind('<Double-Button-1>', self.open_detail)
        self.tree.bind('<<TreeviewSelect>>', self.show_detail)
        panes.add(holder, weight=3)
        bottom = ttk.Frame(panes)
        frame, self.detail = text_widget(bottom, height=12)
        frame.pack(side='left', fill='both', expand=True)
        notes = ttk.Frame(bottom, padding=(6, 0))
        notes.pack(side='right', fill='y')
        ttk.Label(notes, text='Notes for this trade').pack(anchor='w')
        self.note = tk.Text(notes, width=40, height=9, wrap='word', borderwidth=1, relief='solid')
        self.note.pack(fill='y', expand=True)
        ttk.Button(notes, text='Save note', command=self.save_note).pack(anchor='e', pady=2)
        panes.add(bottom, weight=2)
        self.status = ttk.Label(self, relief='sunken', anchor='w', padding=(6, 2))
        self.status.pack(fill='x', side='bottom')
        self.title(f"{TITLE}: {self.core}")

    # ---- data ----
    def day_list(self) -> list[str]:
        try:
            end = datetime.date.fromisoformat(self.day.get())
        except ValueError:
            end = datetime.date.today()
        n = max(1, int(self.days_back.get() or 1))
        return [d for d in self.days if end - datetime.timedelta(days=n * 3) < datetime.date.fromisoformat(d) <= end][-n:] \
            or [end.isoformat()]

    def refresh(self):
        self.days = J.ledger_days(self.data, self.core)
        self.all_rows, self.trips = [], []
        for d in self.day_list():
            fills, trips = J.day_trades(self.data, self.core, d)
            self.all_rows += J.rows(fills, trips)
            self.trips += trips
        self.etype_box.configure(values=['all'] + sorted({t['entry_type'] for t in self.trips}))
        self.render_summary()
        self.render()

    def render_summary(self):
        day = self.day.get()
        today = [t for t in self.trips if t['day'] == day]
        to_date = []
        for d in self.days:
            if d <= day:
                to_date += J.day_trades(self.data, self.core, d)[1] if d != day else today
        parts = [(f"{self.core}  {day}\n", 'h')]

        def line(label, s):
            tag = 'up' if s['net'] > 0 else 'down' if s['net'] < 0 else ''
            wr = J.pct(s['win_rate']) if s['win_rate'] is not None else '-'
            po = f"{s['payoff']:.2f}" if s['payoff'] else '-'
            return (f"{label:30} {s['trades']:4} trades  {J.signed_money(s['net']):>13}  win {wr:>8}  payoff {po:>6}\n",
                    tag)
        parts.append(line('day, all', J.stats(today)))
        parts.append(line('to date, all', J.stats(to_date)))
        s = J.summary(today)
        for k, v in s['by_account'].items():
            parts.append(line(f"day  {k}", v))
        for k, v in s['by_type'].items():
            parts.append(line(f"day  type {k}", v))
        self.summary.configure(state='normal', height=min(14, len(parts) + 1))
        fill(self.summary, parts)

    def filtered(self) -> list[dict]:
        out = []
        tk_ = self.ticker.get().strip().upper()
        for r in self.all_rows:
            res = r.get('result')
            if self.losses_only.get() and res != 'Loss':
                continue
            want = self.result.get()
            if want == 'winners' and res != 'Win' or want == 'losers' and res != 'Loss' or want == 'open' and res != 'Open':
                continue
            if tk_ and (r.get('ticker') or '') != tk_:
                continue
            if self.etype.get() not in ('all', '') and r.get('entry_type') != self.etype.get():
                continue
            out.append(r)
        return out

    def render(self, rows: list[dict] | None = None):
        self.tree.delete(*self.tree.get_children())
        rows = self.filtered() if rows is None else rows
        self.rows = rows
        running, day, sub, i = 0.0, None, 0.0, 0
        counted = set()

        def subtotal(d, v):
            self.tree.insert('', 'end', iid=f"sub-{d}", tags=('subtotal',),
                             values=[d, '', 'day subtotal', '', '', '', '', '', '', '', '', '',
                                     J.signed_money(v), '', '', ''] + [''] * (len(COLUMNS) - 16))
        for n, r in enumerate(rows):
            if r['day'] != day:
                if day is not None:
                    subtotal(day, sub)
                day, sub = r['day'], 0.0
                self.tree.insert('', 'end', iid=f"day-{day}", tags=('dayhead',),
                                 values=[day] + [''] * (len(COLUMNS) - 1))
            if r.get('key') and r['key'] not in counted and r.get('result') != 'Open' and r.get('net') is not None:
                counted.add(r['key'])
                sub += r['net']
                running += r['net']
            tags = [{'Win': 'win', 'Loss': 'loss', 'Open': 'open'}.get(r.get('result'), '')]
            if r['side'] == 'BUY':
                tags.append('buy')
            if i % 2:
                tags.append('odd')
            i += 1
            self.tree.insert('', 'end', iid=str(n), tags=tuple(t for t in tags if t),
                             values=[cell(r, c[0]) for c in COLUMNS])
        if day is not None:
            subtotal(day, sub)
        self.status.configure(text=f"{len(rows)} fills   running total {J.signed_money(running)}   data {self.data}"
                                   f"   {'auto refresh on' if session_open() else 'session closed'}")

    def sort_by(self, col: str):
        rev = getattr(self, '_sort', (None, False))
        desc = not rev[1] if rev[0] == col else False
        self._sort = (col, desc)
        key = (lambda r: (r.get(col) is None, r.get(col) if not isinstance(r.get(col), dict) else ''))
        try:
            self.render(sorted(self.filtered(), key=key, reverse=desc))
        except TypeError:
            self.render(sorted(self.filtered(), key=lambda r: str(r.get(col)), reverse=desc))

    # ---- selection, detail, notes ----
    def selected(self) -> dict | None:
        s = self.tree.selection()
        return self.rows[int(s[0])] if s and s[0].isdigit() else None

    def show_detail(self, _e=None):
        r = self.selected()
        fill(self.detail, J.detail_lines(r['trip']) if r else [('', '')])
        self.note.delete('1.0', 'end')
        if r and r.get('key'):
            n = J.load_notes(self.data, r['day']).get(r['key'], {})
            self.note.insert('1.0', n.get('text', ''))

    def open_detail(self, _e=None):
        r = self.selected()
        if not r:
            return
        win = tk.Toplevel(self)
        win.title(f"{r['ticker']} {r['account']} {r['day']}")
        win.geometry('900x700')
        frame, t = text_widget(win, height=30)
        frame.pack(fill='both', expand=True)
        fill(t, J.detail_lines(r['trip']))

    def save_note(self):
        r = self.selected()
        if not r or not r.get('key'):
            self.status.configure(text='select a fill of a round trip first')
            return
        try:
            p = J.save_note(self.data, r['day'], r['key'], self.note.get('1.0', 'end'))
        except PermissionError as error:        # DevWriteRefused: DEV's notes folder outside $OSA_DEV_DATA
            self.status.configure(text=f"note not saved: {error}")
            return
        self.status.configure(text=f"note saved: {p}")

    # ---- actions ----
    def step(self, n: int):
        d = self.day.get()
        if self.days:
            if d not in self.days:
                d = max([x for x in self.days if x <= d] or self.days[:1])
            i = max(0, min(len(self.days) - 1, self.days.index(d) + n))
            self.day.set(self.days[i])
        self.refresh()

    def choose_columns(self):
        win = tk.Toplevel(self)
        win.title('Columns')
        vars_ = {}
        for i, (cid, head, *_r) in enumerate(COLUMNS):
            v = tk.BooleanVar(value=cid in self.shown)
            vars_[cid] = v
            ttk.Checkbutton(win, text=head, variable=v).grid(row=i % 14, column=i // 14, sticky='w', padx=8)

        def apply():
            self.shown = [c[0] for c in COLUMNS if vars_[c[0]].get()] or ['day', 'clock', 'ticker']
            self.tree.configure(displaycolumns=self.shown)
            win.destroy()
        ttk.Button(win, text='Apply', command=apply).grid(row=15, column=0, pady=6)

    def export_word(self):
        script = REPO / 'automate' / 'osa_journal_export.sh'
        if not script.exists():
            self.status.configure(text=f"no exporter yet: {script}")
            return
        core = 'all' if self.core == J.ALL else self.core
        rc, path, msg = run_export([str(script), '--day', self.day.get(), '--core', core])
        self._exported(rc, path, msg)

    def export_claude(self):
        r = self.selected()
        argv = [sys.executable, '-m', 'osa_sip.journal', 'packet']
        if r and r.get('key'):              # the selected round trip, on its own day
            argv += ['--trade', r['key'], '--day', (r['trip'].get('entry_time') or r.get('day') or self.day.get())[:10]]
        else:
            argv += ['--day', self.day.get(), '--losses']
        argv += ['--core', 'all' if self.core == J.ALL else self.core]
        env_cwd = str(REPO / 'python' / 'osa_sip')
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=300, cwd=env_cwd)
            out = [ln for ln in (p.stdout or '').splitlines() if ln.strip()]
            path = out[-1][7:].strip() if out and out[-1].startswith('OUTPUT ') else ''
            msg = (p.stderr or '').strip().splitlines()[-1] if p.returncode and (p.stderr or '').strip() else ''
            if p.returncode and not msg and out:
                msg = out[-1]                   # e.g. 'no trades for <day> (<core>)' on stdout
            if p.returncode and 'invalid choice' in (p.stderr or ''):
                msg = 'trade packets are not installed yet (journal.py packet)'
            self._exported(p.returncode, path, msg)
        except (OSError, subprocess.TimeoutExpired) as error:
            self.status.configure(text=f"Export for Claude failed: {error}")

    def _exported(self, rc: int, path: str, msg: str):
        if rc == 0 and path:
            self.status.configure(text=f"written: {path}")
            win = tk.Toplevel(self)
            win.title('Exported')
            ttk.Label(win, text=path, padding=12).pack()
            ttk.Button(win, text='Open folder', command=lambda: open_folder(path)).pack(side='left', padx=12, pady=8)
            ttk.Button(win, text='Close', command=win.destroy).pack(side='right', padx=12, pady=8)
        else:
            self.status.configure(text=f"export: {msg or 'failed'} (exit {rc})")

    def switch(self):
        core = pick_core(self.data, master=self)
        if core and core != self.core:
            self.core = core
            self.title(f"{TITLE}: {self.core}")
            self.refresh()

    def _tick(self):
        if session_open():
            self.refresh()
        self.after(60_000, self._tick)


def run(data_dir=None, core: str | None = None, day: str | None = None) -> int:
    from .config import default_data_dir
    data = Path(data_dir or default_data_dir()).expanduser()
    core = core or pick_core(data)
    if not core:
        return 0
    App(data, core, day).mainloop()
    return 0


def smoke(data_dir, core: str, day: str | None = None) -> int:
    """Opens the window, draws it once and closes (the headless start test)."""
    app = App(Path(data_dir).expanduser(), core, day)
    app.update()
    app.destroy()
    return 0

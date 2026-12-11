# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP picks with their technical ratings and their news, side by side (Tk). A tab of the manual trade window
(manual_gui.py) and a window of its own:

  automate/osa_picks_gui.sh               (or python/osa_sip/osa_sip_picks.py)

The table lists every pick of the SIP lists (pre-market, day, after hours, overnight, day trade top 10) with its gate
verdict, checks passed, technical points and news points; the panel shows the selected pick's checks one by one,
the verdict (listed / traded, or refused and why), the SIP trader's latest technical refusal of the ticker, and its
headlines and links (pick_tech.py). Without news keys or a news database the window still opens and shows the
technical side with the "news not configured" note. Read only: nothing here trades.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import ttk

from . import pick_tech
from .settings_gui import fill, text_widget
from .window_icon import set_window_icon

WM_CLASS = 'osa_picks_tk'   # matches osa_picks_tk.desktop, so GNOME shows the OSA icon
TITLE = 'OSA picks: technical ratings and news'


def link_text(t: tk.Text) -> None:
    """Makes the 'link' tagged text of a Text open in the browser on a click."""
    t.tag_configure('link', foreground='#1a5fb4', underline=True)

    def click(event):
        index = t.index(f"@{event.x},{event.y}")
        span = t.tag_prevrange('link', index + '+1c')
        if span:
            url = t.get(*span).strip()
            if url.startswith(('http://', 'https://')):
                webbrowser.open(url)
    t.tag_bind('link', '<Button-1>', click)
    t.tag_bind('link', '<Enter>', lambda _e: t.configure(cursor='hand2'))
    t.tag_bind('link', '<Leave>', lambda _e: t.configure(cursor=''))


class TechPanel(ttk.Frame):
    """One ticker's technical check, points, verdict, latest refusal and headlines (a Text)."""

    def __init__(self, parent, data_dir: Path, height: int = 14):
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        frame, self.text = text_widget(self, height=height)
        frame.pack(fill='both', expand=True)
        link_text(self.text)
        self.text.tag_configure('ok', foreground='#0b6e4f')
        self.parts: list = []

    def show(self, row: dict | None, ticker: str = '', news_ok: bool | None = None) -> list:
        ticker = (row or {}).get('Ticker') or ticker
        news_ok = pick_tech.news_configured(self.data_dir) if news_ok is None else news_ok
        refusal = pick_tech.latest_refusal(self.data_dir, ticker) if ticker else None
        items = pick_tech.store_headlines(self.data_dir, ticker) if ticker and news_ok else []
        self.parts = pick_tech.describe(row, refusal, news_ok, items, ticker)
        fill(self.text, self.parts)
        return self.parts


class PicksPanel(ttk.Frame):
    COLUMNS = (('list', 110), ('rank', 45), ('ticker', 70), ('verdict', 90), ('checks', 60), ('tech pts', 65),
               ('news pts', 65), ('reasons / refusal', 330), ('headline', 420))

    def __init__(self, parent, data_dir: Path, on_open=None):
        """on_open(ticker): a double-click on a pick (the manual trade window fills its ticket)."""
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.on_open = on_open
        self.rows: list[dict] = []
        top = ttk.Frame(self, padding=(6, 4))
        top.pack(fill='x')
        ttk.Button(top, text='Refresh', command=self.refresh).pack(side='left')
        self.only_refused = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text='Refused only', variable=self.only_refused, command=self.refresh).pack(side='left', padx=10)
        self.summary = ttk.Label(top, text='')
        self.summary.pack(side='left', padx=10)
        self.note = ttk.Label(self, text='', foreground='#9a5b00', padding=(8, 0))
        self.note.pack(fill='x')
        panes = ttk.PanedWindow(self, orient='vertical')
        panes.pack(fill='both', expand=True, padx=4, pady=4)
        holder = ttk.Frame(panes)
        self.tree = ttk.Treeview(holder, columns=[c for c, _ in self.COLUMNS], show='headings', selectmode='browse')
        bar = ttk.Scrollbar(holder, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.pack(side='left', fill='both', expand=True)
        bar.pack(side='right', fill='y')
        for name, width in self.COLUMNS:
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, stretch=name == 'headline')
        self.tree.tag_configure('refused', foreground='#b00020')
        self.tree.tag_configure('none', foreground='#777777')
        self.tree.bind('<<TreeviewSelect>>', self.show)
        self.tree.bind('<Double-Button-1>', self.opened)
        panes.add(holder, weight=2)
        self.panel = TechPanel(panes, self.data_dir)
        panes.add(self.panel, weight=3)
        self.refresh()

    def news_ok(self) -> bool:
        return pick_tech.news_configured(self.data_dir)

    def refresh(self):
        keep = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        self.rows = pick_tech.picks(self.data_dir)
        news_ok = self.news_ok()
        self.note.configure(text='' if news_ok else pick_tech.NEWS_NOT_CONFIGURED)
        shown = refused = 0
        for i, r in enumerate(self.rows):
            t = pick_tech.tech(r)
            if self.only_refused.get() and (t['passed'] or not t['recorded']):
                continue
            refused += t['recorded'] and not t['passed']
            verdict = 'passed' if t['passed'] else ('refused' if t['recorded'] else 'not checked')
            heads = pick_tech.row_headlines(r)

            def p(v):
                return '' if v is None else f"{v:g}"
            self.tree.insert('', 'end', iid=str(i), tags=('refused' if verdict == 'refused' else
                                                         ('none' if verdict == 'not checked' else ''),),
                             values=(r['_List'], r.get('DT_Rank', ''), r['Ticker'], verdict, t['passed_text'],
                                     p(t['tech_points']), p(t['news_points']),
                                     (t['refusal'] if verdict == 'refused' else t['reasons']) or
                                     ('' if t['recorded'] else pick_tech.NO_TECH),
                                     heads[0][0] if heads else ''))
            shown += 1
        self.summary.configure(text=f"{shown} picks, {refused} refused by the technical gate"
                                    if self.rows else 'no SIP lists in ' + str(self.data_dir / pick_tech.REPORTS))
        if keep and self.tree.exists(keep[0]):
            self.tree.selection_set(keep[0])
        elif self.tree.get_children():
            self.tree.selection_set(self.tree.get_children()[0])
        self.show()

    def selected_row(self) -> dict | None:
        s = self.tree.selection()
        return self.rows[int(s[0])] if s else None

    def show(self, _e=None):
        self.panel.show(self.selected_row(), news_ok=self.news_ok())

    def opened(self, _e=None):
        row = self.selected_row()
        if row and self.on_open:
            self.on_open(row['Ticker'])


def open_manual_ticket(ticker: str) -> None:
    """Starts the manual trade window with the ticker in its ticket (nothing is sent)."""
    script = Path(__file__).resolve().parents[1] / 'osa_sip_manual_trade.py'
    subprocess.Popen([os.environ.get('OSA_TRADER_PYTHON') or sys.executable, str(script), 'gui', '--ticker', ticker],
                     start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)


class App(tk.Tk):
    def __init__(self, data_dir: Path, on_open=open_manual_ticket):
        super().__init__(className=WM_CLASS)
        self.title(TITLE)
        set_window_icon(self)
        from .legal_notices import add_legal_menu
        add_legal_menu(self)   # Help > About / Legal Notices
        self.geometry('1400x850')
        style = ttk.Style(self)
        if 'clam' in style.theme_names():
            style.theme_use('clam')
        self.picks = PicksPanel(self, data_dir, on_open)
        self.picks.pack(fill='both', expand=True)
        status = ttk.Label(self, relief='sunken', anchor='w', padding=(6, 2),
                           text=f"{data_dir}   double-click a pick: a manual trade ticket for it (nothing is sent)")
        status.pack(fill='x', side='bottom')


def run(data_dir=None) -> int:
    from .config import default_data_dir
    App(Path(data_dir or default_data_dir()).expanduser()).mainloop()
    return 0

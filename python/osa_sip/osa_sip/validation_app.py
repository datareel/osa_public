# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP Day Trade Validation (Tk): today's picks scored live and every validated day, the model against the SIP
trader. The DEV (osa_public) port of production's C++ window cpp/osa_validation (osa_prod): the same files, numbers
and layout, read only. Every 5 seconds it re-reads (only the files that changed):

  screeners/sip/validation/sip_validation_<day>.csv          each day's picks replayed on their bars, with the
                                                            trader's result (_short.csv: the short side)
  screeners/sip/validation/sip_validation_<day>_trader.csv   the SIP trader's round trips
  screeners/sip/validation/sip_session_scores.json           today, scored live by session

Today is scored live by session (osa_sip_session_scores.sh, hourly at :12, or "Score today now"); a day is validated
in full at 16:35 and again at 05:32 the next morning (osa_sip_validate.sh). The picks are the SIP model's, so the
validation is the same for every broker; the trader columns are the SIP trader's own results.

  automate/osa_validation_gui.sh [--data DIR] [--core NAME] [--side long|short] [--osa-home DIR] [--day YYYY-MM-DD]
                                 [--dump] [--smoke]
"""
from __future__ import annotations

import math
import os
import time
import tkinter as tk
from tkinter import messagebox, ttk

from .confidence_app import (HEADER_HEIGHT, PHASE_NAMES, PHASES, CommandRunner, ScoreTable, card_fonts,
                             checked_text, core_label, csv_num, csv_str, default_osa_home, draw_bars, draw_cards,
                             dump_cards, dump_table, file_mtime, find_core, is_num, jget, jnum, jstr, load_cores,
                             money, outcome_colour, pal, read_csv_file, read_json_file, score_argv, scorer_path,
                             setup_style, today)

WM_CLASS = 'osa_validation_tk'
TITLE = 'OSA SIP Day Trade Validation'
VERSION = '1.0'
DESCRIPTION = 'OSA monitor: SIP day trade validation'
MODEL_C, TRADER_C = '#2a78d6', '#e08a1e'


class DayFiles:
    """One validated day: the picks and the trader's round trips."""

    def __init__(self):
        self.picks: list[dict] = []
        self.trader: list[dict] = []
        self.picks_mtime = self.trader_mtime = 0
        self.model_net = self.trader_net = 0.0
        self.taken = self.wins = self.trader_trades = self.trader_wins = 0

    def sum(self):
        self.model_net = self.trader_net = 0.0
        self.taken = self.wins = self.trader_trades = self.trader_wins = 0
        for r in self.picks:
            self.model_net += csv_num(r, 'Net_Dollars')
            if csv_str(r, 'Entered') == 'True':
                self.taken += 1
                if csv_str(r, 'Outcome').startswith('Win'):
                    self.wins += 1
        for r in self.trader:
            self.trader_net += csv_num(r, 'Net')
            self.trader_trades += 1
            if csv_str(r, 'Result') == 'Win':
                self.trader_wins += 1


class ValState:
    def __init__(self, root, side: str = 'long'):
        self.root, self.side = str(root), side
        self.days: dict[str, DayFiles] = {}       # every validated day
        self.scores = None                       # the session scores (today, live)
        self.scores_mtime = 0
        self.loaded = 0.0

    def dir(self) -> str:
        return os.path.join(self.root, 'screeners', 'sip', 'validation')

    def sorted_days(self) -> list[str]:
        return sorted(self.days)

    def load(self) -> bool:
        """Re-reads the files that changed; True when anything did."""
        changed, seen = False, set()
        try:
            names = os.listdir(self.dir())
        except OSError:
            names = []
        for n in names:
            if not n.startswith('sip_validation_') or len(n) < 29 or not n.endswith('.csv'):
                continue
            day, kind = n[15:25], n[25:-4]             # kind: '', '_trader' or '_short'
            if len(day) != 10 or day[4] != '-' or day[7] != '-':
                continue
            trader = kind == '_trader'
            if (kind != '_short') if self.side == 'short' else (kind != '' and not trader):
                continue                               # the side's own files
            seen.add(day)
            d = self.days.setdefault(day, DayFiles())
            path = os.path.join(self.dir(), n)
            m = file_mtime(path)
            if m == (d.trader_mtime if trader else d.picks_mtime):
                continue
            if trader:
                d.trader, d.trader_mtime = read_csv_file(path), m
            else:
                d.picks, d.picks_mtime = read_csv_file(path), m
            d.sum()
            changed = True
        for day in [k for k in self.days if k not in seen]:
            del self.days[day]
            changed = True
        f = os.path.join(self.dir(), 'sip_session_scores.json')
        m = file_mtime(f)
        if m != self.scores_mtime:
            self.scores, self.scores_mtime, changed = read_json_file(f), m, True
        self.loaded = time.time()
        return changed

    def today(self):
        if self.side == 'short':                       # the session scores are the long side's
            return None
        return jget(jget(self.scores, 'days'), today())


def pct_text(v: float) -> str:
    return '-' if math.isnan(v) else '%+.1f%%' % (v * 100)


def csv_pct(r: dict, k: str) -> str:
    return '-' if not csv_str(r, k) else pct_text(csv_num(r, k))


def shown_day(st: ValState, shown: str) -> str | None:
    """The day the cards show: the shown day, else the newest validated day."""
    if shown in st.days:
        return shown
    return st.sorted_days()[-1] if st.days else None


def header_cards(st: ValState, shown: str) -> list:
    cards = []
    t = st.today()
    comb = jget(t, 'combined')
    if isinstance(comb, dict):
        net = jnum(comb, 'net_dollars')
        lines = ['%.0f' % jnum(comb, 'taken') + ' taken of ' + '%.0f' % jnum(comb, 'picks') + ', '
                 + '%.0f' % jnum(comb, 'wins') + ' won']
        sess = ''
        for i in range(3):
            s = jget(jget(t, 'sessions'), PHASES[i])
            if isinstance(s, dict) and jstr(s, 'status') != 'waiting':
                sess += ('' if not sess else ', ') + PHASE_NAMES[i] + ' ' + jstr(s, 'status')
        lines.append(sess or 'no session scored yet')
        lines.append('scored ' + jstr(t, 'updated')[11:])
        cards.append((f"Today, live ({today()})", money(net, True), pal.up if net >= 0 else pal.down, lines))
    else:
        cards.append(('Today, live', 'not scored yet', pal.muted, ['the first session scores at :12 of the hour']))
    day = shown_day(st, shown)
    if day is not None:
        d = st.days[day]
        cards.append((f"Validated {day}", money(d.model_net, True), pal.up if d.model_net >= 0 else pal.down,
                      [f"{d.taken} taken of {len(d.picks)} picks, {d.wins} won",
                       'win rate %.0f%%' % (100.0 * d.wins / d.taken) if d.taken else 'no trade taken',
                       'model: 1000 shares a pick']))
        cards.append((f"SIP trader {day}", money(d.trader_net, True) if d.trader_trades else 'no trades',
                      (pal.up if d.trader_net >= 0 else pal.down) if d.trader_trades else pal.muted,
                      [f"{d.trader_trades} round trips, {d.trader_wins} won", 'its own sizes and exits (paper)']))
    else:
        cards += [None, None]
    model = sum(d.model_net for d in st.days.values())
    trader = sum(d.trader_net for d in st.days.values())
    taken = sum(d.taken for d in st.days.values())
    wins = sum(d.wins for d in st.days.values())
    cards.append((f"All validated days ({len(st.days)})", money(model, True), pal.up if model >= 0 else pal.down,
                  [f"{taken} taken, {wins} won" + (' (%.0f%%)' % (100.0 * wins / taken) if taken else ''),
                   'SIP trader ' + money(trader, True)]))
    return cards


PICK_COLS = [('Session', 11), ('Rank', -5), ('Ticker', 8), ('Score', -7), ('Risk', 9), ('Outcome', 15), ('Net %', -8),
             ('Net $', -10), ('Entry', -8), ('Exit', 24), ('Targets', -8), ('Max up', -8), ('Max down', -9),
             ('Trader', 20), ('Trader $', -10), ('Why', 70)]
TRADER_COLS = [('Ticker', 8), ('Session', 12), ('Entry', 10), ('Exit mode', 10), ('Result', 8), ('Net $', -10),
               ('Net %', -8), ('Shares', -8), ('Cost', -11), ('Avg buy', -9), ('Avg sell', -9), ('Exits', 16)]
CHART_TITLE = 'Net by day: the validated SIP picks against the SIP trader (today: live session scores)'


def pick_rows(st: ValState, shown: str):
    """(pick rows, colours, trader rows, colours, trader tab title) of the day shown ('' = today, live)."""
    rows, colours, trows, tcol = [], [], [], []
    if not shown:                       # today: each session's replayed list, live
        t = st.today()
        for i in range(3):
            s = jget(jget(t, 'sessions'), PHASES[i])
            if not isinstance(s, dict) or 'trades' not in s:
                continue
            for tr in s['trades'] or []:
                out = jstr(tr, 'Outcome')
                np_ = jget(tr, 'Net_Pct')
                rows.append([PHASE_NAMES[i] + (' (live)' if jstr(s, 'status') == 'live' else ''),
                             '%.0f' % jnum(tr, 'Rank'), jstr(tr, 'Ticker'), '-', '-', out,
                             pct_text(float(np_)) if is_num(np_) else '-', money(jnum(tr, 'Net_Dollars'), True), '-',
                             '', '%.0f' % jnum(tr, 'Targets_Hit'), '-', '-', '', '', jstr(tr, 'Why')])
                colours.append(outcome_colour(out))
        return rows, colours, trows, tcol, 'SIP trader round trips (validated days)'
    d = st.days.get(shown) or DayFiles()
    for r in d.picks:
        out = csv_str(r, 'Outcome')
        rows.append([csv_str(r, 'Trader_Session'), csv_str(r, 'DT_Rank'), csv_str(r, 'Ticker'),
                     csv_str(r, 'Day_Trade_Score'), csv_str(r, 'Collapse_Risk'), out, csv_pct(r, 'Net_Pct'),
                     money(csv_num(r, 'Net_Dollars'), True), csv_str(r, 'Average_Entry'), csv_str(r, 'Exit_Reason'),
                     csv_str(r, 'Targets_Hit'), csv_pct(r, 'Max_Up_Pct'), csv_pct(r, 'Max_Down_Pct'),
                     csv_str(r, 'Trader_Result'),
                     '-' if not csv_str(r, 'Trader_Net') else money(csv_num(r, 'Trader_Net'), True), csv_str(r, 'Why')])
        colours.append(outcome_colour(out))
    for r in d.trader:
        res = csv_str(r, 'Result')
        trows.append([csv_str(r, 'Ticker'), csv_str(r, 'Session'), csv_str(r, 'Entry'), csv_str(r, 'Exit_Mode'), res,
                      money(csv_num(r, 'Net'), True), csv_pct(r, 'Net_Pct'), csv_str(r, 'Shares'),
                      money(csv_num(r, 'Cost')), csv_str(r, 'Avg_Buy'), csv_str(r, 'Avg_Sell'), csv_str(r, 'Exits')])
        tcol.append(pal.up if res == 'Win' else (pal.down if res == 'Loss' else pal.text))
    return rows, colours, trows, tcol, f"SIP trader round trips ({len(d.trader)})"


def net_chart(st: ValState):
    """(labels, series): the last 15 validated days, then today's live score when it is not validated yet."""
    days = st.sorted_days()[-15:]
    series = [('SIP picks (model, 1000 shares)', MODEL_C, []), ('SIP trader', TRADER_C, [])]
    labels = []
    for d in days:
        f = st.days[d]
        labels.append(d[5:])
        series[0][2].append(f.model_net)
        series[1][2].append(f.trader_net if f.trader_trades else math.nan)
    comb = jget(st.today(), 'combined')
    if isinstance(comb, dict) and (not days or days[-1] != today()):
        labels.append('today')
        series[0][2].append(jnum(comb, 'net_dollars'))
        series[1][2].append(math.nan)
    return labels, series


def dump(st: ValState, shown: str = '') -> str:
    """--dump: what the window shows, as text (no window)."""
    if shown and shown not in st.days:
        shown = ''
    rows, _c, trows, _t, _title = pick_rows(st, shown)
    out = [f"osa_validation: {st.dir()}, {len(st.days)} validated days, side {st.side}, shown: "
           f"{shown or 'today (live)'}\n", dump_cards(header_cards(st, shown))]
    labels, series = net_chart(st)
    out.append(dump_table('Net by day', [('Day', 0)] + [(s[0], 0) for s in series],
                          [[lbl] + ['-' if math.isnan(s[2][i]) else '%.2f' % s[2][i] for s in series]
                           for i, lbl in enumerate(labels)]))
    out.append(dump_table('Picks', PICK_COLS, rows))
    out.append(dump_table('SIP trader round trips' + ('' if shown else ' (validated days)'), TRADER_COLS, trows))
    return ''.join(out)


class App(tk.Tk):
    def __init__(self, main_root, core: str | None = None, side: str = 'long', osa_home: str | None = None,
                 day: str | None = None):
        super().__init__(className=WM_CLASS)
        from .window_icon import set_window_icon
        set_window_icon(self)
        from .legal_notices import add_legal_menu
        add_legal_menu(self)   # Help > About / Legal Notices
        self.title(TITLE)
        self.geometry('1500x940')
        self.configure(background=pal.bg)
        setup_style(self)
        self.main_root = str(main_root)
        self.osa_home = osa_home or default_osa_home()
        c = find_core(self.main_root, core)
        self.core, self.root_dir, self.production, self.side = c['name'], c['root'], c['production'], side
        self.st = ValState(self.root_dir, side)
        self.st.load()
        self.shown = day or ''
        self.runner = CommandRunner(self)
        self.fonts = card_fonts(self)
        self._build()
        self.fill()
        self._timer = self.after(5000, self._tick)

    def _build(self):
        self.header = tk.Canvas(self, height=HEADER_HEIGHT, background=pal.bg, highlightthickness=0)
        self.header.pack(fill='x')
        self.header.bind('<Configure>', lambda _e: self.draw_header())
        bar = ttk.Frame(self, padding=(10, 4))
        bar.pack(fill='x')
        ttk.Label(bar, text='Day').pack(side='left')
        self.day_box = ttk.Combobox(bar, state='readonly', width=13)
        self.day_box.pack(side='left', padx=4)
        self.day_box.bind('<<ComboboxSelected>>', lambda _e: self.pick_day())
        ttk.Label(bar, text='Core').pack(side='left', padx=(12, 0))
        self.cores = load_cores(self.main_root)
        self.core_box = ttk.Combobox(bar, state='readonly', width=34, values=[core_label(c) for c in self.cores])
        self.core_box.current(next((i for i, c in enumerate(self.cores) if c['name'] == self.core), 0))
        self.core_box.pack(side='left', padx=4)
        self.side_box = ttk.Combobox(bar, state='readonly', width=7, values=['Long', 'Short'])
        self.side_box.current(1 if self.side == 'short' else 0)
        self.side_box.pack(side='left', padx=6)
        self.core_box.bind('<<ComboboxSelected>>', lambda _e: self.reopen())
        self.side_box.bind('<<ComboboxSelected>>', lambda _e: self.reopen())
        self.score_btn = ttk.Button(bar, text='Score today now', command=self.score_now)
        self.score_btn.pack(side='left', padx=(16, 0))
        self.note = ttk.Label(bar, style='Muted.TLabel',
                              text='Today is scored live by session; a day is validated in full at 16:35 and 05:32.')
        self.note.pack(side='left', padx=12, fill='x', expand=True)
        self.chart = tk.Canvas(self, height=250, background=pal.bg, highlightthickness=0)
        self.chart.pack(fill='x')
        self.chart.bind('<Configure>', lambda _e: self.draw_chart())
        self.status = ttk.Label(self, relief='sunken', anchor='w', padding=(6, 2))
        self.status.pack(fill='x', side='bottom')
        self.book = ttk.Notebook(self)
        self.book.pack(fill='both', expand=True, padx=6, pady=6)
        self.picks = ScoreTable(self.book, PICK_COLS)
        self.trader = ScoreTable(self.book, TRADER_COLS)
        self.book.add(self.picks, text='Picks')
        self.book.add(self.trader, text='SIP trader round trips')

    def draw_header(self):
        draw_cards(self.header, header_cards(self.st, self.shown), 200, self.fonts)

    def draw_chart(self):
        cv = self.chart
        cv.delete('all')
        w, h = max(cv.winfo_width(), 1), max(cv.winfo_height(), 1)
        labels, series = net_chart(self.st)
        draw_bars(cv, (10, 4, w - 20, h - 8), CHART_TITLE, labels, series, 0, '%.0f')

    def fill(self):
        # the day list: today (live) first, then every validated day, newest first
        values = ['Today (live)'] + list(reversed(self.st.sorted_days()))
        self.day_box.configure(values=values)
        if self.shown and self.shown not in self.st.days:
            self.shown = ''
        self.day_box.current(values.index(self.shown) if self.shown else 0)
        rows, colours, trows, tcol, ttitle = pick_rows(self.st, self.shown)
        self.trader.set_rows(trows, tcol)
        self.book.tab(1, text=ttitle)
        self.picks.set_rows(rows, colours)
        self.book.tab(0, text=f"Picks ({len(rows)})")
        self.draw_header()
        self.draw_chart()
        self.update_status()

    def pick_day(self):
        i = self.day_box.current()
        self.shown = '' if i <= 0 else self.day_box.get()
        self.fill()

    def update_status(self):
        self.status.configure(text=f"{self.st.dir()}   checked {checked_text(self.st.loaded)} (every 5 s, read only)   "
                                   f"{len(self.st.days)} validated days"
                                   + ('   scoring today ...' if self.runner.busy() else ''))

    def reopen(self):
        c = self.cores[self.core_box.current()]
        self.core, self.root_dir, self.production = c['name'], c['root'], c['production']
        self.side = 'short' if self.side_box.current() == 1 else 'long'
        self.st = ValState(self.root_dir, self.side)
        self.st.load()
        self.fill()

    def _tick(self):
        if self.st.load():
            self.fill()
        else:
            self.update_status()
            self.draw_header()
        self._timer = self.after(5000, self._tick)

    def score_now(self):
        script = scorer_path(self.osa_home)
        if not script.exists():
            messagebox.showerror('Score today now', f"The scorer is not there:\n{script}", parent=self)
            return
        self.score_btn.state(['disabled'])
        self.note.configure(text="Scoring today's sessions (osa_sip_session_scores.sh): about a minute ...")
        self.update_status()
        self.runner.run(score_argv(self.osa_home, self.core, self.production), self._scored)

    def _scored(self, rc: int, out: str, err: str):
        self.score_btn.state(['!disabled'])
        self.note.configure(text="Scored: today's picks below are the fresh ones." if rc == 0 else
                            f"The scorer ended with exit {rc}: {(err or out)[:300]}",
                            style='Up.TLabel' if rc == 0 else 'Down.TLabel')
        if self.st.load():
            self.fill()
        else:
            self.update_status()


def state_for(main_root, core: str | None = None, side: str = 'long') -> ValState:
    c = find_core(main_root, core)
    st = ValState(c['root'], side)
    st.load()
    return st


def run(main_root, core=None, side='long', osa_home=None, day=None) -> int:
    App(main_root, core, side, osa_home, day).mainloop()
    return 0


def smoke(main_root, core=None, side='long', osa_home=None, day=None) -> int:
    """Opens the window, draws it once and closes (the headless start test)."""
    app = App(main_root, core, side, osa_home, day)
    app.update()
    app.destroy()
    return 0

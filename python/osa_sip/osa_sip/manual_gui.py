# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The OSA manual trade window (Tk): enter a trade with your own parameters and have the SIP trader place
and manage it (broker/manual.py), outside the trader's limits.

  automate/osa_manual_trade_gui.sh         (or python/osa_sip/osa_sip_manual_trade.py gui)

New trade   buy (scale in: a ladder of limit buys, plus an optional stop and a ladder of sell targets)
            or sell shares already held (scale out: a ladder of limit sells, plus an optional stop).
            The panel on the right shows every order the ticket makes, what it costs and what to watch:
            capital reserves low, unsettled cash, the session, limits far from the last price.
            Below it, the ticker's technical check: each check, technical vs news points, the gate's verdict,
            the SIP trader's latest technical refusal and the headlines (picks_gui.TechPanel).
Picks       every SIP list's picks with their technical ratings and news (picks_gui.PicksPanel); double-click
            one to start a ticket for it. Without news keys or a news database: the technical side and a note.
Tickets     every ticket, what it has done and its manual ledger lines; cancel a ticket.
Hot picks   add / remove the manual hot picks (picks.py: the SIP run analyzes them and holds them list spots) and see
            every active pick, manual and from the feeds (picks_entry_gui.py). "Add hot pick" on the New trade form
            opens it with the form's ticker.
HALT        (top, red) every live and paper switch of every broker off at once (automate/osa_trader.sh halt all
            --mode all), no confirm, then the live trader's kill cancels its working orders and trips the live kill
            switch (KILL_live). To resume live: osa_trader.sh unkill --mode live, then the switch with its typed
            confirm (docs/safeguards.md); paper needs only its switch confirm.

The window never talks to the broker itself: it reads the account through `osa_sip_trader.py
manual-status` (read-only), writes the ticket file and runs `osa_sip_trader.py manual` to place it at
once (when a cycle is running, the next cycle places it).
"""

from __future__ import annotations

import datetime
import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from .broker import manual, manual_form
from .broker.settings import TradeConfigError, TradePaths, TradeSettings
from .picks_gui import PicksPanel, TechPanel
from . import pick_tech
from .settings_gui import fill, text_widget
from .window_icon import set_window_icon

MODES = ('paper', 'dry_run', 'live', 'virtual')   # virtual: a SIP model core's simulated account
UNITS_BUY = ('shares', 'dollars')
UNITS_SELL = ('shares', '% of free shares')
WEIGHTS = {'even': 'even', 'more at better prices': 'heavier'}
DURATIONS = {'today only': 'day', 'until cancelled': 'gtc'}


def eastern_now() -> datetime.datetime:
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo('America/New_York')).replace(tzinfo=None)


def money(v) -> str:
    return 'n/a' if v is None else f"{v:,.2f}"


def num(text: str):
    text = str(text).strip().replace(',', '').replace('$', '')
    if not text:
        return None
    return float(text)


# ------------------------------------------------------------------------------------------------
# The trader command line, run in the background
# ------------------------------------------------------------------------------------------------
class TraderCommands:
    def __init__(self, data_dir: Path, python: str | None = None, api: str = 'webull', core: str = ''):
        self.data_dir, self.api, self.core = data_dir, api, core     # core: a dev core's name ('' = production)
        self.python = python or os.environ.get('OSA_TRADER_PYTHON') or sys.executable
        self.script = Path(__file__).resolve().parents[1] / 'osa_sip_trader.py'

    def argv(self, command: str, mode: str, *extra) -> list[str]:
        return [self.python, str(self.script), command, '--mode', mode, '--data-dir', str(self.data_dir),
                *(['--api', self.api] if self.api != 'webull' else []), *(['--core', self.core] if self.core else []),
                '--log-level', 'ERROR', *extra]

    def run(self, command: str, mode: str, *extra, timeout: int = 120) -> tuple[int, str]:
        try:
            p = subprocess.run(self.argv(command, mode, *extra), capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as error:
            return 1, str(error)
        out = (p.stdout or '').strip()
        if p.returncode and p.stderr:
            out = (out + '\n' + p.stderr.strip()[-2000:]).strip()
        return p.returncode, out

    def status(self, mode: str, quote: str = '') -> dict:
        rc, out = self.run('manual-status', mode, *(['--quote', quote] if quote else []))
        for line in out.splitlines():
            if line.startswith('{'):
                return json.loads(line)
        raise TradeConfigError(out or f"manual-status exited {rc}")


HALT_TIMEOUT = 360         # the switch step, then the live kill (osa_trader.sh halt gives it 300 s)


def halt_argv(repo: Path | None = None) -> list[str]:
    """The HALT button's command: automate/osa_trader.sh halt all --mode all (switches off, then the live kill)."""
    repo = repo or Path(os.environ.get('OSA_PUBLIC_REPO') or Path(__file__).resolve().parents[3])
    return [str(repo / 'automate' / 'osa_trader.sh'), 'halt', 'all', '--mode', 'all', '--by', 'osa_sip_manual_trade',
            '--reason', 'HALT button (manual trade window)']


def run_halt(data_dir, runner=None, repo: Path | None = None) -> tuple[int, str]:
    """(exit code, output) of the HALT: every switch off, then the live trader's kill (cancels working orders, trips
    KILL_live). 5 = the switches are off but the cancel step failed. runner(argv, env, timeout): the tests."""
    env = dict(os.environ, OSA_DATA=str(data_dir), OSAdata=str(data_dir))
    runner = runner or (lambda a, e, t: subprocess.run(a, capture_output=True, text=True, timeout=t, env=e,
                                                       stdin=subprocess.DEVNULL))
    try:
        out = runner(halt_argv(repo), env, HALT_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as error:
        return 1, f'halt failed: {error}'
    text = ((out.stdout or '') + ('\n' + out.stderr if out.returncode and out.stderr else '')).strip()
    return out.returncode, text or 'halt: no output'


# ------------------------------------------------------------------------------------------------
# The window
# ------------------------------------------------------------------------------------------------
WM_CLASS = 'osa_manual_trade_tk'   # matches osa_manual_trade_tk.desktop, so GNOME shows the OSA icon


class App(tk.Tk):
    def __init__(self, data_dir: Path, mode: str = 'paper', commands: TraderCommands | None = None,
                 api: str = 'webull', core: str = ''):
        super().__init__(className=WM_CLASS)
        self.data_dir = data_dir
        self.tpaths = TradePaths(data_dir, api)        # the broker the tickets go to (its own folder)
        self.commands = commands or TraderCommands(data_dir, api=api, core=core)
        self.view: dict = {}
        self.settings = TradeSettings()
        self.busy = 0
        self.results = queue.Queue()            # (done, result) from the background threads
        self.title('OSA manual trades: the SIP trader places them for you')
        set_window_icon(self)
        from .legal_notices import add_legal_menu
        add_legal_menu(self)   # Help > About / Legal Notices
        self.geometry('1450x900')
        style = ttk.Style(self)
        if 'clam' in style.theme_names():
            style.theme_use('clam')
        style.configure('TNotebook.Tab', padding=(12, 4))
        style.configure('Live.TLabel', foreground='#b00020', font=('TkDefaultFont', 10, 'bold'))
        style.configure('Head.TLabel', font=('TkDefaultFont', 10, 'bold'))
        style.configure('Halt.TButton', foreground='#ffffff', background='#b00020', font=('TkDefaultFont', 10, 'bold'))
        style.map('Halt.TButton', background=[('active', '#d0102a')])

        top = ttk.Frame(self, padding=(8, 6))
        top.pack(fill='x')
        ttk.Label(top, text='Account').pack(side='left')
        self.mode = tk.StringVar(value=mode)
        box = ttk.Combobox(top, textvariable=self.mode, values=MODES, width=9, state='readonly')
        box.pack(side='left', padx=4)
        box.bind('<<ComboboxSelected>>', lambda e: self.mode_changed())
        ttk.Button(top, text='Refresh account', command=self.refresh_account).pack(side='left', padx=4)
        # HALT: every live and paper switch of every broker off, at once, no confirm, then the live trader's kill
        # cancels its working orders and trips KILL_live (automate/osa_trader.sh halt all --mode all; review 12/10
        # PI2-1, 12/11 D1). Resuming live: osa_trader.sh unkill --mode live, then the switch's typed confirm
        ttk.Button(top, text='HALT', style='Halt.TButton', command=self.halt).pack(side='left', padx=8)
        self.banner = ttk.Label(top, text='')
        self.banner.pack(side='left', padx=12)
        self.account = ttk.Label(self, padding=(8, 0), text='', justify='left')
        self.account.pack(fill='x')

        nb = ttk.Notebook(self)
        nb.pack(fill='both', expand=True, padx=4, pady=4)
        self.form = TradeForm(nb, self)
        nb.add(self.form, text='New trade')
        self.picks = PicksPanel(nb, data_dir, on_open=self.ticket_for)
        nb.add(self.picks, text='Picks: technical and news')
        self.tickets = TicketsTab(nb, self)
        nb.add(self.tickets, text='Tickets')
        from .picks_entry_gui import HotPicksTab
        self.hot_picks = HotPicksTab(nb, data_dir, say=self.say)
        nb.add(self.hot_picks, text='Hot picks')
        self.notebook = nb
        self.status = ttk.Label(self, relief='sunken', anchor='w', padding=(6, 2))
        self.status.pack(fill='x', side='bottom')
        self.mode_changed()
        self.poll_job = self.after(100, self.poll)

    # ---- background work ----

    def background(self, what: str, fn, done):
        """Run fn() in a thread, then done(result or exception) in the Tk thread."""
        self.busy += 1
        self.say(what + ' ...')

        def work():
            try:
                result = fn()
            except Exception as error:      # noqa: BLE001 - shown to the user
                result = error
            self.results.put((done, result))    # Tk is only touched from its own thread (poll)
        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        while True:
            try:
                done, result = self.results.get_nowait()
            except queue.Empty:
                break
            self.busy -= 1
            done(result)
        self.poll_job = self.after(100, self.poll)

    def destroy(self):
        if getattr(self, 'poll_job', None):
            self.after_cancel(self.poll_job)
            self.poll_job = None
        super().destroy()

    def say(self, text: str):
        self.status.configure(text=text)

    def ticket_for(self, ticker: str):
        """A pick double-clicked on the Picks tab: its ticker in the New trade form (nothing is sent)."""
        try:
            self.form.prefill(ticker)
        except ValueError as error:
            self.say(str(error))
            return
        self.notebook.select(self.form)

    # ---- account ----

    def live_view_only(self) -> bool:
        from .broker import live_switch
        return self.mode.get() == 'live' and live_switch.level(self.tpaths.root, self.tpaths.api or 'webull', 'live') != 'on'

    def halt(self):
        """The HALT button: every live and paper switch off (main root and core roots), no confirm, logged in
        trading/live_switch_log.jsonl; then the live trader's kill cancels its working orders and trips the live kill
        switch (KILL_live): automate/osa_trader.sh halt all --mode all (review 12/10 PI2-1, 12/11 decision D1). The
        switches go off first, so a slow broker never delays the halt. Resuming live takes osa_trader.sh unkill --mode
        live, then the switch with its typed confirm. A failed cancel step (exit 5) is shown as an error."""
        self.say('HALT: turning every switch off, then cancelling working live orders (trips KILL_live) ...')
        self.background('HALT', lambda: run_halt(self.tpaths.data_dir), self.halt_done)

    def halt_done(self, result):
        rc, text = result if isinstance(result, tuple) else (1, f'halt failed: {result}')
        first = text.splitlines()[0] if text else 'halt: no output'
        if rc == 0:
            self.say(first + ' (resume live: osa_trader.sh unkill --mode live, then the switch confirm)')
            messagebox.showwarning('HALT', text, parent=self)
        else:
            self.say(f'HALT: exit {rc}: {first}')
            messagebox.showerror('HALT', f'HALT ended with code {rc}' + (
                ' (the switches are off but the cancel step failed: working live orders may still be at the broker)'
                if rc == 5 else '') + ':\n' + text, parent=self)
        self.mode_changed()

    def mode_changed(self):
        mode = self.mode.get()
        try:
            self.settings = TradeSettings.load_for_mode(self.tpaths, mode)
        except TradeConfigError as error:
            messagebox.showerror('Settings', str(error), parent=self)
            self.settings = TradeSettings()
        if mode == 'live':
            self.banner.configure(text='LIVE: real money' + (' (view only: the live switch is not on)'
                                                             if self.live_view_only() else ''), style='Live.TLabel')
        else:
            self.banner.configure(text=f"{mode}: no real money", style='TLabel')
        self.view = {}
        self.form.mode_changed()
        self.tickets.refresh()
        self.refresh_account()

    def refresh_account(self, quote: str = ''):
        mode = self.mode.get()
        self.background(f"reading the {mode} account", lambda: self.commands.status(mode, quote),
                        lambda r: self._account(r, mode))

    def _account(self, result, mode):
        if mode != self.mode.get():
            return
        if isinstance(result, Exception):
            self.account.configure(text=f"Account not read: {result}")
            self.say('account not read')
            return
        self.view = result
        cash = result.get('cash') or {}
        floor = result.get('reserve_floor')
        committed = (result.get('auto_working_buys') or 0) + (result.get('manual_working_buys') or 0)
        free = (cash.get('settled') or 0) - committed if cash.get('settled') is not None else None
        low = free is not None and floor is not None and free < floor
        lines = [f"{mode}  session {result.get('session')}  at {result.get('time', '')[11:16]} ET     "
                 f"settled cash {money(cash.get('settled'))}   unsettled {money(cash.get('unsettled'))}   "
                 f"working buys: SIP {money(result.get('auto_working_buys'))}, manual "
                 f"{money(result.get('manual_working_buys'))}   free settled {money(free)}   "
                 f"capital reserve {money(floor)}" + ('   RESERVES LOW' if low else ''),
                 f"positions {len(result.get('positions') or {})}   SIP trader holds "
                 + (', '.join(f"{t} {q}" for t, q in (result.get('auto_held') or {}).items()) or 'nothing')
                 + ('   KILL SWITCH: ' + result['kill'] if result.get('kill') else '')]
        self.account.configure(text='\n'.join(lines), style='Live.TLabel' if low or result.get('kill') else 'TLabel')
        self.say(f"account read at {datetime.datetime.now():%H:%M:%S}")
        self.form.account_updated()


SHORT_TEXT = ('Manual tickets buy, or sell shares the account holds: they cannot open a short position. Nothing is '
              'set up to send. Choose Buy or Sell to make an ordinary ticket.')


class TradeForm(ttk.Frame):
    def __init__(self, parent, app: App):
        super().__init__(parent)
        self.app = app
        self.last: dict = {}                   # ticker -> last price from the latest quote
        panes = ttk.PanedWindow(self, orient='horizontal')
        panes.pack(fill='both', expand=True)
        left = ttk.Frame(panes, padding=8)
        panes.add(left, weight=2)
        right = ttk.Frame(panes, padding=8)
        panes.add(right, weight=3)

        v = self.vars = {
            'side': tk.StringVar(value='BUY'), 'ticker': tk.StringVar(), 'order_type': tk.StringVar(value='LIMIT'),
            'amount': tk.StringVar(value='100'), 'unit': tk.StringVar(value='shares'),
            'tranches': tk.StringVar(value='1'), 'first': tk.StringVar(), 'step': tk.StringVar(value='1'),
            'step_kind': tk.StringVar(value='%'), 'weight': tk.StringVar(value='even'),
            'stop': tk.StringVar(), 'targets': tk.StringVar(value='0'), 'target_first': tk.StringVar(),
            'target_step': tk.StringVar(value='2'), 'target_kind': tk.StringVar(value='%'),
            'target_weight': tk.StringVar(value='even'), 'extended': tk.BooleanVar(value=False),
            'duration': tk.StringVar(value='today only'), 'note': tk.StringVar()}
        row = 0

        def label(text, r, head=False):
            ttk.Label(left, text=text, style='Head.TLabel' if head else 'TLabel').grid(row=r, column=0, sticky='w',
                                                                                      pady=(8 if head else 2, 2))

        label('Trade', row, True)
        row += 1
        label('Side', row)
        f = ttk.Frame(left)
        f.grid(row=row, column=1, columnspan=3, sticky='w')
        self.short_request = ''                 # a ticker opened with --side short (manual tickets cannot short)
        ttk.Radiobutton(f, text='Buy (scale in)', value='BUY', variable=v['side'],
                        command=self.side_chosen).pack(side='left')
        ttk.Radiobutton(f, text='Sell shares held (scale out)', value='SELL', variable=v['side'],
                        command=self.side_chosen).pack(side='left', padx=8)
        row += 1
        label('Ticker', row)
        e = ttk.Entry(left, textvariable=v['ticker'], width=10)
        e.grid(row=row, column=1, sticky='w')
        e.bind('<Return>', lambda _e: self.quote())
        ttk.Button(left, text='Quote', command=self.quote).grid(row=row, column=2, sticky='w')
        self.quote_label = ttk.Label(left, text='')
        self.quote_label.grid(row=row, column=3, sticky='w')
        row += 1
        self.held_label = ttk.Label(left, text='', foreground='#555555')
        self.held_label.grid(row=row, column=1, columnspan=3, sticky='w')
        row += 1
        label('Order type', row)
        f = ttk.Frame(left)
        f.grid(row=row, column=1, columnspan=3, sticky='w')
        ttk.Radiobutton(f, text='Limit', value='LIMIT', variable=v['order_type']).pack(side='left')
        ttk.Radiobutton(f, text='Market (9:30-16:00, one tranche)', value='MARKET',
                        variable=v['order_type']).pack(side='left', padx=8)
        row += 1
        label('Size', row)
        ttk.Entry(left, textvariable=v['amount'], width=10).grid(row=row, column=1, sticky='w')
        self.unit_box = ttk.Combobox(left, textvariable=v['unit'], values=UNITS_BUY, width=16, state='readonly')
        self.unit_box.grid(row=row, column=2, sticky='w')
        self.all_button = ttk.Button(left, text='All free shares', command=self.all_free)
        self.all_button.grid(row=row, column=3, sticky='w')
        row += 1

        label('Scale in / out', row, True)
        row += 1
        label('Tranches', row)
        ttk.Spinbox(left, from_=1, to=manual.MAX_TRANCHES, textvariable=v['tranches'], width=5).grid(
            row=row, column=1, sticky='w')
        ttk.Combobox(left, textvariable=v['weight'], values=list(WEIGHTS), width=20, state='readonly').grid(
            row=row, column=2, columnspan=2, sticky='w')
        row += 1
        label('First limit price', row)
        ttk.Entry(left, textvariable=v['first'], width=10).grid(row=row, column=1, sticky='w')
        ttk.Button(left, text='Use last price', command=self.use_last).grid(row=row, column=2, sticky='w')
        row += 1
        label('Step between tranches', row)
        ttk.Entry(left, textvariable=v['step'], width=10).grid(row=row, column=1, sticky='w')
        ttk.Combobox(left, textvariable=v['step_kind'], values=('%', '$'), width=4, state='readonly').grid(
            row=row, column=2, sticky='w')
        self.step_help = ttk.Label(left, text='', foreground='#555555')
        self.step_help.grid(row=row, column=3, sticky='w')
        row += 1

        label('Exits', row, True)
        row += 1
        label('Stop price', row)
        ttk.Entry(left, textvariable=v['stop'], width=10).grid(row=row, column=1, sticky='w')
        ttk.Label(left, text='optional; resting stop 9:30-16:00, watched outside it',
                  foreground='#555555').grid(row=row, column=2, columnspan=2, sticky='w')
        row += 1
        self.target_rows = []
        label_t = ttk.Label(left, text='Sell targets (buy)')
        label_t.grid(row=row, column=0, sticky='w')
        w1 = ttk.Spinbox(left, from_=0, to=manual.MAX_TRANCHES, textvariable=v['targets'], width=5)
        w1.grid(row=row, column=1, sticky='w')
        w2 = ttk.Combobox(left, textvariable=v['target_weight'], values=list(WEIGHTS), width=20, state='readonly')
        w2.grid(row=row, column=2, columnspan=2, sticky='w')
        self.target_rows.append((label_t, w1, w2))
        row += 1
        label_t = ttk.Label(left, text='First target')
        label_t.grid(row=row, column=0, sticky='w')
        w1 = ttk.Entry(left, textvariable=v['target_first'], width=10)
        w1.grid(row=row, column=1, sticky='w')
        w2 = ttk.Label(left, text='then each step higher:', foreground='#555555')
        w2.grid(row=row, column=2, columnspan=2, sticky='w')
        self.target_rows.append((label_t, w1, w2))
        row += 1
        label_t = ttk.Label(left, text='Target step')
        label_t.grid(row=row, column=0, sticky='w')
        w1 = ttk.Entry(left, textvariable=v['target_step'], width=10)
        w1.grid(row=row, column=1, sticky='w')
        w2 = ttk.Combobox(left, textvariable=v['target_kind'], values=('%', '$'), width=4, state='readonly')
        w2.grid(row=row, column=2, sticky='w')
        self.target_rows.append((label_t, w1, w2))
        row += 1

        label('When', row, True)
        row += 1
        ttk.Checkbutton(left, text='Extended hours too (4:00-9:30, 16:00-20:00; limit orders only)',
                        variable=v['extended']).grid(row=row, column=0, columnspan=4, sticky='w')
        row += 1
        label('Good for', row)
        ttk.Combobox(left, textvariable=v['duration'], values=list(DURATIONS), width=16, state='readonly').grid(
            row=row, column=1, columnspan=2, sticky='w')
        row += 1
        label('Note', row)
        ttk.Entry(left, textvariable=v['note'], width=44).grid(row=row, column=1, columnspan=3, sticky='we')
        row += 1
        buttons = ttk.Frame(left)
        buttons.grid(row=row, column=0, columnspan=4, sticky='w', pady=(14, 0))
        self.send_button = ttk.Button(buttons, text='Send to the SIP trader', command=self.send)
        self.send_button.pack(side='left')
        ttk.Button(buttons, text='Clear', command=self.clear).pack(side='left', padx=6)
        ttk.Button(buttons, text='Add hot pick', command=self.hot_pick).pack(side='left', padx=6)

        ttk.Label(right, text='What this ticket does', style='Head.TLabel').pack(anchor='w')
        frame, self.preview = text_widget(right, height=12)
        frame.pack(fill='both', expand=True)
        ttk.Label(right, text="The ticker's technical check and news", style='Head.TLabel').pack(anchor='w', pady=(8, 0))
        self.tech = TechPanel(right, app.data_dir, height=18)
        self.tech.pack(fill='both', expand=True)
        self.tech_job = None
        for var in v.values():
            var.trace_add('write', lambda *_a: self.refresh())
        v['ticker'].trace_add('write', lambda *_a: self.tech_later())
        self.show_tech()
        self.refresh()

    def hot_pick(self):
        """The Hot picks tab with this form's ticker (a pick for the SIP run, not a ticket)."""
        self.app.hot_picks.prefill(self.ticker())
        self.app.notebook.select(self.app.hot_picks)

    # ---- the ticker's technical check ----

    def tech_later(self):
        if self.tech_job:
            self.after_cancel(self.tech_job)
        self.tech_job = self.after(300, self.show_tech)

    def show_tech(self):
        """The ticker's latest pick row (the first list that has it) in the technical panel."""
        self.tech_job = None
        t = self.ticker()
        rows = pick_tech.rows_for(pick_tech.picks(self.app.data_dir), t) if t else []
        return self.tech.show(rows[0] if rows else None, t)

    # ---- helpers ----

    def mode_changed(self):
        self.send_button.configure(state='disabled' if self.app.live_view_only() or self.short_request else 'normal')
        self.refresh()

    def prefill(self, ticker: str = '', side: str = ''):
        """Start with a ticker and a side (osa_news: Buy long / Sell short). Never sends: the Send button and its
        confirmation are the only way out. A short only shows why manual tickets cannot do it. A bad ticker or
        side raises ValueError and changes nothing."""
        ticker = manual_form.checked_ticker(ticker) if ticker else ''
        side = manual_form.checked_side(side) if side else ''
        if ticker:
            self.vars['ticker'].set(ticker)
        if side == 'short':
            self.short_request = self.ticker() or '?'
        self.vars['side'].set('BUY')
        self.mode_changed()

    def side_chosen(self):
        if self.short_request:                  # the user picked Buy or Sell: an ordinary ticket from here
            self.short_request = ''
            self.mode_changed()

    def account_updated(self):
        for t, p in (self.app.view.get('quotes') or {}).items():
            if p:
                self.last[t] = p
        self.refresh()

    def ticker(self) -> str:
        return self.vars['ticker'].get().strip().upper()

    def quote(self):
        t = self.ticker()
        if t:
            self.quote_label.configure(text='...')
            self.app.refresh_account(quote=t)

    def use_last(self):
        p = self.last.get(self.ticker())
        if p:
            self.vars['first'].set(f"{p:.2f}")
        else:
            self.quote()

    def free_shares(self, ticker: str):
        return manual_form.free_shares(self.app.view, ticker)

    def all_free(self):
        held = self.free_shares(self.ticker())
        if held:
            self.vars['unit'].set('shares')
            self.vars['amount'].set(str(held[3]))

    def clear(self):
        for k in ('ticker', 'first', 'stop', 'target_first', 'note'):
            self.vars[k].set('')
        self.vars['tranches'].set('1')
        self.vars['targets'].set('0')

    def build(self) -> manual.Ticket:
        """The ticket from the form (raises ValueError with a readable message): manual_form.build."""
        v = {k: x.get() for k, x in self.vars.items()}
        v['weight'], v['target_weight'] = WEIGHTS[v['weight']], WEIGHTS[v['target_weight']]
        v['duration'] = DURATIONS[v['duration']]
        return manual_form.build(v, self.last.get(self.ticker()), self.app.view, self.app.mode.get())

    def warnings(self, t: manual.Ticket) -> list[str]:
        return manual_form.warnings(t, self.app.mode.get(), self.app.view, self.app.settings,
                                    self.last.get(t.ticker), eastern_now())

    # ---- the preview ----

    def refresh(self):
        side = self.vars['side'].get()
        units = UNITS_BUY if side == 'BUY' else UNITS_SELL
        self.unit_box.configure(values=units)
        if self.vars['unit'].get() not in units:
            self.vars['unit'].set('shares')
        state = 'normal' if side == 'BUY' else 'disabled'
        for widgets in self.target_rows:
            for w in widgets[1:]:
                try:
                    w.configure(state=state if not isinstance(w, ttk.Combobox) else
                                ('readonly' if state == 'normal' else 'disabled'))
                except tk.TclError:
                    pass
        if side == 'SELL':
            self.all_button.grid()
        else:
            self.all_button.grid_remove()
        self.step_help.configure(text='each lower (adds as it drops)' if side == 'BUY'
                                 else 'each higher (sells as it rises)')
        t = self.ticker()
        self.quote_label.configure(text=f"last {self.last[t]:.2f}" if t in self.last else '')
        held = self.free_shares(t) if t else None
        self.held_label.configure(text=(f"account holds {held[0]}, SIP trader {held[1]}, other tickets {held[2]}: "
                                        f"{held[3]} free to sell") if held else '')
        if self.short_request:
            fill(self.preview, [(f"Sell short {self.short_request}: not available\n", 'h'), (SHORT_TEXT + '\n', 'err')])
            return
        parts = []
        try:
            ticket = self.build()
            errors = ticket.errors()
        except (ValueError, TypeError) as error:
            fill(self.preview, [('Not ready\n', 'h'), (f"{error}\n", 'err')])
            return
        last = self.last.get(ticket.ticker)
        parts.append((f"{ticket.side} {ticket.shares} {ticket.ticker or '?'}  "
                      f"({'market' if ticket.order_type == 'MARKET' else f'{len(ticket.tranches)} limit tranche(s)'}, "
                      f"{'extended hours too' if ticket.extended else '9:30-16:00 only'}, "
                      f"{'until cancelled' if ticket.duration == 'gtc' else 'today only'})\n", 'h'))
        parts.append(('Orders\n', 'b'))
        for i, tr in enumerate(ticket.tranches, start=1):
            price = tr['price'] or last
            value = f"{tr['shares'] * price:,.2f}" if price else '?'
            parts.append((f"  {i}. {ticket.side.lower()} {tr['shares']:>6} @ "
                          f"{'market' if tr['price'] is None else format(tr['price'], '.2f'):>8}   {value:>12}\n", 'mono'))
        if ticket.side == 'BUY':
            cost = ticket.cost(last)
            prices = [t['price'] or last for t in ticket.tranches if t['price'] or last]
            avg = cost / ticket.shares if ticket.shares and prices else None
            parts.append((f"  cost {cost:,.2f}" + (f", average {avg:.2f} with every tranche filled" if avg else '')
                          + '\n', None))
            if ticket.targets:
                parts.append(('\nScale out: sell targets for the shares that fill\n', 'b'))
                for i, tr in enumerate(ticket.targets, start=1):
                    gain = f"  {(tr['price'] - avg) * tr['shares']:+,.2f}" if avg else ''
                    parts.append((f"  {i}. sell {tr['shares']:>6} @ {tr['price']:>8.2f}{gain}\n", 'mono'))
            if ticket.stop:
                risk_ = (avg - ticket.stop) * ticket.shares if avg else None
                parts.append((f"\nStop {ticket.stop:.2f}" + (f": risk {risk_:,.2f} with every tranche filled"
                                                              if risk_ else '') + '\n', 'b'))
        else:
            proceeds = sum(t['shares'] * (t['price'] or last or 0) for t in ticket.tranches)
            parts.append((f"  proceeds about {proceeds:,.2f} (unsettled until the next trading day)\n", None))
            if ticket.stop:
                parts.append((f"\nStop {ticket.stop:.2f} for the shares not sold yet\n", 'b'))
        parts.append(('\nOutside the SIP trader limits: ', 'b'))
        parts.append(('does not count toward its orders, positions, exposure, AGBRF caps or capital floor, '
                      'is never flattened at the end of the day.\n', 'dim'))
        if errors:
            parts.append(('\nCannot send\n', 'h'))
            parts += [(f"  • {e}\n", 'err') for e in errors]
        warns = self.warnings(ticket)
        if warns:
            parts.append(('\nWarnings\n', 'h'))
            parts += [(f"  • {w}\n", 'warn') for w in warns]
        fill(self.preview, parts)

    # ---- send ----

    def send(self):
        if self.short_request:
            messagebox.showerror('Sell short', SHORT_TEXT, parent=self)
            return
        if self.app.live_view_only():
            messagebox.showerror('Live', 'Live trading is not enabled in code: live is view only.', parent=self)
            return
        try:
            ticket = self.build()
        except (ValueError, TypeError) as error:
            messagebox.showerror('Not ready', str(error), parent=self)
            return
        errors = ticket.errors()
        if errors:
            messagebox.showerror('Cannot send', '\n'.join(errors), parent=self)
            return
        warns = self.warnings(ticket)
        ticket.warnings = warns
        mode = self.app.mode.get()
        text = (f"{mode}: {ticket.side} {ticket.shares} {ticket.ticker} in {len(ticket.tranches)} order(s)"
                + (f", stop {ticket.stop:.2f}" if ticket.stop else '')
                + (f", {len(ticket.targets)} sell target(s)" if ticket.targets else '') + '.')
        if warns:
            text += '\n\nWarnings:\n' + '\n'.join(f"• {w}" for w in warns)
        text += '\n\nSend it to the SIP trader?'
        if not messagebox.askyesno('Send manual trade', text, icon='warning' if warns else 'question', parent=self):
            return
        why = manual.dev_core_submit_refusal(getattr(self.app.commands, 'core', ''), mode)   # as the submit command
        if why:
            messagebox.showerror('Not sent', why, parent=self)
            return
        try:
            path = manual.submit(self.app.tpaths, mode, ticket, eastern_now())
        except (manual.TicketError, OSError) as error:
            messagebox.showerror('Not sent', str(error), parent=self)
            return
        self.app.say(f"ticket {ticket.id} written ({path.name}); placing it")
        self.app.tickets.refresh()
        self.app.tickets.run_now()


class TicketsTab(ttk.Frame):
    COLUMNS = (('id', 70), ('created', 150), ('side', 45), ('ticker', 65), ('shares', 60), ('status', 80),
               ('bought', 60), ('avg buy', 70), ('sold', 60), ('avg sell', 70), ('held', 50), ('open', 45),
               ('good for', 70), ('note', 300))

    def __init__(self, parent, app: App):
        super().__init__(parent)
        self.app = app
        top = ttk.Frame(self, padding=(6, 4))
        top.pack(fill='x')
        ttk.Button(top, text='Refresh', command=self.refresh).pack(side='left')
        ttk.Button(top, text='Work the tickets now', command=self.run_now).pack(side='left', padx=4)
        self.cancel_button = ttk.Button(top, text='Cancel the ticket', command=self.cancel)
        self.cancel_button.pack(side='left', padx=4)
        self.show_closed = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text='Show finished tickets', variable=self.show_closed,
                        command=self.refresh).pack(side='left', padx=12)
        panes = ttk.PanedWindow(self, orient='vertical')
        panes.pack(fill='both', expand=True, padx=4, pady=4)
        self.tree = ttk.Treeview(panes, columns=[c for c, _ in self.COLUMNS], show='headings', selectmode='browse')
        for name, width in self.COLUMNS:
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, stretch=name == 'note')
        self.tree.tag_configure('closed', foreground='#777777')
        self.tree.tag_configure('refused', foreground='#b00020')
        self.tree.bind('<<TreeviewSelect>>', self.show)
        panes.add(self.tree, weight=2)
        frame, self.detail = text_widget(panes, height=14)
        panes.add(frame, weight=3)
        self.output = ''

    def refresh(self):
        keep = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for s in manual.summaries(self.app.tpaths, self.app.mode.get()):
            if s['status'] in manual.FINAL and not self.show_closed.get():
                continue
            tag = 'refused' if s['status'] == 'refused' else ('closed' if s['status'] in manual.FINAL else '')
            status = s['status'] + (' (cancelling)' if s['cancel_requested'] and s['status'] in manual.ACTIVE else '')
            self.tree.insert('', 'end', iid=s['id'], tags=(tag,), values=(
                s['id'], s['created'].replace('T', ' '), s['side'], s['ticker'], s['shares'], status,
                s['bought'], s['avg_buy'] or '', s['sold'], s['avg_sell'] or '', s['held'], s['open_orders'],
                'until cancelled' if s['duration'] == 'gtc' else 'today', s['note'] or s['reason']))
        if keep and self.tree.exists(keep[0]):
            self.tree.selection_set(keep[0])
        self.show()

    def selected(self):
        s = self.tree.selection()
        return s[0] if s else None

    def show(self, _e=None):
        tid = self.selected()
        parts = []
        if self.output:
            parts += [('Last run\n', 'b'), (self.output + '\n\n', 'mono')]
        if not tid:
            fill(self.detail, parts + [('Pick a ticket to see what it did.\n', 'dim')])
            return
        ticket, lines = manual.ticket_history(self.app.tpaths, self.app.mode.get(), tid)
        parts.append((f"Ticket {tid}\n", 'h'))
        if ticket and ticket.get('warnings'):
            parts.append(('Warnings when it was sent\n', 'b'))
            parts += [(f"  • {w}\n", 'warn') for w in ticket['warnings']]
        parts.append(('\nManual ledger\n', 'b'))
        for r in lines:
            rest = {k: v for k, v in r.items() if k not in ('time', 'event', 'ticket', 'ticker')}
            if r['event'] == 'placed':
                i = r['intent']
                rest = (f"{i['side']} {i['leg']} {i['order_type']} x{i['quantity']} "
                        f"{i.get('limit_price') or i.get('stop_price') or ''} {i['client_order_id']}")
            tag = 'err' if r['event'] in ('error', 'blocked') else ('warn' if r['event'] == 'warning' else 'mono')
            parts.append((f"  {r['time'][5:16].replace('T', ' ')}  {r['event']:<16} {rest}\n", tag))
        if not lines:
            parts.append(('  nothing yet: the next run places it\n', 'dim'))
        parts += [('\nAs entered\n', 'b'), (json.dumps(ticket, indent=2) + '\n', 'mono')]
        fill(self.detail, parts)

    def run_now(self):
        mode = self.app.mode.get()
        if self.app.live_view_only():
            return
        self.app.background('working the manual tickets', lambda: self.app.commands.run('manual', mode),
                            lambda r: self._ran(r))

    def _ran(self, result):
        if isinstance(result, Exception):
            self.output = str(result)
        else:
            rc, out = result
            self.output = out + ('' if rc == 0 else f"\n(exit {rc})")
            if 'holds the lock' in out:
                self.output += '\nA trader cycle is running: it works the tickets itself, or the next one does.'
        self.app.say(self.output.splitlines()[0] if self.output else 'done')
        self.refresh()
        self.app.refresh_account()

    def cancel(self):
        tid = self.selected()
        if not tid:
            return
        s = next((x for x in manual.summaries(self.app.tpaths, self.app.mode.get()) if x['id'] == tid), None)
        if not s or s['status'] in manual.FINAL:
            messagebox.showinfo('Cancel', 'That ticket is already finished.', parent=self)
            return
        if not messagebox.askyesno('Cancel', f"Cancel ticket {tid} ({s['side']} {s['ticker']})? Its working orders "
                                             "are cancelled; shares already bought stay in the account.", parent=self):
            return
        manual.request_cancel(self.app.tpaths, self.app.mode.get(), tid, eastern_now())
        self.refresh()
        self.run_now()


def run(data_dir=None, mode: str = 'paper', api: str = 'webull', core: str = '', ticker: str = '',
        side: str = '') -> int:
    from .config import default_data_dir
    data_dir = Path(data_dir or default_data_dir()).expanduser()
    try:                                    # refuse bad input before any window opens
        ticker = manual_form.checked_ticker(ticker) if ticker else ''
        side = manual_form.checked_side(side) if side else ''
    except ValueError as error:
        print(f"ERROR - {error}", file=sys.stderr)
        return 2
    app = App(data_dir, mode, api=api, core=core)
    if ticker or side:
        app.form.prefill(ticker, side)
    app.mainloop()
    return 0

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The TAM / FAM manual trade window (Tk; the DEV twin of osa_prod's C++ cpp/osa_hold_manual_trade, 11/30/2026 "we need to
code manual traders for TAM and FAM"): the owner's own buys and sells in a dev hold core's virtual account.

  automate/osa_hold_manual_gui.sh [--model tam|fam] [--core NAME] [--ticker SYM]

Model and core pickers (the folders under $OSA_DEV_DATA/cores/hold/<model>), a Buy / Sell ticket (symbol + quote, shares,
limit, optional stop and sell targets, buy-by days, the estimated cost and risk, a confirm dialog), the virtual
account's cash, the positions with last price and P/L (manual or plan) and the manual tickets; sell a selected manual
position, cancel an unfilled ticket. The window has no ticket logic of its own: automate/osa_hold_manual.py writes
the tickets (buy / sell / cancel) and reads the view (status, quote); the hold trader (broker/hold.py) places and
manages them on its passes. Virtual only: holds are never paper or live. Buy with no stop and no target = buy and hold.

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from .window_icon import set_window_icon

MODELS = ('tam', 'fam')
WM_CLASS = 'osa_hold_manual_tk'     # matches osa_hold_manual_tk.desktop, so GNOME shows the OSA icon
REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / 'automate' / 'osa_hold_manual.py'


def data_root() -> Path:
    """DEV's data root, where the dev hold cores are ($OSA_DEV_DATA/cores/hold/<model>, 12/04/2026)."""
    return Path(os.environ.get('OSA_DEV_DATA') or '~/osa_public_data').expanduser()


def cores(model: str, data: Path | None = None) -> list[str]:
    """The dev hold cores of a model: the folders under <data>/cores/hold/<model>, sorted."""
    d = (data or data_root()) / 'cores' / 'hold' / model
    try:
        return sorted(p.name for p in d.iterdir() if p.is_dir())
    except OSError:
        return []


def manual_argv(*args: str) -> list[str]:
    return [sys.executable, str(SCRIPT), *args]


def json_of(out: str):
    """The JSON object in a command's output (from its first '{'); None when there is none."""
    b = (out or '').find('{')
    if b < 0:
        return None
    try:
        v = json.loads(out[b:])
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def price(text: str) -> float | None:
    """A positive price from a field, else None."""
    try:
        v = float(str(text).strip())
    except ValueError:
        return None
    return v if v > 0 else None


def money(v: float, signed: bool = False) -> str:
    return f"{v:+,.2f}" if signed else f"{v:,.2f}"


def estimate(shares: int, limit_text: str, stop_text: str = '', targets_text: str = '') -> str:
    """The ticket's estimate line: its cost, the risk to the stop, buy and hold with no stop and no target."""
    limit = price(limit_text)
    if limit is None:
        return 'Enter a limit price'
    s = f"Estimated cost {money(limit * shares)}"
    stop = price(stop_text)
    if stop is not None and stop < limit:
        s += f"   risk to the stop {money((limit - stop) * shares)}"
    if not str(stop_text).strip() and not str(targets_text).strip():
        s += '   (buy and hold)'
    return s


def buy_order(model: str, core: str, ticker: str, shares: int, limit_text: str, stop_text: str = '',
              targets_text: str = '', days: int = 5) -> tuple[list[str], str]:
    """(the osa_hold_manual.py buy arguments, the confirm text) of a ticket. Raises ValueError with the reason."""
    t = ''.join(str(ticker).split()).upper()
    if not core or not t:
        raise ValueError('Pick a core and enter a symbol')
    if shares < 1:
        raise ValueError('Shares must be 1 or more')
    limit = price(limit_text)
    if limit is None:
        raise ValueError('Enter a limit price')
    args = ['buy', model, core, t, str(int(shares)), f"{limit:.4f}", '--days', str(int(days))]
    desc = f"Buy {shares} {t} at {limit:.2f} ({money(limit * shares)}) in the {model} {core} virtual account"
    stop = None
    if str(stop_text).strip():
        stop = price(stop_text)
        if stop is None or stop >= limit:
            raise ValueError('The stop must be a price under the limit')
        args += ['--stop', f"{stop:.4f}"]
        desc += f", stop {stop:.2f}"
    tdesc = []
    for tok in str(targets_text).replace(',', ' ').split():
        x = price(tok)
        if x is None or x <= limit:
            raise ValueError('Each sell target must be a price over the limit')
        args += ['--target', f"{x:.4f}"]
        tdesc.append(f"{x:.2f}")
    if tdesc:
        desc += f", targets {', '.join(tdesc)}"
    if stop is None and not tdesc:
        desc += ' (buy and hold)'
    return args, desc + '?'


def position_rows(view: dict, quotes: dict) -> list[tuple]:
    """(symbol, shares or status, cost, average, last, P/L, manual | plan) per position of the status view."""
    rows = []
    for p in view.get('positions') or []:
        sh, tk = int(p.get('shares') or 0), str(p.get('ticker') or '')
        cost, last = float(p.get('cost') or 0), quotes.get(tk) or 0
        rows.append((tk, str(sh) if sh > 0 else str(p.get('status') or ''), money(cost),
                     f"{cost / sh:.2f}" if sh > 0 else '', f"{last:.2f}" if last > 0 else '',
                     money(last * sh - cost, True) if last > 0 and sh > 0 else '',
                     'manual' if p.get('manual') else 'plan'))
    return rows


def ticket_rows(view: dict) -> list[tuple]:
    """(symbol, shares, limit, stop, targets, buy by, status [closed]) per manual ticket."""
    rows = []
    for t in view.get('tickets') or []:
        tg = ', '.join(f"{float(x.get('price') or 0):.2f}" for x in t.get('targets') or [])
        stop = float(t.get('stop') or 0)
        st = str(t.get('status') or '')
        if t.get('closed'):
            st += ' ' + str(t['closed'])[5:16].replace('T', ' ')
        rows.append((str(t.get('product') or ''), str(t.get('shares') or 0), f"{float(t.get('entry_high') or 0):.2f}",
                     f"{stop:.2f}" if stop > 0 else 'none', tg or 'none (hold)', str(t.get('entry_by') or '')[:10], st))
    return rows


def account_line(model: str, core: str, view: dict) -> str:
    held = sum(float(p.get('cost') or 0) for p in view.get('positions') or [])
    cash = view.get('cash')
    c = money(float(cash)) if cash is not None else '(no account yet: the trader makes it on its first pass)'
    return f"{model.upper()} {core}  virtual account: cash {c}   positions at cost {money(held)}"


class HoldManualWindow(tk.Tk):
    """The window. runner(argv, done) runs osa_hold_manual.py off the Tk thread; done(rc, out, err) runs on it."""

    POS_COLS = ('Symbol', 'Shares', 'Cost', 'Average', 'Last', 'P/L', 'Kind')
    TICKET_COLS = ('Symbol', 'Shares', 'Limit', 'Stop', 'Targets', 'Buy by', 'Status')

    def __init__(self, model='tam', core='', ticker='', runner=None):
        super().__init__(className=WM_CLASS)
        set_window_icon(self)
        from .legal_notices import add_legal_menu
        add_legal_menu(self)   # Help > About / Legal Notices
        root = self.root = self
        self.runner = runner or self._thread_run
        self.done_q: queue.Queue = queue.Queue()
        self.view: dict = {}
        self.quotes: dict = {}
        root.title('OSA TAM / FAM manual trades')
        head = ttk.Frame(root, padding=8)
        head.pack(fill='x')
        ttk.Label(head, text='Model').pack(side='left')
        self.model = tk.StringVar(value=model if model in MODELS else 'tam')
        m = ttk.Combobox(head, textvariable=self.model, values=MODELS, width=5, state='readonly')
        m.pack(side='left', padx=(4, 12))
        m.bind('<<ComboboxSelected>>', lambda _e: self.load_cores())
        ttk.Label(head, text='Core').pack(side='left')
        self.core = tk.StringVar(value=core)
        self.core_box = ttk.Combobox(head, textvariable=self.core, width=16, state='readonly')
        self.core_box.pack(side='left', padx=(4, 12))
        self.core_box.bind('<<ComboboxSelected>>', lambda _e: self.refresh())
        ttk.Label(head, text='VIRTUAL: no real money (holds are never paper or live)').pack(side='left', expand=True)
        ttk.Button(head, text='Refresh', command=self.refresh).pack(side='right')

        form = ttk.LabelFrame(root, text='Ticket', padding=8)
        form.pack(fill='x', padx=8)
        self.side = tk.StringVar(value='Buy')
        for i, s in enumerate(('Buy', 'Sell')):
            ttk.Radiobutton(form, text=s, value=s, variable=self.side, command=self.on_side).grid(row=0, column=i)
        self.vars = {k: tk.StringVar() for k in ('ticker', 'limit', 'stop', 'targets')}
        self.vars['ticker'].set(ticker.upper())
        self.shares, self.days = tk.IntVar(value=100), tk.IntVar(value=5)
        self.inputs = {}
        r = 1
        for label, key in (('Symbol', 'ticker'), ('Shares', 'shares'), ('Limit', 'limit'), ('Stop (optional)', 'stop'),
                           ('Sell targets (optional, comma separated)', 'targets'), ('Buy-by days', 'days')):
            ttk.Label(form, text=label).grid(row=r, column=0, sticky='w')
            if key in ('shares', 'days'):
                w = ttk.Spinbox(form, from_=1, to=1_000_000 if key == 'shares' else 60,
                                textvariable=self.shares if key == 'shares' else self.days, width=10)
            else:
                w = ttk.Entry(form, textvariable=self.vars[key], width=24)
            w.grid(row=r, column=1, sticky='w')
            self.inputs[key] = w
            r += 1
        self.last = ttk.Label(form, text='--')
        self.last.grid(row=1, column=3, sticky='w')
        ttk.Button(form, text='Quote', command=self.quote).grid(row=1, column=2, padx=6)
        self.estimate = ttk.Label(form, text='')
        self.estimate.grid(row=r, column=0, columnspan=4, sticky='w')
        self.order_btn = ttk.Button(form, text='Buy', command=self.order)
        self.order_btn.grid(row=r + 1, column=0, pady=4, sticky='w')
        for v in (*self.vars.values(), self.shares):
            v.trace_add('write', lambda *_: self.update_estimate())

        self.account = ttk.Label(root, text='', padding=(8, 4))
        self.account.pack(fill='x')
        self.positions = self._table(root, 'Positions', self.POS_COLS, (('Sell selected', self.sell_selected),))
        self.tickets = self._table(root, 'Manual tickets', self.TICKET_COLS, (('Cancel selected', self.cancel_selected),))
        self.status = ttk.Label(root, text='', padding=(8, 4))
        self.status.pack(fill='x')
        self.load_cores()
        self.update_estimate()
        root.after(100, self._poll)

    # ---- layout helpers ----
    def _table(self, root, title, cols, buttons):
        f = ttk.LabelFrame(root, text=title, padding=6)
        f.pack(fill='both', expand=True, padx=8, pady=4)
        tv = ttk.Treeview(f, columns=cols, show='headings', height=6, selectmode='browse')
        for c in cols:
            tv.heading(c, text=c)
            tv.column(c, width=90, anchor='w')
        tv.pack(fill='both', expand=True)
        for text, cmd in buttons:
            ttk.Button(f, text=text, command=cmd).pack(anchor='w', pady=(4, 0))
        return tv

    def say(self, text):
        self.status.config(text=text)

    # ---- commands (osa_hold_manual.py, off the Tk thread) ----
    def _thread_run(self, argv, done):
        def work():
            try:
                p = subprocess.run(argv, capture_output=True, text=True, timeout=60)
                res = (p.returncode, p.stdout, p.stderr)
            except (OSError, subprocess.TimeoutExpired) as error:
                res = (2, '', str(error))
            self.done_q.put((done, res))
        threading.Thread(target=work, daemon=True).start()

    def _poll(self):
        while True:
            try:
                done, res = self.done_q.get_nowait()
            except queue.Empty:
                break
            done(*res)
        self.root.after(100, self._poll)

    def load_cores(self):
        names = cores(self.model.get())
        self.core_box.config(values=names)
        if self.core.get() not in names:
            self.core.set(names[0] if names else '')
        self.refresh()

    def refresh(self):
        m, c = self.model.get(), self.core.get()
        if not c:
            self.account.config(text=f"no dev {m} core: osa_hold_core.sh init {m} NAME")
            return
        self.say(f"reading the {m} {c} account ...")

        def done(rc, out, err):
            if (m, c) != (self.model.get(), self.core.get()):
                return
            v = json_of(out)
            if v is None:
                self.say(f"not read (exit {rc}): {(err or out).strip()[:200]}")
                return
            self.view = v
            self.fill()
            for p in v.get('positions') or []:      # the held symbols' last prices for the P/L
                if p.get('ticker') not in self.quotes:
                    self.quote_only(p.get('ticker'))
            self.say(f"read at {str(v.get('time', ''))[11:16]} ET")
        self.runner(manual_argv('status', m, c), done)

    def fill(self):
        for tv, rows in ((self.positions, position_rows(self.view, self.quotes)), (self.tickets, ticket_rows(self.view))):
            tv.delete(*tv.get_children())
            for row in rows:
                tv.insert('', 'end', values=row)
        self.account.config(text=account_line(self.model.get(), self.core.get(), self.view))

    def quote(self):
        t = ''.join(self.vars['ticker'].get().split()).upper()
        if not t:
            return
        self.vars['ticker'].set(t)
        self.last.config(text='...')

        def done(_rc, out, _err):
            last = (json_of(out) or {}).get('last') or 0
            if last > 0:
                self.quotes[t] = last
            if ''.join(self.vars['ticker'].get().split()).upper() != t:
                return
            self.last.config(text=f"{last:.2f}" if last > 0 else '--')
            if last > 0 and not self.vars['limit'].get():
                self.vars['limit'].set(f"{last:.2f}")
            self.fill()
        self.runner(manual_argv('quote', t), done)

    def quote_only(self, t):
        self.quotes[t] = 0

        def done(_rc, out, _err):
            last = (json_of(out) or {}).get('last') or 0
            if last > 0:
                self.quotes[t] = last
                self.fill()
        self.runner(manual_argv('quote', t), done)

    def run(self, args, what):
        self.say(f"{what} ...")

        def done(rc, out, err):
            text = (out or err).strip()
            if rc != 0:
                messagebox.showerror('Not done', f"{what}: {text}", parent=self.root)
            self.say(f"{what}: {'done' if rc == 0 else 'refused'}. {text[:200]}")
            self.refresh()
        self.runner(manual_argv(*args), done)

    # ---- the ticket ----
    def buying(self) -> bool:
        return self.side.get() == 'Buy'

    def on_side(self):
        self.order_btn.config(text=self.side.get())
        for k in ('shares', 'limit', 'stop', 'targets', 'days'):
            self.inputs[k].state(['!disabled'] if self.buying() else ['disabled'])
        self.update_estimate()

    def update_estimate(self):
        if not self.buying():
            self.estimate.config(text="Sell: every share of the symbol's open manual ticket, at market")
            return
        try:
            shares = int(self.shares.get())
        except (ValueError, tk.TclError):
            shares = 0
        self.estimate.config(text=estimate(shares, self.vars['limit'].get(), self.vars['stop'].get(),
                                           self.vars['targets'].get()))

    def order(self):
        m, c = self.model.get(), self.core.get()
        t = ''.join(self.vars['ticker'].get().split()).upper()
        if not c or not t:
            messagebox.showwarning('Order', 'Pick a core and enter a symbol', parent=self.root)
            return
        if not self.buying():
            self.sell(t)
            return
        try:
            args, desc = buy_order(m, c, t, int(self.shares.get()), self.vars['limit'].get(), self.vars['stop'].get(),
                                   self.vars['targets'].get(), int(self.days.get()))
        except (ValueError, tk.TclError) as error:
            messagebox.showwarning('Order', str(error), parent=self.root)
            return
        if messagebox.askokcancel('Confirm the buy', desc, parent=self.root):
            self.run(args, f"buy {t}")

    def sell(self, t):
        m, c = self.model.get(), self.core.get()
        if messagebox.askokcancel('Confirm the sell', f"Sell every share of {t} ({m} {c}) at market on the trader's "
                                  f"next pass?", parent=self.root):
            self.run(['sell', m, c, t], f"sell {t}")

    def sell_selected(self):
        sel = self.positions.selection()
        if not sel:
            messagebox.showwarning('Sell', 'Select a position first', parent=self.root)
            return
        row = self.positions.item(sel[0], 'values')
        if row[6] != 'manual':
            messagebox.showwarning('Sell', "That position is the model's plan: only your manual positions sell here",
                                   parent=self.root)
            return
        self.sell(row[0])

    def cancel_selected(self):
        sel = self.tickets.selection()
        if not sel:
            messagebox.showwarning('Cancel', 'Select a ticket first', parent=self.root)
            return
        t = self.tickets.item(sel[0], 'values')[0]
        if messagebox.askokcancel('Cancel the ticket', f"Cancel the unfilled buy of {t}?", parent=self.root):
            self.run(['cancel', self.model.get(), self.core.get(), t], f"cancel {t}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_hold_manual_gui.sh', description='OSA TAM / FAM manual trades (Tk)')
    p.add_argument('--model', default='tam', choices=MODELS)
    p.add_argument('--core', default='')
    p.add_argument('--ticker', default='')
    a = p.parse_args(argv)
    HoldManualWindow(a.model, a.core, a.ticker).mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())

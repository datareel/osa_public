# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The safeguards between the trader and a real broker (12/10/2026; docs/safeguards.md). The Python twin of osa_prod's
cpp/osa_trader/live_switch.h: the same file, the same rules, the same log lines, so either side reads the other's.

- The switch, per broker and mode, in the data folder: $OSA_DATA/trading/live_switches.json
    live:  off (the default: nothing is sent to the live host, not even a read) | view (reads only) | on (orders)
    paper: on (the default) | off (no new order or replace; a cancel still goes)
  At every level a cancel still goes (review 12/10 PI2-1): after a halt OSA must still be able to cancel the working
  orders it placed while the switch was on (the trader's kill, `osa_trader.sh kill --mode live`); a new order never
  passes a switch that is not on.
  Turning a switch up (off -> view -> on) needs the typed confirm "LIVE <BROKER>" (paper: "PAPER <BROKER>");
  turning it down never does. Every change is a line in trading/live_switch_log.jsonl.
- halt(): every matching switch off at once, one save, one log line, no confirm. `osa_trader.sh halt` (live or all)
  then runs the live trader's kill: it cancels the working entries and trips the live kill switch (KILL_live), so
  resuming live after a halt takes `osa_trader.sh unkill --mode live` and then the switch's typed confirm.
- Gate / GatedBroker: every order to a real broker goes through admit(): the switch, then the throttles (per minute
  on every order: places, replaces, cancels, closes too; per day on opening orders), live tighter than paper. A
  risk-reducing order (a cancel, a stop replace, a place with no opening order: a protective stop, a closing sell) is
  counted but never refused by the throttle (review 12/10 PI2-2), and when the gate cannot lock or write its log it
  fails closed for every other order (PI2-5). Each answer is one line in trading/gate/<day>.jsonl: time, broker,
  mode, what, how many, the symbols and the answer. Never a key, an account number or a balance.

    python3 -m osa_sip.broker.live_switch status [--json] [--data DIR]
    python3 -m osa_sip.broker.live_switch set BROKER --mode live|paper --off|--view|--on [--confirm TEXT]
    python3 -m osa_sip.broker.live_switch halt [BROKER|all] [--mode live|paper|all] [--reason TEXT]
(the halt command here turns switches off only; automate/osa_trader.sh halt then runs the live kill)
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from .base import BrokerError

# The published throttle defaults (osa_prod's private build has its own production numbers; the twin keeps these)
PROD_LIMITS = False
# Open question 8.1, decided 12/10/2026: Option B = True (any core, AI included, may go live on the user's own account
# behind the same switch, typed confirm, limits, throttles and kill switch). Option A (an AI core trades virtual /
# paper only; the live gate refuses it) is this one line set False.
AI_CORES_MAY_TRADE_LIVE = True

FILE_NAME = 'live_switches.json'
LOG_NAME = 'live_switch_log.jsonl'
BROKERS = ('webull', 'alpaca', 'schwab', 'tradestation')
RANK = {'off': 0, 'view': 1, 'on': 2}


def default_limits(mode: str) -> tuple[int, int]:
    """(orders a minute, opening orders a day)"""
    if mode == 'live':
        return (20, 60) if PROD_LIMITS else (5, 20)
    return (60, 200) if PROD_LIMITS else (30, 150)


def path(trading) -> Path:
    return Path(trading) / FILE_NAME


def log_path(trading) -> Path:
    return Path(trading) / LOG_NAME


def _now_text(t: float | None = None) -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(t if t is not None else time.time()))


@contextmanager
def _lock(file: Path):
    file.parent.mkdir(parents=True, exist_ok=True)
    with open(str(file) + '.lock', 'a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def read_doc(trading) -> dict:
    try:
        doc = json.loads(path(trading).read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def write_doc(trading, doc: dict) -> None:
    Path(trading).mkdir(parents=True, exist_ok=True)
    tmp = Path(trading) / f'.{FILE_NAME}.{os.getpid()}.tmp'
    tmp.write_text(json.dumps(doc, indent=2) + '\n')
    os.replace(tmp, path(trading))


def _append(file: Path, row: dict) -> bool:
    """One JSON line appended; False when it could not be written whole (the gate then fails closed for every order
    that does not lower risk, PI2-5)."""
    line = (json.dumps(row, separators=(',', ':')) + '\n').encode()
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o644)
    except OSError:
        return False
    try:
        ok = os.write(fd, line) == len(line)
    except OSError:
        ok = False
    try:
        os.close(fd)
    except OSError:
        ok = False
    return ok


@contextmanager
def _try_lock(file: Path):
    """The gate log's lock: yields True when held, False when it could not be taken (the gate then fails closed for
    every order that does not lower risk, PI2-5)."""
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        handle = open(str(file) + '.lock', 'a')
    except OSError:
        yield False
        return
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def level(trading_or_doc, api: str, mode: str) -> str:
    if mode not in ('live', 'paper'):
        return 'on'
    doc = trading_or_doc if isinstance(trading_or_doc, dict) else read_doc(trading_or_doc)
    sw = doc.get('switches') if isinstance(doc.get('switches'), dict) else {}
    one = sw.get(api) if isinstance(sw.get(api), dict) else {}
    v = one.get(mode)
    if mode == 'live':
        return v if v in ('on', 'view') else 'off'
    return 'off' if v == 'off' else 'on'


def limits(doc: dict, mode: str) -> tuple[int, int]:
    per_min, per_day = default_limits(mode)
    own = ((doc.get('limits') or {}).get(mode) or {}) if isinstance(doc.get('limits'), dict) else {}
    pm, pd = own.get('max_orders_minute'), own.get('max_opening_orders_day')
    if isinstance(pm, int) and not isinstance(pm, bool) and pm > 0:
        per_min = pm
    if isinstance(pd, int) and not isinstance(pd, bool) and pd > 0:
        per_day = pd
    return per_min, per_day


def confirm_text(api: str, mode: str) -> str:
    return ('LIVE ' if mode == 'live' else 'PAPER ') + api.upper()


def enable_hint(api: str, mode: str, to: str) -> str:
    return f'automate/osa_trader.sh switch {api} --mode {mode} --{to} --confirm "{confirm_text(api, mode)}"'


def set_switch(trading, api: str, mode: str, to: str, confirm: str = '', by: str = 'cli', reason: str = '') -> str:
    """Set one switch: '' when done, else why refused (nothing changed)."""
    if api not in BROKERS:
        return f"unknown broker {api!r} ({', '.join(BROKERS)})"
    if mode not in ('live', 'paper'):
        return f'a switch is live or paper (asked for {mode!r})'
    if to not in ('off', 'on') and not (to == 'view' and mode == 'live'):
        return 'a live switch is off, view or on' if mode == 'live' else 'a paper switch is off or on'
    with _lock(path(trading)):
        doc = read_doc(trading)
        was = level(doc, api, mode)
        if RANK[to] > RANK[was] and confirm != confirm_text(api, mode):
            return (f'turning {api} {mode} {to} needs the typed confirm: --confirm "{confirm_text(api, mode)}"'
                    + (' (real money: losses are real and the broker may not undo a fill)' if mode == 'live' else ''))
        doc.setdefault('switches', {}).setdefault(api, {})[mode] = to
        doc['updated'] = _now_text()
        write_doc(trading, doc)
        _append(log_path(trading), {'time': _now_text(), 'action': 'set', 'api': api, 'mode': mode, 'from': was,
                                    'to': to, 'by': by, 'reason': reason})
    return ''


def halt(trading, api: str = 'all', mode: str = 'live', by: str = 'cli', reason: str = 'halt (by hand)') -> list:
    """Every matching switch off, no confirm, one save, one log line: [[api, mode, was], ...] turned off."""
    if api != 'all' and api not in BROKERS:
        raise ValueError(f'unknown broker {api!r}')
    if mode not in ('live', 'paper', 'all'):
        raise ValueError('halt --mode is live, paper or all')
    changed = []
    with _lock(path(trading)):
        doc = read_doc(trading)
        if not isinstance(doc.get('switches'), dict):
            doc['switches'] = {}
        for b in BROKERS:
            if api not in ('all', b):
                continue
            for m in ('live', 'paper'):
                if mode not in ('all', m):
                    continue
                was = level(doc, b, m)
                doc['switches'].setdefault(b, {})[m] = 'off'
                if was != 'off':
                    changed.append([b, m, was])
        doc['updated'] = _now_text()
        doc['halted'] = {'time': _now_text(), 'by': by, 'reason': reason}
        write_doc(trading, doc)
        _append(log_path(trading), {'time': _now_text(), 'action': 'halt', 'api': api, 'mode': mode,
                                    'changed': changed, 'by': by, 'reason': reason})
    return changed


def status(trading) -> dict:
    doc = read_doc(trading)
    out = {'switches': {b: {'live': level(doc, b, 'live'), 'paper': level(doc, b, 'paper')} for b in BROKERS},
           'limits': {}, 'file': str(path(trading))}
    for m in ('live', 'paper'):
        (pm, pd), (dm, dd) = limits(doc, m), default_limits(m)
        out['limits'][m] = {'max_orders_minute': pm, 'max_opening_orders_day': pd,
                            'looser_than_default': pm > dm or pd > dd}
    if 'halted' in doc:
        out['halted'] = doc['halted']
    return out


def opening(order: dict) -> bool:
    """The caller's own mark (osa_open), else a short sale, or a buy that is not a stop."""
    mark = order.get('osa_open')
    if isinstance(mark, bool):
        return mark
    side, kind = str(order.get('side') or '').upper(), str(order.get('order_type') or '').upper()
    if side in ('SHORT', 'SELL_SHORT'):
        return True
    return side == 'BUY' and 'STOP' not in kind


class GateRefused(BrokerError):
    def __init__(self, message: str):
        super().__init__(message, 400, 'OSA_GATE_REFUSED')


class Gate:
    """The switch, then the throttles; shared by every process through trading/gate/<day>.jsonl under its lock."""

    def __init__(self, trading, api: str, mode: str, clock=None):
        self.trading, self.api, self.mode, self.clock = Path(trading), api, mode, clock or time.time

    def admit(self, what: str, n: int, opens: int, symbols=(), reduces: bool = False) -> str:
        """'' when the orders may be sent (and are counted), else why not (logged, nothing counted). reduces: every
        order of the call only lowers risk (a cancel, a stop replace, a place with no opening order): counted, never
        refused by a throttle, and the lock / log failing does not stop it. A cancel passes the switch at every level
        (PI2-1); any other order needs live on (paper: on)."""
        if self.mode not in ('live', 'paper'):
            return ''
        if what == 'cancel':
            reduces = True
        if opens > 0:
            reduces = False
        doc = read_doc(self.trading)
        lvl = level(doc, self.api, self.mode)
        why = ''
        if self.mode == 'live' and lvl == 'off' and what != 'cancel':
            why = (f'the live switch of {self.api} is off: no order is sent, only cancels '
                   f'({enable_hint(self.api, "live", "on")})')
        elif self.mode == 'live' and lvl == 'view' and what != 'cancel':
            why = (f'the live switch of {self.api} is view only: no order is sent, only cancels '
                   f'({enable_hint(self.api, "live", "on")})')
        elif self.mode == 'paper' and lvl == 'off' and what != 'cancel':
            why = f'the paper switch of {self.api} is off (halted): no new order ({enable_hint(self.api, "paper", "on")})'
        now = self.clock()
        file = self.trading / 'gate' / (time.strftime('%Y-%m-%d', time.localtime(now)) + '.jsonl')
        with _try_lock(file) as locked:
            if not why and not locked and not reduces:      # fail closed: no count can be trusted without the lock
                why = f'the gate cannot lock {file}.lock: no opening order is sent (risk-reducing orders still go)'
            if not why and not reduces:
                per_min, per_day = limits(doc, self.mode)
                min_used = day_opens = 0
                try:
                    lines = file.read_text().splitlines()
                except OSError:
                    lines = []
                for line in lines:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(r, dict) or (r.get('api'), r.get('mode'), r.get('answer')) != (self.api, self.mode, 'sent'):
                        continue
                    t = r.get('t')
                    if isinstance(t, (int, float)) and now - 60 < t <= now + 1:
                        min_used += int(r.get('orders') or 0)
                    day_opens += int(r.get('opens') or 0)
                if per_min > 0 and min_used + n > per_min:
                    why = (f'throttle: {min_used} orders in the last 60 s, {n} more would pass the {self.mode} limit of '
                           f'{per_min} a minute (every order counts, closes too; risk-reducing orders are never refused)')
                elif opens > 0 and per_day > 0 and day_opens + opens > per_day:
                    why = (f'throttle: {day_opens} opening orders today, {opens} more would pass the {self.mode} limit '
                           f'of {per_day} a day')
            logged = _append(file, {'time': _now_text(now), 't': round(now, 3), 'api': self.api, 'mode': self.mode,
                                    'what': what, 'orders': n, 'opens': opens, 'reduces': reduces,
                                    'symbols': list(symbols), 'answer': 'sent' if not why else 'refused: ' + why})
            # fail closed (PI2-5): an order the gate could not count is not sent, unless it only lowers risk
            if not why and not logged and not reduces:
                why = f'the gate cannot write {file}: no opening order is sent (risk-reducing orders still go)'
        return why


class GatedBroker:
    """A real broker behind the gate: reads pass while the switch allows them, orders go through Gate.admit.

    kill_path: the broker of `osa_trader kill` (review 12/10 PI2-1): made at any live switch level so OSA can still
    cancel its own working orders after a halt; reads pass at every level, cancels pass the switch, a new order still
    needs live on (so a kill never opens anything, and its --flatten sells only while live is on)."""

    LOCAL = {'set_priority', 'invalidate_cache', 'mode', 'read_only', 'creds'}

    def __init__(self, broker, trading, api: str, mode: str, clock=None, kill_path: bool = False):
        self._b, self._trading, self._api, self._mode = broker, Path(trading), api, mode
        self._gate = Gate(trading, api, mode, clock)
        self._kill_path = bool(kill_path)
        self._closing = {}          # client order id -> placed as a closing order (this process)

    def _refusal(self, why: str) -> str:
        return (why + ' (the kill cancels working orders at every switch level; a flatten sells only while the live '
                'switch is on)') if self._kill_path else why

    def _read_ok(self):
        if self._kill_path:
            return
        if self._mode == 'live' and level(self._trading, self._api, 'live') == 'off':
            raise GateRefused(f'the live switch of {self._api} is off: nothing is sent, not even a read '
                              f'({enable_hint(self._api, "live", "view")})')

    def __getattr__(self, name):
        attr = getattr(self._b, name)
        if callable(attr) and name not in self.LOCAL and not name.startswith('_'):
            def call(*a, **kw):
                self._read_ok()
                return attr(*a, **kw)
            return call
        return attr

    def __setattr__(self, name, value):       # broker.priority = ... reaches the real broker
        if name.startswith('_'):
            object.__setattr__(self, name, value)
        else:
            setattr(self._b, name, value)

    @staticmethod
    def _clean(orders):
        return [{k: v for k, v in o.items() if k != 'osa_open'} if isinstance(o, dict) else o for o in orders]

    def preview(self, orders, combo_id=None):
        self._read_ok()
        return self._b.preview(self._clean(orders), combo_id)

    def place(self, orders, combo_id=None):
        orders = list(orders)
        opens = sum(1 for o in orders if opening(o))
        # a place with no opening order (a protective stop, a target, a closing sell) only lowers risk (PI2-2)
        why = self._gate.admit('place', len(orders), opens, [o.get('symbol') or o.get('ticker') for o in orders],
                               reduces=bool(orders) and opens == 0)
        if why:
            raise GateRefused(self._refusal(why))
        res = self._b.place(self._clean(orders), combo_id)
        for o in orders:
            cid = o.get('client_order_id') if isinstance(o, dict) else None
            if isinstance(cid, str):
                self._closing[cid] = not opening(o)
        return res

    def replace(self, client_order_id, quantity=None, limit_price=None, stop_price=None):
        # a replace lowers risk when it moves a stop (a protective stop raised) or changes an order this broker placed
        # as a closing one; a replace of an entry (a limit chase) is throttled like an opening order
        reduces = stop_price is not None or self._closing.get(client_order_id, False)
        why = self._gate.admit('replace', 1, 0, reduces=reduces)
        if why:
            raise GateRefused(self._refusal(why))
        return self._b.replace(client_order_id, quantity=quantity, limit_price=limit_price, stop_price=stop_price)

    def cancel(self, client_order_id):
        why = self._gate.admit('cancel', 1, 0)
        if why:
            raise GateRefused(self._refusal(why))
        return self._b.cancel(client_order_id)


class ProcessEnv(dict):
    """A copy of this process's real environment (the trader's --data-dir run): the live switch "off" refusal
    applies to it as to os.environ itself; only an env a caller made up (the tests) is exempt."""


def real_env(env) -> bool:
    """True when env is (or was copied from) the real process environment, so a real broker host would be reached."""
    return env is None or env is os.environ or isinstance(env, ProcessEnv)


def open_refusal(trading, api: str, mode: str) -> tuple[str, bool]:
    """Before a real broker is made: (why it may not be made at all, read_only forced)."""
    if mode != 'live':
        return '', False
    lvl = level(trading, api, 'live')
    if lvl == 'off':
        return (f'the live switch of {api} is off: nothing is sent to the live host, not even a read '
                f'({enable_hint(api, "live", "view")} for reads, --on for orders)'), True
    return '', lvl == 'view'


def _data_dir(arg: str | None) -> Path:
    """--data, else an explicit OSA_DATA, else DEV's root (this is the DEV repo: never production's ~/osa_data by
    default; follow-up review P6)."""
    return Path(arg or os.environ.get('OSA_DATA') or os.environ.get('OSA_DEV_DATA')
                or Path.home() / 'osa_public_data')


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='live_switch', description='the live / paper switches and the halt')
    p.add_argument('command', choices=('status', 'set', 'halt'))
    p.add_argument('broker', nargs='?')
    p.add_argument('--mode')
    p.add_argument('--confirm', default='')
    p.add_argument('--reason', default='')
    p.add_argument('--by', default='cli')
    p.add_argument('--data')
    p.add_argument('--json', action='store_true')
    g = p.add_mutually_exclusive_group()
    for lv in ('off', 'view', 'on'):
        g.add_argument('--' + lv, dest='to', action='store_const', const=lv)
    a = p.parse_args(argv)
    trading = _data_dir(a.data) / 'trading'
    if a.command == 'status':
        st = status(trading)
        if a.json:
            print(json.dumps(st))
        else:
            print(f'switches ({st["file"]}):')
            for b, s in st['switches'].items():
                print(f'  {b:<13} live {s["live"]:<5} paper {s["paper"]}')
            for m, lim in st['limits'].items():
                print(f'  throttle {m:<5} {lim["max_orders_minute"]} orders a minute (every order), '
                      f'{lim["max_opening_orders_day"]} opening orders a day'
                      + ('   WARNING: looser than the shipped default' if lim['looser_than_default'] else ''))
        return 0
    if a.command == 'halt':
        reason = a.reason or 'halt (by hand)'
        changed = halt(trading, a.broker or 'all', a.mode or 'live', a.by, reason)
        cores = _data_dir(a.data) / 'cores'      # every core root too (each keeps its own switches)
        n_cores = 0
        if cores.is_dir():
            for c in sorted(cores.iterdir()):
                if (c / 'trading').is_dir():
                    n_cores += 1
                    changed += [[c.name + ':' + r[0], r[1], r[2]] for r in
                                halt(c / 'trading', a.broker or 'all', a.mode or 'live', a.by, reason + ' (with the main root)')]
        print(f'HALTED: every {"live and paper" if a.mode == "all" else (a.mode or "live")} switch of '
              f'{"every broker" if (a.broker or "all") == "all" else a.broker} is off ({path(trading)})')
        for b, m, was in changed:
            print(f'  off  {b} {m} (was {was})')
        if not changed:
            print('  (every one was already off)')
        if n_cores:
            print(f'  and the same switches of {n_cores} core roots under {cores}')
        mode = a.mode or 'live'
        print('No new order is sent from now on.')
        if mode != 'paper':     # 12/11 decision D1: the halt says what the kill does and how to resume
            print("Working live orders at the broker are cancelled by the live trader's kill (osa_trader.sh halt runs it\n"
                  "next; by hand: osa_trader.sh kill --mode live; a cancel passes every switch level). The kill also\n"
                  "trips the live kill switch (trading/KILL_live).\n"
                  "To resume live: osa_trader.sh unkill --mode live, then the switch with its typed confirm:\n"
                  '  osa_trader.sh switch BROKER --mode live --on --confirm "LIVE BROKER"')
        if mode != 'live':
            print('To resume paper: osa_trader.sh switch BROKER --mode paper --on --confirm "PAPER BROKER"')
        return 0
    if not a.broker or not a.mode or not a.to:
        p.error('set BROKER needs --mode live|paper and --off, --view or --on')
    if a.mode == 'live' and a.to != 'off':
        print('WARNING: live means real money: losses are real and the broker may not undo a fill. Keep the limits '
              'and the kill switch in place; you answer for every order this program sends.')
    was = level(trading, a.broker, a.mode) if a.broker in BROKERS else ''
    why = set_switch(trading, a.broker, a.mode, a.to, a.confirm, a.by, a.reason or 'switch (by hand)')
    if why:
        print('REFUSED: ' + why)
        return 3
    print(f'{a.broker} {a.mode}: {was} -> {a.to}')
    return 0


if __name__ == '__main__':
    sys.exit(main())

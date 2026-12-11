# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Human bias and human error correction: what the owner tells the SIP trader while watching it trade.

The monitor's control panel (cpp/osa_trader_flow) writes these files; the trader reads them in every
cycle and fast pass, so a change acts within about 30 seconds while something is held or working, else
at the next 5 minute cycle.

  trading/<api>/<mode>/human/controls.json      standing controls for one day (ignored on other days)
    {"day": "2026-10-29",
     "pause_entries": {"all": false, "pre": false, "regular": false, "post": false, "reason": "..."},
     "tickers": {"IOVA": {"block": true, "size_factor": 0.5, "buy_offset_pct": -0.5, "reason": "..."}}}
  trading/<api>/<mode>/human/commands/<id>.json one-shot commands, done once (by id)
    {"id": "...", "ticker": "IOVA", "action": "cancel_buys" | "sell_now", "reason": "...", "time": "..."}

What each one does:
  pause_entries    no new entries (all sessions, or one: pre / regular / post); working buys, held
                   positions and exits are left alone (cancel the buys with cancel_buys or the kill switch)
  block            the ticker gets no new entry today (refused with the reason "human: ...")
  size_factor      new entries in the ticker sized smaller: 0.1 to 1 (never larger: the hard limits stay)
  buy_offset_pct   new entry buys priced this % lower (negative) or closer to the market (up to +1 %)
  cancel_buys      cancel the ticker's working entry orders now (it is not entered again today)
  sell_now         cancel the ticker's orders and sell what the trader holds with a marketable limit
                   (the watched stop's order), kept marketable until it fills
  cancel_order     cancel one working entry buy ("order": its client order id)
  reprice_buy      move one working entry buy's limit lower ("order", "price"; never higher)
  raise_stop       raise a held position's stop ("price": above the current stop, under the last price;
                   never lower): the resting stop orders are replaced, the watched stop moves with it

Nothing here can buy, raise a size or loosen a limit. Every change and every command is a ledger line
('human_controls', 'human'), so the replay, the report and the regressions see what the owner did.
A missing or other-day controls file means no human controls; an unreadable (torn) one keeps the last
good controls of the day (the ledger's last human_controls line), so a block or pause never lifts by
accident. A command older than COMMAND_MAX_AGE_MIN minutes, or from another day, is never done: it is
recorded as expired and archived (after a failover the standby must not replay a sell from before it).
"""

from __future__ import annotations

import datetime
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger('osa_sip.broker')

SESSIONS = ('pre', 'regular', 'post')
ACTIONS = ('cancel_buys', 'sell_now', 'cancel_order', 'reprice_buy', 'raise_stop')
COMMAND_MAX_AGE_MIN = 15
SIZE_RANGE = (0.1, 1.0)
OFFSET_RANGE = (-5.0, 1.0)


def human_dir(mode_dir: Path) -> Path:
    return Path(mode_dir) / 'human'


def _num(value, lo: float, hi: float, default: float | None) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v:                  # NaN
        return default
    return min(max(v, lo), hi)


@dataclass
class TickerControl:
    block: bool = False
    size_factor: float = 1.0
    buy_offset_pct: float = 0.0
    reason: str = ''

    def record(self) -> dict:
        return {'block': self.block, 'size_factor': self.size_factor, 'buy_offset_pct': self.buy_offset_pct,
                'reason': self.reason}


@dataclass
class HumanControls:
    day: str = ''
    pause: dict = field(default_factory=dict)          # 'all' / session -> True
    pause_reason: str = ''
    tickers: dict = field(default_factory=dict)        # ticker -> TickerControl
    source: str = 'none'

    @classmethod
    def from_summary(cls, summary: dict, day: datetime.date, source: str) -> 'HumanControls':
        """Controls from a ledger human_controls line (summary())."""
        c = cls(day=str(day), source=source)
        c.pause = {k: True for k in (summary or {}).get('pause_entries') or [] if k in ('all',) + SESSIONS}
        c.pause_reason = str((summary or {}).get('pause_reason') or '')
        for ticker, t in ((summary or {}).get('tickers') or {}).items():
            if isinstance(t, dict):
                c.tickers[ticker] = TickerControl(block=t.get('block') is True,
                                                  size_factor=_num(t.get('size_factor', 1), *SIZE_RANGE, 1.0),
                                                  buy_offset_pct=_num(t.get('buy_offset_pct', 0), *OFFSET_RANGE, 0.0),
                                                  reason=str(t.get('reason') or ''))
        return c

    @classmethod
    def load(cls, mode_dir: Path, day: datetime.date) -> 'HumanControls':
        path = human_dir(mode_dir) / 'controls.json'
        if not path.exists():
            return cls()
        try:
            doc = json.loads(path.read_text())
        except (OSError, ValueError) as error:
            log.warning("human controls %s unreadable (%s)", path, error)
            return cls(source=f'unreadable ({error})')
        if not isinstance(doc, dict):
            return cls(source='unreadable (not an object)')
        if str(doc.get('day', ''))[:10] != str(day):
            return cls(source=f"for {doc.get('day')}, not today")
        c = cls(day=str(day), source=str(path))
        pause = doc.get('pause_entries') or {}
        if isinstance(pause, dict):
            c.pause = {k: True for k in ('all',) + SESSIONS if pause.get(k) is True}
            c.pause_reason = str(pause.get('reason') or '')
        for ticker, t in (doc.get('tickers') or {}).items():
            if not isinstance(t, dict):
                continue
            tc = TickerControl(block=t.get('block') is True,
                               size_factor=_num(t.get('size_factor', 1), *SIZE_RANGE, 1.0),
                               buy_offset_pct=_num(t.get('buy_offset_pct', 0), *OFFSET_RANGE, 0.0),
                               reason=str(t.get('reason') or ''))
            if tc.block or tc.size_factor < 1 or tc.buy_offset_pct:
                c.tickers[str(ticker).strip().upper()] = tc
        return c

    def paused(self, phase: str | None) -> str:
        """Why new entries are paused now, or ''."""
        if self.pause.get('all') or (phase and self.pause.get(phase)):
            which = 'all sessions' if self.pause.get('all') else f"the {phase} session"
            return f"human: entries paused ({which})" + (f": {self.pause_reason}" if self.pause_reason else '')
        return ''

    def blocked(self, ticker: str) -> str:
        t = self.tickers.get(ticker)
        if t and t.block:
            return "human: blocked" + (f" ({t.reason})" if t.reason else '')
        return ''

    def size(self, ticker: str) -> float:
        t = self.tickers.get(ticker)
        return t.size_factor if t else 1.0

    def buy_price(self, ticker: str, price: float | None) -> float | None:
        t = self.tickers.get(ticker)
        if price is None or not t or not t.buy_offset_pct:
            return price
        new = price * (1 + t.buy_offset_pct / 100)
        return round(new, 4) if new < 1 else round(new, 2)

    def summary(self) -> dict:
        return {'pause_entries': sorted(self.pause), 'pause_reason': self.pause_reason,
                'tickers': {k: v.record() for k, v in sorted(self.tickers.items())}}

    def active(self) -> bool:
        return bool(self.pause or self.tickers)


@dataclass
class Command:
    id: str
    ticker: str
    action: str
    reason: str = ''
    time: str = ''
    path: Path | None = None
    order: str = ''                 # cancel_order / reprice_buy: the client order id
    price: float | None = None      # reprice_buy / raise_stop

    def expired(self, now: datetime.datetime, started: bool = False) -> str:
        """Why the command must not run now ('' when it may): too old, another day or no time. A command
        already started (a sell still selling) is finished whatever its age."""
        if started:
            return ''
        try:
            t = datetime.datetime.fromisoformat(self.time)
        except ValueError:
            return 'no time'
        if t.tzinfo is not None:            # a writer in another zone: compare in US Eastern, as the trader runs
            from zoneinfo import ZoneInfo
            t = t.astimezone(ZoneInfo('America/New_York')).replace(tzinfo=None)
        if t.date() != now.date():
            return f"from {t.date()}, not today"
        age = (now - t).total_seconds() / 60
        if age > COMMAND_MAX_AGE_MIN:
            return f"{age:.0f} min old (over {COMMAND_MAX_AGE_MIN})"
        return ''


def pending_commands(mode_dir: Path, done_ids: set) -> list[Command]:
    """The one-shot commands not yet in the ledger, oldest first. Bad files are logged and skipped."""
    folder = human_dir(mode_dir) / 'commands'
    out = []
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob('*.json')):
        try:
            d = json.loads(path.read_text())
        except (OSError, ValueError) as error:
            log.warning("human command %s unreadable: %s", path.name, error)
            continue
        if not isinstance(d, dict):
            # valid JSON that is not an object (a list, a number): moved to commands/rejected/ with a line, never read
            # again every cycle (PROD human.h 11/20; d.get on a list used to abort every cycle before manage_exits)
            try:
                (folder / 'rejected').mkdir(exist_ok=True)
                os.replace(path, folder / 'rejected' / path.name)
            except OSError as error:
                log.warning("human command %s: could not move to rejected/: %s", path.name, error)
            log.warning("human command %s is not a JSON object: moved to commands/rejected/", path.name)
            continue
        cid = str(d.get('id') or path.stem)
        action, ticker = str(d.get('action') or ''), str(d.get('ticker') or '').strip().upper()
        if cid in done_ids:
            continue
        if action not in ACTIONS or not ticker:
            log.warning("human command %s: unknown action %r or no ticker: skipped", path.name, action)
            continue
        out.append(Command(cid, ticker, action, str(d.get('reason') or ''), str(d.get('time') or ''), path,
                           order=str(d.get('order') or ''), price=_num(d.get('price'), 0.0, 1e9, None)))
    out.sort(key=lambda c: (c.time, c.id))
    return out


def archive(command: Command) -> None:
    """Move a done command file to commands/done/ (the ledger line is what counts; this keeps the folder short)."""
    if command.path is None or not command.path.exists():
        return
    done = command.path.parent / 'done'
    try:
        done.mkdir(exist_ok=True)
        os.replace(command.path, done / command.path.name)
    except OSError as error:
        log.warning("human command %s: could not move to done/: %s", command.path.name, error)

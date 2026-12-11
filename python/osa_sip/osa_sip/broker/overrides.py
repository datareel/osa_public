# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Per-ticker manual overrides of the pre-buy rules (design rule 11/02: "The rules need to be flexible"), each with an expiry:

  allow   the ticker's buys skip step 2 (the 4-chart grid / the pre-buy score) and the rules folded into the score;
          step 1's hard flags, the risk limits, cash, kill switches and broker rules still apply
  block   no new entry in the ticker (refused 'override block: ...')
  hold    hold past an exit rule (recorded for the exit-style follow-up; no exit behaviour yet)

  trading/<api>/<mode>/human/overrides.json   {"WETO": {"action": "block", "until": "2026-11-02T16:00:00",
                                                         "reason": "...", "actor": "personal", "set": "..."}}

Set from the CLI (the cockpit reads / writes the same file):
  python3 -m osa_sip.broker.overrides [--data D] [--mode paper] set WETO block --minutes 120 --reason "no news"
  python3 -m osa_sip.broker.overrides list | clear WETO
Every set / clear is appended to $OSA_DATA/news/learn_cases/overrides.jsonl as a labelled learning case; the trader
writes an 'override' ledger line (actor, action, until) the first time it acts on one. Expired entries are ignored.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
from pathlib import Path

ACTIONS = ('allow', 'block', 'hold')


def path(mode_dir) -> Path:
    return Path(mode_dir) / 'human' / 'overrides.json'


def _now() -> datetime.datetime:
    return datetime.datetime.now().replace(microsecond=0)


def load(mode_dir, now: datetime.datetime | None = None) -> dict:
    """{TICKER: {'action', 'until', 'reason', 'actor', 'set'}} still in force at `now` (naive Eastern); {} on any
    problem (an override never blocks by accident on a torn file: block falls back to none)."""
    now = (now or _now()).replace(tzinfo=None)
    try:
        doc = json.loads(path(mode_dir).read_text())
    except (OSError, ValueError):
        return {}
    out = {}
    for t, o in (doc.items() if isinstance(doc, dict) else ()):
        try:
            until = datetime.datetime.fromisoformat(str(o.get('until'))).replace(tzinfo=None)
        except (TypeError, ValueError, AttributeError):
            continue
        if o.get('action') in ACTIONS and until > now:
            out[str(t).upper()] = dict(o)
    return out


def _write(mode_dir, doc: dict) -> None:
    p = path(mode_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + '.tmp')
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + '\n')
    os.replace(tmp, p)


def learn(data_dir, case: dict) -> None:
    p = Path(data_dir) / 'news' / 'learn_cases' / 'overrides.jsonl'
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, 'a', encoding='utf-8') as fh:
        fh.write(json.dumps(case, separators=(',', ':')) + '\n')


def set_override(data_dir, mode_dir, ticker: str, action: str, minutes: float, reason: str = '', actor: str = 'personal',
                 now: datetime.datetime | None = None) -> dict:
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {', '.join(ACTIONS)}")
    if not 0 < float(minutes) <= 7 * 24 * 60:
        raise ValueError('minutes must be over 0 and at most a week')
    now = (now or _now()).replace(tzinfo=None)
    t = str(ticker).strip().upper()
    o = {'action': action, 'until': (now + datetime.timedelta(minutes=float(minutes))).isoformat(), 'reason': reason,
         'actor': actor, 'set': now.isoformat()}
    try:
        doc = json.loads(path(mode_dir).read_text())
        doc = doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        doc = {}
    doc[t] = o
    _write(mode_dir, doc)
    learn(data_dir, {'type': 'override', 'label': action, 'ticker': t, **o, 'mode_dir': str(mode_dir)})
    return o


def clear(data_dir, mode_dir, ticker: str, actor: str = 'personal') -> bool:
    t = str(ticker).strip().upper()
    try:
        doc = json.loads(path(mode_dir).read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict) or t not in doc:
        return False
    old = doc.pop(t)
    _write(mode_dir, doc)
    learn(data_dir, {'type': 'override', 'label': 'clear', 'ticker': t, 'was': old, 'actor': actor,
                     'set': _now().isoformat(), 'mode_dir': str(mode_dir)})
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Per-ticker overrides of the pre-buy rules (allow / block / hold)')
    ap.add_argument('--data', default=os.environ.get('OSA_DATA') or str(Path.home() / 'osa_data'))
    ap.add_argument('--mode', default='paper')
    ap.add_argument('--api', default='webull')
    ap.add_argument('--actor', default='personal')
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('set')
    s.add_argument('ticker')
    s.add_argument('action', choices=ACTIONS)
    s.add_argument('--minutes', type=float, default=390)
    s.add_argument('--reason', default='')
    c = sub.add_parser('clear')
    c.add_argument('ticker')
    sub.add_parser('list')
    a = ap.parse_args(argv)
    from .settings import TradePaths
    mdir = TradePaths(Path(a.data), a.api).mode_dir(a.mode)
    if a.cmd == 'set':
        o = set_override(a.data, mdir, a.ticker, a.action, a.minutes, a.reason, a.actor)
        print(f"{a.ticker.upper()}: {o['action']} until {o['until']} ({path(mdir)})")
    elif a.cmd == 'clear':
        print('cleared' if clear(a.data, mdir, a.ticker, a.actor) else 'no override')
    else:
        for t, o in sorted(load(mdir).items()):
            print(f"{t}: {o['action']} until {o['until']} by {o.get('actor')} - {o.get('reason') or ''}")
    return 0


if __name__ == '__main__':
    sys.exit(main())

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The symbols the news manager watches, each with a tier (0 = most urgent) that sets how often the per-symbol
and batch APIs poll it (poll_sec x TIER_FACTOR[tier]):

  0  held / working   tickers in today's SIP trader ledgers (trading/<api>/<mode>/<day>.jsonl), and the
                      news hot list's symbols (hot.py)
  1  SIP lists        the three session top 10s, the blended day trade top 10, the long / short top 10
  2  SIP movers       the session movers / gainers lists (top 25 each)
  3  TAM / FAM        their top 10s and active plans, every profile watch list
  4  SIP candidates   every stock the last SIP run analyzed
  5  named by feeds   tickers market-wide feeds (SEC, wires, halts) named in the last day (added by the manager)

Read from the OSA output files only (standard library), again every watch_refresh_sec.
"""

from __future__ import annotations

import csv
import datetime
import glob
import json
import os
import re

from .items import SYMBOL_RE

TIER_NAMES = {0: 'held/working/hot', 1: 'SIP lists', 2: 'SIP movers', 3: 'TAM/FAM', 4: 'SIP candidates',
              5: 'named by feeds'}
TIER_FACTOR = {0: 1, 1: 1, 2: 1, 3: 2, 4: 3, 5: 4}
SESSION_LISTS = ['sip_daytrade_top10_pre.csv', 'sip_daytrade_top10_regular.csv', 'sip_daytrade_top10_post.csv',
                 'sip_daytrade_top10.csv', 'sip_top10.csv']
MOVERS = ['sip_movers_pre.csv', 'sip_movers_regular.csv', 'sip_movers_post.csv']


def _ok(symbol) -> str:
    s = str(symbol or '').strip().upper()
    return s if s and SYMBOL_RE.match(s) and not s.startswith('^') else ''


def csv_tickers(path: str, limit: int = 0) -> list:
    try:
        with open(path, newline='', encoding='utf-8') as handle:
            out = [_ok(r.get('Ticker') or r.get('Symbol')) for r in csv.DictReader(handle)]
    except (OSError, csv.Error, UnicodeDecodeError):
        return []
    out = [s for s in out if s]
    return out[:limit] if limit else out


def ledger_tickers(data: str, day: str) -> list:
    out = []
    for path in glob.glob(os.path.join(data, 'trading', '*', '*', f"{day}.jsonl")):
        try:
            with open(path, encoding='utf-8') as handle:
                for line in handle:
                    if '"ticker"' not in line:
                        continue
                    try:
                        s = _ok(json.loads(line).get('ticker'))
                    except ValueError:
                        continue
                    if s and s not in out:
                        out.append(s)
        except OSError:
            continue
    return out


def watchlist_tickers(path: str) -> list:
    out = []
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                line = line.split('#', 1)[0].strip()
                for tok in re.split(r'[\s,]+', line):
                    s = _ok(tok)
                    if s and s not in out:
                        out.append(s)
    except OSError:
        pass
    return out


def hold_tickers(data: str) -> list:
    out = []
    for key in ('tam', 'fam'):
        reports = os.path.join(data, 'screeners', key, 'reports')
        try:
            with open(os.path.join(reports, f"{key}_summary.json"), encoding='utf-8') as handle:
                out += [_ok(t) for t in json.load(handle).get('top10') or []]
        except (OSError, ValueError):
            pass
        try:
            with open(os.path.join(reports, f"{key}_plans.json"), encoding='utf-8') as handle:
                out += [_ok(t) for t in (json.load(handle).get('active') or {})]
        except (OSError, ValueError, AttributeError):
            pass
    for path in sorted(glob.glob(os.path.join(data, 'profiles', '*', 'watchlists', '*.txt'))):
        out += watchlist_tickers(path)
    return [s for s in dict.fromkeys(out) if s]


def build(data: str, now=None, named: dict | None = None, hot=()) -> dict:
    """{symbol: {'tier': n, 'sources': [...]}}; named = {symbol: unix time a market-wide feed named it};
    hot = the hot list's symbols."""
    now = now or datetime.datetime.now()
    sip = os.path.join(data, 'screeners', 'sip', 'reports')
    groups = [
        (0, 'trader', ledger_tickers(data, now.strftime('%Y-%m-%d'))),
        (0, 'news hot list', [_ok(s) for s in hot if _ok(s)]),
        (1, 'SIP lists', [s for f in SESSION_LISTS for s in csv_tickers(os.path.join(sip, f))]),
        (2, 'SIP movers', [s for f in MOVERS for s in csv_tickers(os.path.join(sip, f), 25)]),
        (3, 'TAM/FAM', hold_tickers(data)),
        (4, 'SIP candidates', csv_tickers(os.path.join(sip, 'sip_candidates.csv'))),
        (5, 'named by feeds', list(named or {})),
    ]
    out = {}
    for tier, source, symbols in groups:
        for s in symbols:
            rec = out.setdefault(s, {'tier': tier, 'sources': []})
            rec['tier'] = min(rec['tier'], tier)
            if source not in rec['sources']:
                rec['sources'].append(source)
    return out

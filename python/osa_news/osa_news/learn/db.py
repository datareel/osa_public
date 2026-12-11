# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The learning records' reader, all Python (the owner 11/20: "it stays all python for the DEV database code"):
query(...) returns the matching records as dicts from the learn job's JSONL, the master copy that production's
cpp/bin/osa_learn_ingest reads into its OODB, with the same filters (day, ticker, catalyst / miss reason / phrase /
type, session) and the database's rule: the first record of each day and key. No C++ program is called.
"""

from __future__ import annotations

import glob
import gzip
import json
import os

FILTERS = ('ticker', 'type', 'session', 'catalyst', 'reason', 'phrase', 'from', 'to')


def _match(r: dict, f: dict) -> bool:
    day = r.get('day') or ''
    if f.get('from') and day < f['from']:
        return False
    if f.get('to') and day > f['to']:
        return False
    for k, field in (('ticker', 'symbol'), ('type', 'type'), ('session', 'session')):
        if f.get(k) and r.get(field) != f[k]:
            return False
    if f.get('reason') and (r.get('reason') or '').lower() != f['reason'].lower():
        return False
    if f.get('catalyst'):
        cats = {str(x).lower() for x in [r.get('rule'), r.get('rating_rule'), r.get('catalyst')] +
                list(r.get('news_rules') or []) if x}
        if f['catalyst'].lower() not in cats:
            return False
    if f.get('phrase') and f['phrase'].lower() not in {str(p).lower() for p in r.get('phrases') or []}:
        return False
    return True


def _day_in(day: str, f: dict) -> bool:
    """A file named for a day (YYYY-MM-DD...) inside the from / to range (other names: always read)."""
    if len(day) != 10 or day[4] != '-' or day[7] != '-':
        return True
    return not (f.get('from') and day < f['from']) and not (f.get('to') and day > f['to'])


def scan(learn_dir, **f) -> list:
    """The records of the learn JSONL (and its .gz archive) that match, first record of each day and key, in file
    order."""
    files = sorted(glob.glob(os.path.join(learn_dir, 'archive', '**', '*.gz'), recursive=True)) + \
        sorted(glob.glob(os.path.join(learn_dir, 'runners', '*.jsonl'))) + \
        sorted(glob.glob(os.path.join(learn_dir, 'phrases', 'items', '*.jsonl')))
    files = [p for p in files if _day_in(os.path.basename(p)[:10], f)]     # a day's file: only that day's records
    seen, out = set(), []
    for path in files:
        opener = gzip.open if path.endswith('.gz') else open
        with opener(path, 'rt', encoding='utf-8') as handle:
            for line in handle:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                key = (r.get('day'), r.get('key')) if r.get('key') else line.strip()   # a key is unique in its day
                if key in seen:
                    continue
                seen.add(key)
                if _match(r, f):
                    out.append(r)
    return out


def query(learn_dir=None, var_dir=None, limit: int = 0, **f) -> list:
    """The matching records from the learn JSONL (scan). var_dir is accepted for the callers of the old C++ query and
    not used: the JSONL is the master copy."""
    learn = learn_dir or os.environ.get('OSA_LEARN_OUT') or os.path.join(os.path.expanduser('~/osa_data'), 'learn')
    rows = scan(learn, **f)
    return rows[:limit] if limit else rows

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
`osa_news.sh email-rules` (DEV twin of osa_prod cpp/osa_news_hot/news_ops.h cmd_email_rules, 12/02/2026): the email
API's rules compiled from Thunderbird's message filters (msgFilterRules.dat of the Gmail account).

Each enabled filter that moves mail to a folder of that account gives a rule {name, mailbox, senders} (senders: its
"from" / "all addresses" / "sender" values, and "list-id:<value>" for a List-Id test). A filter's subject / body tests
are not senders and are noted as skipped. compile_rules() makes the rules; apply_rules() writes them into
news/email/api_settings.json: a rule of the same name keeps its own fields (format, kind, publisher, symbols ...) and
takes the filter's mailbox and senders, a new name is added.

DEV: that settings file is the one prod's news manager reads (shared $OSA_DATA), so `--apply` writes it only when DEV
owns the mailbox (apis/email_imap.py dev_owns_mailbox); the dry run (print the rules) always works.

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse

_TERM = re.compile(r'\(("[^"]*"|[^,]+),([^,]+),((?:[^()]|\([^()]*\))*)\)')


def tb_unescape(v: str) -> str:
    out, i = [], 0
    while i < len(v):
        if v[i] == '\\' and i + 1 < len(v):
            i += 1
        out.append(v[i])
        i += 1
    return ''.join(out)


def default_filters_file(home: str | None = None) -> str:
    """The default Thunderbird profile's (profiles.ini) Gmail account filter file, '' when there is none."""
    home = home or os.path.expanduser('~')
    base = os.path.join(home, '.thunderbird')
    cur, rel, default = '', True, ''
    try:
        with open(os.path.join(base, 'profiles.ini'), encoding='utf-8', errors='replace') as handle:
            lines = handle.read().splitlines()
    except OSError:
        return ''
    for line in lines:
        if line.startswith('Path='):
            cur = line[5:]
        elif line.startswith('IsRelative='):
            rel = line[11:] == '1'
        elif line == 'Default=1' and cur:
            default = os.path.join(base, cur) if rel else cur
        elif line.startswith('Default=') and len(line) > 8 and line != 'Default=1' and not default:
            default = line[8:]
    if not default:
        return ''
    return os.path.join(default, 'ImapMail', 'imap.gmail.com', 'msgFilterRules.dat')


def read_filters(text: str) -> list:
    filters = []
    for line in text.splitlines():
        eq = line.find('=')
        if eq < 0 or len(line) < eq + 3 or line[eq + 1] != '"' or not line.endswith('"'):
            continue
        k, v = line[:eq], tb_unescape(line[eq + 2:-1])
        if k == 'name':
            filters.append({'name': v, 'enabled': '', 'action': '', 'value': '', 'condition': ''})
        elif not filters:
            continue
        elif k == 'enabled':
            filters[-1]['enabled'] = v
        elif k == 'action':
            filters[-1]['action'] = v
        elif k == 'actionValue':
            filters[-1]['value'] = v
        elif k == 'condition':
            filters[-1]['condition'] = v
    return filters


def compile_rules(text: str, only=()) -> tuple:
    """(rules, notes) from a msgFilterRules.dat text; only: the filter names to take (all when empty)."""
    only = {s.strip() for s in only if s.strip()}
    rules, notes = [], []
    for f in read_filters(text):
        if only and f['name'] not in only:
            continue
        if f['enabled'] != 'yes' or f['action'] != 'Move to folder':
            continue
        at = f['value'].find('@imap.gmail.com/')
        if at < 0:
            if only:
                notes.append(f"{f['name']}: not a folder of the Gmail account")
            continue
        mailbox = urllib.parse.unquote(f['value'][at + 16:])
        senders, skipped = [], []
        for g in _TERM.finditer(f['condition']):
            field, op, val = g.group(1), g.group(2), g.group(3)
            if len(field) > 1 and field[0] == '"':
                field = field[1:-1]
            lf = field.lower()
            if op not in ('contains', 'is'):
                skipped.append(f"{field} {op} {val}")
                continue
            if lf in ('from', 'all addresses', 'sender'):
                senders.append(val)
            elif lf == 'list-id':
                senders.append('list-id:' + val)
            else:
                skipped.append(f"{field} {op} {val}")
        if skipped:
            notes.append(f"{f['name']}: not senders, skipped: " + '; '.join(skipped))
        if not senders:
            continue
        if f['condition'].startswith('AND ') and len(senders) > 1:
            notes.append(f"{f['name']}: its tests are AND in Thunderbird, any one sender here")
        rules.append({'name': f['name'], 'mailbox': mailbox, 'senders': senders})
    return rules, notes


def apply_rules(rules: list, path: str) -> tuple:
    """Merge the rules into the settings file at path; (updated, added). ValueError when the file is not JSON
    (it is then not changed)."""
    doc = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8') as handle:
            try:
                doc = json.load(handle)
            except ValueError as error:
                raise ValueError(f"{path}: {error} (not changed)") from None
    if not isinstance(doc, dict):
        doc = {}
    if not isinstance(doc.get('rules'), list):
        doc['rules'] = []
    added = updated = 0
    for r in rules:
        found = False
        for old in doc['rules']:
            if isinstance(old, dict) and old.get('name') == r['name']:
                old['mailbox'] = r['mailbox']
                old['senders'] = r['senders']
                found = True
                updated += 1
        if not found:
            doc['rules'].append(r)
            added += 1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, 'w', encoding='utf-8') as handle:
        handle.write(json.dumps(doc, indent=2, ensure_ascii=False) + '\n')
    os.replace(tmp, path)
    return updated, added

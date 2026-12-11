# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""What the learning job reads from $OSA_DATA (read-only): the news store, the hot list events, the facts and the
calibration, the SIP list archives and the trading ledgers."""

from __future__ import annotations

import csv
import datetime
import glob
import gzip
import json
import os
import re

from .. import paths
from ..items import _et, parse_iso


def news_days(data: str) -> list:
    root = paths.store_root(data)
    days = set()
    for path in glob.glob(os.path.join(root, '????-??-??')):
        days.add(os.path.basename(path))
    for path in glob.glob(os.path.join(paths.archive_root(data), '????-??-??*')):
        days.add(os.path.basename(path)[:10])
    return sorted(days)


def _day_lines(data: str, day: str):
    path = os.path.join(paths.store_root(data), day, 'news.jsonl')
    if os.path.exists(path):
        with open(path, encoding='utf-8') as handle:
            yield from handle
        return
    for gz in glob.glob(os.path.join(paths.archive_root(data), f"{day}*.gz")):
        with gzip.open(gz, 'rt', encoding='utf-8') as handle:
            yield from handle


def load_news(data: str, first: str, last: str) -> list:
    """The store's items of the ET days first..last (by store day; an item once, by id), each with 'ts' (aware
    UTC published) and 'fetched_ts'."""
    out, seen = [], set()
    for day in news_days(data):
        if not first <= day <= last:
            continue
        for line in _day_lines(data, day):
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if item.get('id') in seen:
                continue
            ts = parse_iso(item.get('time'))
            if ts is None:
                continue
            seen.add(item.get('id'))
            item['ts'] = ts
            item['fetched_ts'] = parse_iso(item.get('fetched'))
            out.append(item)
    out.sort(key=lambda i: i['ts'])
    return out


def hot_events(data: str) -> list:
    path = os.path.join(paths.news_root(data), 'hot', 'events.jsonl')
    out = []
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def facts(data: str) -> dict:
    from ..facts import Facts
    return Facts(data).all()


def calibrated(data: str) -> dict:
    try:
        from ..calibrate import calibrated_conf
        return calibrated_conf(data)
    except Exception:       # noqa: BLE001 - no calibration yet
        return {}


STAMP = re.compile(r'^(sip_daytrade_top10(?:_pre|_regular|_post)?|sip_candidates|sip_universe|sip_top10)_(\d{8})_(\d{6})\.csv$')


class SipLists:
    """The archived SIP lists (screeners/sip/reports/archive/history): per ET day, [(epoch, list name, {ticker:
    rank})] in time order. List names: top10 / top10_pre / top10_regular / top10_post / candidates / universe."""

    def __init__(self, data: str):
        arch = os.path.join(data, 'screeners', 'sip', 'reports', 'archive')
        self.index = {}
        for root in (os.path.join(arch, 'history'), arch):       # older lists move to history/
            for name in (os.listdir(root) if os.path.isdir(root) else []):
                m = STAMP.match(name)
                if not m:
                    continue
                kind = m.group(1).replace('sip_daytrade_', '').replace('sip_', '')
                d = m.group(2)
                day = f"{d[:4]}-{d[4:6]}-{d[6:]}"
                local = datetime.datetime.strptime(d + m.group(3), '%Y%m%d%H%M%S').replace(tzinfo=_et())
                self.index.setdefault(day, []).append((int(local.timestamp()), kind, os.path.join(root, name)))
        for day in self.index:
            self.index[day] = sorted(set(self.index[day]))
        self._cache = {}

    def day(self, day: str) -> list:
        if day not in self._cache:
            out = []
            for t, kind, name in sorted(self.index.get(day, [])):
                ranks = {}
                try:
                    with open(name, newline='', encoding='utf-8') as handle:
                        for i, row in enumerate(csv.DictReader(handle)):
                            s = (row.get('Ticker') or '').strip().upper()
                            if s and s not in ranks:
                                r = row.get('DT_Rank') or ''
                                ranks[s] = int(float(r)) if r.strip() else i + 1
                except (OSError, csv.Error, ValueError):
                    continue
                out.append((t, kind, ranks))
            self._cache[day] = out
        return self._cache[day]

    def tickers(self, day: str) -> set:
        out = set()
        for _, _, ranks in self.day(day):
            out |= set(ranks)
        return out

    def first_listing(self, day: str, symbol: str, kinds=('top10', 'top10_pre', 'top10_regular', 'top10_post'),
                      before: int | None = None):
        """(epoch, kind, rank) of symbol's first listing on day in these lists (before an epoch), or None."""
        for t, kind, ranks in self.day(day):
            if before is not None and t > before:
                break
            if kind in kinds and symbol in ranks:
                return t, kind, ranks[symbol]
        return None


LEDGER_EVENTS = ('placed', 'status', 'refused', 'virtual_miss', 'flattened')


def ledgers(data: str, day: str) -> dict:
    """{ticker: [event, ...]} of the day's trading ledgers (trading/<api>/<mode>/<day>.jsonl and
    cores/<core>/trading/<api>/<mode>/<day>.jsonl), each event with 'ledger' (core/api/mode) and 'epoch'."""
    out = {}
    pats = [os.path.join(data, 'trading', '*', '*', f"{day}.jsonl"),
            os.path.join(data, 'cores', '*', 'trading', '*', '*', f"{day}.jsonl")]
    for pat in pats:
        for path in glob.glob(pat):
            rel = os.path.relpath(path, data).split(os.sep)
            ledger = '/'.join(['main'] + rel[1:3]) if rel[0] == 'trading' else '/'.join([rel[1]] + rel[3:5])
            try:
                handle = open(path, encoding='utf-8')
            except OSError:
                continue
            with handle:
                for line in handle:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get('event') not in LEDGER_EVENTS:
                        continue
                    if e.get('event') == 'status' and e.get('status') != 'FILLED':
                        continue
                    tk = e.get('ticker') or (e.get('intent') or {}).get('ticker')
                    if not tk:
                        continue
                    try:
                        local = datetime.datetime.fromisoformat(e['time'])
                        if local.tzinfo is None:
                            local = local.replace(tzinfo=_et())
                        e['epoch'] = int(local.timestamp())
                    except (KeyError, ValueError):
                        continue
                    e['ledger'] = ledger
                    out.setdefault(tk.upper(), []).append(e)
    return out

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The entry discipline replay (broker/entry_discipline.py): which of a day's paper entries R1 (ext_toxic) and R2 (the
VWAP discipline) would have refused, with each ticker's P&L. READ-ONLY: it reads day ledgers and 1 minute bars from
the paths given and writes nothing but its report to stdout (and --json when given).

    python -m osa_sip.broker.entry_discipline_replay --ledger DIR_OR_FILE [...] [--bars1m DIR] [--learn1m DIR]
                                                     [--settings FILE] [--json OUT]

--ledger    day ledgers (<day>.jsonl) or a folder of them
--bars1m    a bar_cache bars1m folder (<day>/<TICKER>.json), the trader's own cache
--learn1m   the learning cache's 1Min folder (<day>.json.gz: {'bars': {ticker: [[epoch, o, h, l, c, v, n, vw], ...]}})
            used when bars1m has no file for the ticker / day
--lists     the SIP list archive (reports/archive/history: sip_daytrade_top10[_<session>]_<stamp>.csv and
            sip_candidates_<stamp>.csv) for each entry's Market_Cap / News_Hot_Time
--settings  a trade settings JSON for the thresholds (default: the code defaults)

An entry is one round trip of the day (re-entries included) with the entry_levels line closest before its first buy
fill; its P&L is that round's (open shares at cost). Decision time = the entry_levels line's time; the rules see
only the 1 minute bars CLOSED by then (start + 1 min <= time) and the line's Buy_Start as the price (no fill price,
nothing later). The ledger names no list file: the list row is the ticker's in the newest archived list at or before
the entry (the session's list, then the blended list, then the candidates). Missing data never refuses: no list row ->
the market cap from the toxicity reasons ('market cap under $50M'), else unknown; no News_Hot_Time -> the volume spike
start; no bars -> the volume part and every VWAP rule allow ('no bars' / 'no vwap yet'); fewer than
entry_vwap_min_bars session bars -> the VWAP rules allow.
"""
from __future__ import annotations

import argparse
import datetime
import gzip
import json
import sys
from pathlib import Path

import pandas as pd

from . import entry_discipline as ed, risk
from .ledger import Ledger
from .settings import TradeSettings


def _ledgers(paths) -> list[Path]:
    out = []
    for p in map(Path, paths):
        out += sorted(p.glob('????-??-??.jsonl')) if p.is_dir() else [p]
    return out


class Bars:
    def __init__(self, bars1m: Path | None, learn1m: Path | None):
        self.bars1m, self.learn1m, self._learn = bars1m, learn1m, {}

    def _frame(self, rows) -> pd.DataFrame:
        df = pd.DataFrame(rows, columns=['t', 'Open', 'High', 'Low', 'Close', 'Volume'])
        df.index = pd.to_datetime(df.pop('t'), utc=True).dt.tz_convert('America/New_York').dt.tz_localize(None)
        return df.sort_index()

    def get(self, day: str, ticker: str) -> tuple[pd.DataFrame | None, str]:
        if self.bars1m:
            p = self.bars1m / day / f"{ticker.upper()}.json"
            if p.exists():
                rows = json.loads(p.read_text())
                return self._frame([(r['t'], r['o'], r['h'], r['l'], r['c'], r.get('v') or 0) for r in rows]), 'bars1m'
        if self.learn1m:
            if day not in self._learn:
                p = self.learn1m / f"{day}.json.gz"
                try:
                    with gzip.open(p, 'rt') as f:
                        self._learn[day] = json.load(f).get('bars') or {}
                except OSError:
                    self._learn[day] = {}
            rows = self._learn[day].get(ticker.upper())
            if rows:
                return self._frame([(pd.Timestamp(r[0], unit='s', tz='UTC'), *r[1:6]) for r in rows]), 'learn1m'
        return None, ''


RULES = ('ext_toxic', 'vwap_core', 'vwap_chase', 'vwap_no_reclaim')
LABEL = {'ext_toxic': 'R1 toxic', 'vwap_core': 'R2core', 'vwap_chase': 'vwap_chase', 'vwap_no_reclaim': 'no_reclaim'}


class Lists:
    """The archived SIP lists by stamp; row(day, ticker, time) -> (row, source) from the newest list at / before."""
    KINDS = ('sip_daytrade_top10_{phase}', 'sip_daytrade_top10', 'sip_candidates')

    def __init__(self, folder: Path | None):
        self.files, self._rows = {}, {}
        if folder:
            for p in Path(folder).glob('*.csv'):
                stem = p.stem
                kind, stamp = stem[:-16], stem[-15:]
                self.files.setdefault(kind, []).append((stamp, p))
            for v in self.files.values():
                v.sort()

    def _read(self, p: Path) -> dict:
        if p not in self._rows:
            import csv
            with open(p, newline='', encoding='utf-8') as f:
                self._rows[p] = {r.get('Ticker'): r for r in csv.DictReader(f)}
        return self._rows[p]

    def row(self, now: datetime.datetime, phase, ticker: str) -> tuple[dict, str]:
        stamp = now.strftime('%Y%m%d_%H%M%S')
        day = stamp[:8]
        for kind in (k.format(phase=phase or 'regular') for k in self.KINDS):
            for st, p in reversed(self.files.get(kind, [])):
                if st > stamp:
                    continue
                if st[:8] != day:
                    break
                r = self._read(p).get(ticker)
                if r:
                    return r, f"{kind}_{st}"
        return {}, ''


def rounds(records: list) -> list[dict]:
    """Each round trip of the day from the fills: {ticker, start (the time of its first buy fill), pnl (proceeds -
    average cost x shares sold; open shares at cost)}. A round starts on a buy fill while the ticker is flat."""
    side, seen, pos, out, cur = {}, {}, {}, [], {}
    for r in records:
        if r.get('event') == 'placed':
            i = r.get('intent') or {}
            side[i.get('client_order_id')] = (i.get('ticker'), i.get('side'))
        elif r.get('event') == 'status' and r.get('client_order_id') in side:
            oid = r['client_order_id']
            t, sd = side[oid]
            q = float(r.get('filled_qty') or 0)
            d, seen[oid] = q - seen.get(oid, 0.0), max(q, seen.get(oid, 0.0))
            px = float(r.get('filled_price') or 0)
            if d <= 0 or not px:
                continue
            if sd == 'BUY':
                if pos.get(t, 0.0) <= 1e-9:
                    cur[t] = {'ticker': t, 'start': r['time'], 'bought': 0.0, 'cost': 0.0, 'sold': 0.0, 'proceeds': 0.0}
                    out.append(cur[t])
                cur[t]['bought'] += d
                cur[t]['cost'] += d * px
                pos[t] = pos.get(t, 0.0) + d
            elif t in cur:
                d = min(d, pos.get(t, 0.0))
                cur[t]['sold'] += d
                cur[t]['proceeds'] += d * px
                pos[t] = pos.get(t, 0.0) - d
    for x in out:
        avg = x['cost'] / x['bought'] if x['bought'] else 0.0
        x['pnl'] = round(x['proceeds'] - avg * x['sold'], 2)
        x['open'] = x['bought'] - x['sold'] > 1e-6
    return out


def day_entries(path: Path, bars: Bars, settings, lists: Lists | None = None) -> list[dict]:
    """One row per round trip (re-entries included): the entry_levels line closest before its first buy fill (an
    earlier line whose buy was cancelled or never filled is skipped)."""
    led = Ledger(path)                      # reads the file; nothing is appended
    day = path.stem
    lists = lists or Lists(None)
    news = {r['ticker'] for r in led.records if r.get('event') == 'news_entry'}
    levels = [r for r in led.records if r.get('event') == 'entry_levels']
    out = []
    for rt in rounds(led.records):
        t = rt['ticker']
        r = next((x for x in reversed(levels) if x.get('ticker') == t and x['time'] <= rt['start']), None)
        if r is None:
            continue                        # a buy with no entry_levels line (manual / night): not an entry here
        now = datetime.datetime.fromisoformat(r['time'])
        phase = risk.session_of(now)
        price = (r.get('levels') or {}).get('Buy_Start')
        lrow, lsrc = lists.row(now, phase, t)
        row = {'Ticker': t, 'Toxicity': r.get('toxicity')}
        cap_src = 'unknown'
        if lrow.get('Market_Cap') not in (None, '', 'nan'):
            row['Market_Cap'], cap_src = lrow['Market_Cap'], 'list'
        elif 'market cap under $50M' in str(r.get('toxicity_reasons') or ''):
            cap_src = 'toxicity_reasons'
        if str(lrow.get('News_Hot_Time') or '').strip() not in ('', 'nan'):
            row['News_Hot_Time'] = lrow['News_Hot_Time']
        m1, src = bars.get(day, t)
        v = {x['rule']: x for x in ed.evaluate(row, phase, price, m1, now, settings)}
        r1 = v.get('ext_toxic')
        if r1 is not None and cap_src == 'toxicity_reasons' and float(settings.entry_ext_min_cap) >= 50e6:
            r1['reasons'].append('market cap under $50M (toxicity reasons)')
            r1['would'] = 'refuse'
        nbars = len(ed.session_bars(m1, now, phase)) if m1 is not None else 0
        out.append({'day': day, 'time': r['time'][11:16], 'ticker': t, 'session': phase,
                    'entry_type': r.get('entry_type') or '', 'news': t in news or 'news' in str(r.get('entry_type')),
                    'price': price, 'toxicity': r.get('toxicity'), 'bars': src or 'none', 'session_bars': nbars,
                    'cap_source': cap_src, 'list': lsrc,
                    'rules': {k: {'would': x['would'], 'why': ed.tags(x), 'numbers': x['numbers']}
                              for k, x in v.items() if k in RULES},
                    'fill_time': rt['start'][11:16], 'pnl': rt['pnl'], 'open': rt['open']})
    return out


def _would(r, rule):
    return (r['rules'].get(rule) or {}).get('would', 'n/a')


def summary(rows: list[dict]) -> dict:
    out = {'entries': len(rows), 'pnl': round(sum(r['pnl'] for r in rows), 2)}
    for rule in RULES:
        ref = [r for r in rows if _would(r, rule) == 'refuse']
        won = [r['pnl'] for r in ref if r['pnl'] > 0]
        lost = [r['pnl'] for r in ref if r['pnl'] < 0]
        out[rule] = {'refused': len(ref), 'winners': len(won), 'won_given_up': round(sum(won), 2),
                     'losers': len(lost), 'loss_avoided': round(-sum(lost), 2), 'flat': len(ref) - len(won) - len(lost),
                     'net': round(-sum(won) - sum(lost), 2)}
    return out


def table(rows: list[dict], title: str) -> list[str]:
    s = summary(rows)
    lines = [f"{title}: {s['entries']} entries, P&L {s['pnl']:.2f}",
             f"  {'rule':11} {'refused':>7} {'winners':>7} {'won given up':>12} {'losers':>6} {'loss avoided':>12} "
             f"{'flat':>4} {'net':>9}"]
    for rule in RULES:
        x = s[rule]
        lines.append(f"  {LABEL[rule]:11} {x['refused']:7} {x['winners']:7} {x['won_given_up']:12.2f} "
                     f"{x['losers']:6} {x['loss_avoided']:12.2f} {x['flat']:4} {x['net']:9.2f}")
    return lines


def render(rows: list[dict]) -> str:
    short = {'refuse': 'REF', 'allow': 'ok', 'n/a': '-'}
    lines = [f"{'day':10} {'time':5} {'ticker':6} {'sess':7} {'type':16} {'price':>8} {'tox':>4} {'bars':>4} "
             f"{'cap':5} {'R1':3} {'core':4} {'chase':5} {'nr':3} {'P&L':>9}  why"]
    for r in rows:
        why = ', '.join(w for k in RULES for w in (r['rules'].get(k) or {}).get('why', []))
        ext = ((r['rules'].get('vwap_core') or {}).get('numbers') or {}).get('vwap_ext_pct')
        lines.append(f"{r['day']:10} {r['time']:5} {r['ticker']:6} {r['session'] or '-':7} {r['entry_type'][:16]:16} "
                     f"{r['price'] or 0:8.4g} {r['toxicity'] if r['toxicity'] is not None else '':>4} "
                     f"{r['session_bars']:4} {r['cap_source'][:5]:5} "
                     + ' '.join(f"{short[_would(r, k)]:{w}}" for k, w in zip(RULES, (3, 4, 5, 3)))
                     + f" {r['pnl']:9.2f}  {why}{'' if ext is None else f' (vwap {ext:+.1f}%)'}"
                     f"{' [news]' if r['news'] else ''}")
    lines.append('')
    lines.append('price = the entry_levels Buy_Start; bars = the cache as saved at the end of the day, read only up to '
                 'the bars closed by the entry_levels time; P&L per round trip (open shares at cost)')
    lines.append('')
    lines += table(rows, 'ALL')
    lines.append('')
    lines += table([r for r in rows if r['session_bars'] >= 5], '>= 5 session bars before the entry')
    import collections
    lines.append('')
    lines.append('market cap source: ' + ', '.join(f"{k} {v}" for k, v in
                                                   collections.Counter(r['cap_source'] for r in rows).items()))
    lines.append('bars source: ' + ', '.join(f"{k} {v}" for k, v in collections.Counter(r['bars'] for r in rows).items()))
    return '\n'.join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--ledger', nargs='+', required=True)
    ap.add_argument('--bars1m', type=Path)
    ap.add_argument('--learn1m', type=Path)
    ap.add_argument('--lists', type=Path)
    ap.add_argument('--settings', type=Path)
    ap.add_argument('--json', type=Path)
    a = ap.parse_args(argv)
    settings = TradeSettings.load(a.settings) if a.settings else TradeSettings()
    bars, lists = Bars(a.bars1m, a.learn1m), Lists(a.lists)
    rows = []
    for p in _ledgers(a.ledger):
        rows += day_entries(p, bars, settings, lists)
    print(render(rows))
    if a.json:
        a.json.write_text(json.dumps({'rows': rows, 'summary': summary(rows)}, indent=1, default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main())

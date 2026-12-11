# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
level2_report.py - does the Level 2 subscription pay? (personal 11/25: "If level 2 does not help we can cancel it next
month"; Nasdaq TotalView non-display, renews 12/26/2026.) Read only.

  python3 level2_report.py [--repo OSA_REPO] [--data MAIN_DATA] [--since 2026-11-27] [--until YYYY-MM-DD] [--out FILE.md]

For every core with a Level 2 journal (journal/book/), every closed round trip from cpp/bin/osa_journal view, with the
book line written at its entry (book_entry). Each line is split into its labels ("full book: buyers lead", "big sell
order while price rose", ...); for each label: trades, win rate, average and total P&L, against the trades without
it. Trades whose entry had no book read ("Level 2 not available") are the baseline. Words only, never a book number.
NOTICE: Rules based research from public market data. It is not financial advice.
"""
import argparse
import collections
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path


def days(since: str, until: str):
    d, end = datetime.date.fromisoformat(since), datetime.date.fromisoformat(until)
    while d <= end:
        if d.weekday() < 5:
            yield d.isoformat()
        d += datetime.timedelta(days=1)


def trips(repo: Path, data: Path, core: str, day: str) -> list:
    r = subprocess.run([str(repo / 'cpp' / 'bin' / 'osa_journal'), 'view', '--core', core, '--day', day, '--data', str(data)],
                       capture_output=True, text=True, timeout=120)
    try:
        return json.loads(r.stdout).get('trips') or []
    except ValueError:
        return []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='level2_report')
    ap.add_argument('--repo', default=os.environ.get('OSA_REPO', str(Path.home() / 'git' / 'osa_prod')))
    ap.add_argument('--data', default=os.environ.get('OSAdata', str(Path.home() / 'osa_data')))
    ap.add_argument('--since', default='2026-11-27')
    ap.add_argument('--until', default=datetime.date.today().isoformat())
    ap.add_argument('--out', default='')
    a = ap.parse_args(argv)
    repo, data = Path(a.repo), Path(a.data)
    cores = sorted({p.parent.parent.name for p in (data / 'cores').glob('*/journal/book')} |
                   {p.parent.parent.name for p in (data / 'cores').glob('*/etc/book_depth.on')})
    if (data / 'journal' / 'book').is_dir() or (data / 'etc' / 'book_depth.on').exists():
        cores.insert(0, 'main')
    rows = []
    for core in cores:
        for day in days(a.since, a.until):
            for t in trips(repo, data, core, day):
                if t.get('result') == 'Open' or t.get('net') is None:
                    continue
                book = str(t.get('book_entry') or '')
                rows.append({'core': core, 'day': day, 'ticker': t.get('ticker'), 'net': float(t['net']), 'book': book})
    by = collections.defaultdict(list)
    for r in rows:
        if not r['book'] or r['book'].startswith('Level 2 not available'):
            by['(no Level 2 read)'].append(r['net'])
            continue
        for label in r['book'].split('; ')[1:]:
            by[label].append(r['net'])
    def line(label, nets):
        wins = sum(1 for n in nets if n > 0)
        return f"| {label} | {len(nets)} | {100 * wins / len(nets):.0f}% | {sum(nets) / len(nets):+.2f} | {sum(nets):+.2f} |"
    with_l2 = [r['net'] for r in rows if r['book'] and not r['book'].startswith('Level 2 not available')]
    out = [f"# Level 2 report {a.since} to {a.until}", '',
           f"Cores: {', '.join(cores) or 'none'}. Closed round trips: {len(rows)} ({len(with_l2)} with a Level 2 read at entry).", '',
           '| Label at entry | Trades | Win rate | Avg P&L | Total P&L |', '|---|---|---|---|---|']
    for label, nets in sorted(by.items(), key=lambda kv: -len(kv[1])):
        out.append(line(label, nets))
    out += ['', 'A label helps when its win rate and average P&L beat the trades without it. Few trades: read as a hint, not proof.',
            'Rules based research from public market data. It is not financial advice.']
    text = '\n'.join(out) + '\n'
    if a.out:
        Path(a.out).write_text(text)
    print(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())

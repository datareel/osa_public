#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
make_fixture.py - remake the recorded day of run_osa_patterns_collect_tests.sh (automate/tests/patterns_collect):
made-up tickers SYNC..SYNJ whose 1 minute candles and daily bars are the shapes of real ones of 2026-11-20, every
price times a made-up factor and every volume times another (no downloaded market data is kept), 7 made-up daily
sessions after the last recorded one (so the 1d detections get their 5 session outcomes), and the archived SIP lists
cut to the columns the collect reads (Ticker, Session_Day, Source, Change).
    python3 make_fixture.py [OSA_DATA]      (reads OSA_DATA, default ~/osa_data; writes next to this script)
"""

import csv
import datetime
import glob
import gzip
import json
import os
import random
import sys

DAY = '2026-11-20'
STAMP = DAY.replace('-', '')
# made-up ticker: (the real shape it is made from, price factor, volume factor)
SYMS = {'SYNC': ('NXAT', 1.7, 0.6), 'SYND': ('MEDS', 0.8, 1.3), 'SYNE': ('AMD', 0.37, 0.4), 'SYNF': ('CAPR', 1.25, 0.7),
        'SYNG': ('ELOG', 0.9, 1.1), 'SYNH': ('SOXS', 1.6, 0.5), 'SYNI': ('FUFU', 1.1, 0.9), 'SYNJ': ('BEZ', 0.65, 1.4)}
# the lists: (file, [(ticker, Session_Day, Source, Change)])
LISTS = [
    (f'sip_daytrade_top10_pre_{STAMP}_080002.csv', [('SYNC', DAY, 'list', '1.08'), ('SYND', DAY, 'list', '0.31'),
                                                    ('SYNE', DAY, 'list', '0.02')]),
    (f'sip_daytrade_top10_regular_{STAMP}_120003.csv', [('SYNE', DAY, 'list', '0.03'), ('SYNF', DAY, 'list', '0.22'),
                                                        ('SYNG', DAY, 'list', '0.15'), ('SYNH', DAY, 'list', '-0.04'),
                                                        ('SYNL', '2026-11-19', 'list', '0.4')]),   # another day: out
    (f'sip_daytrade_top10_post_{STAMP}_160002.csv', [('SYNI', DAY, 'list', '0.12')]),
    (f'sip_candidates_{STAMP}_093002.csv', [('SYNJ', DAY, 'top gainers', '0.25'), ('SYNK', DAY, 'screen', '0.01'),
                                            ('SYNC', DAY, 'top gainers', '1.2')]),     # SYNK: not a gainer, out
]


def r4(x):
    return float(f"{x:.4f}")


def main():
    data = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else '~/osa_data')
    here = os.path.dirname(os.path.abspath(__file__))
    cand = os.path.join(here, 'candles', DAY)
    os.makedirs(cand, exist_ok=True)
    os.makedirs(os.path.join(here, 'lists'), exist_ok=True)
    daily = {}
    rnd = random.Random(20261120)
    for syn, (real, pf, vf) in SYMS.items():
        with gzip.open(os.path.join(data, 'patterns', 'candles', DAY, f'{real}_1m.csv.gz'), 'rt') as fh:
            rows = list(csv.reader(fh))
        out = [rows[0]]
        for r in rows[1:]:
            out.append([r[0]] + [repr(r4(float(x) * pf)) for x in r[1:5]] + [str(int(round(float(r[5]) * vf))), r[6],
                                                                        repr(r4(float(r[7]) * pf))])
        with gzip.GzipFile(os.path.join(cand, f'{syn}_1m.csv.gz'), 'wb', mtime=0) as gz:
            gz.write(''.join(','.join(r) + '\n' for r in out).encode())
        bars = {}
        for path in sorted(glob.glob(os.path.join(data, 'var', 'osa_sip', 'cache', 'htf', '*', f'{real}.json'))):
            with open(path) as fh:
                for b in json.load(fh).get('daily') or []:
                    bars[b['t'][:10]] = [r4(b['o'] * pf), r4(b['h'] * pf), r4(b['l'] * pf), r4(b['c'] * pf),
                                         float(int(round(b['v'] * vf)))]
        if not bars:
            continue                        # no daily bars: the collect's no-daily path
        days = sorted(bars)
        d, c = datetime.date.fromisoformat(days[-1]), bars[days[-1]][3]
        for _ in range(7):                  # made-up sessions after the recorded ones
            d += datetime.timedelta(days=1)
            while d.weekday() >= 5:
                d += datetime.timedelta(days=1)
            o = c * (1 + rnd.uniform(-0.03, 0.03))
            c = o * (1 + rnd.uniform(-0.08, 0.08))
            bars[d.isoformat()] = [r4(o), r4(max(o, c) * (1 + rnd.uniform(0, 0.04))),
                                   r4(min(o, c) * (1 - rnd.uniform(0, 0.04))), r4(c), float(rnd.randint(10**5, 10**7))]
        daily[syn] = [[k] + bars[k] for k in sorted(bars)]
    with open(os.path.join(here, 'daily.json'), 'w') as fh:
        json.dump(daily, fh, separators=(',', ':'))
        fh.write('\n')
    for name, rows in LISTS:
        with open(os.path.join(here, 'lists', name), 'w', newline='') as fh:
            w = csv.writer(fh, lineterminator='\n')
            w.writerow(['Ticker', 'Session_Day', 'Source', 'Change'])
            w.writerows(rows)
    with open(os.path.join(data, 'patterns', 'catalog.jsonl')) as src, open(os.path.join(here, 'catalog.jsonl'), 'w') as dst:
        dst.write(src.read())


if __name__ == '__main__':
    main()

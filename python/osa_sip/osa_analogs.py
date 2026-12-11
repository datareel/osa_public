#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA setup analogs (prototype, osa_sip/analogs; docs/automation/osa_analogs.md): past setups like this one.

    osa_analogs.py build --from 2026-10-19 [--to 2026-11-09] [--every 5] [--refresh]
                    the corpus: a vector + outcome for every 5th 1 minute bar of the pattern database's candles
    osa_analogs.py study --fit 2026-10-19 --test 2026-10-29 [--to 2026-11-09] [--k 50] [--pair t5_s3]
                    [--per-day 2000] [--ext-atr 3]   the walk-forward study (report.md under var/osa_analogs)
    osa_analogs.py query --ticker T --day 2026-11-09 --at 10:15 [--k 50]   one bar's analogs from cached candles
    osa_analogs.py status                              corpus days, rows and size

Reads only local files ($OSA_DATA/patterns candles, OSA_PATTERNS_DIR overrides); writes only under
$OSA_DATA/var/osa_analogs (OSA_ANALOGS_DIR overrides). No data fetch, no keys, never places or changes an order.
"""

import argparse
import datetime
import json
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.analogs import analogs_for, corpus, study  # noqa: E402
from osa_sip.patterns import bars  # noqa: E402

log = logging.getLogger('osa_sip.analogs')


def _day(s):
    return datetime.date.fromisoformat(s).isoformat()


def cmd_build(a):
    days = corpus.candle_days(a.from_, a.to)
    if not days:
        print(f"no candle days from {a.from_} to {a.to} in the pattern database")
        return 1
    total = 0
    for d in days:
        t0 = time.time()
        r = corpus.build_day(d, every=a.every, refresh=a.refresh)
        total += r['rows']
        print(f"{d}: {r['rows']} rows" + (f", {r['tickers']} tickers" if r['tickers'] is not None else '') +
              (f" ({r['skipped']})" if r['skipped'] else '') + f", {time.time() - t0:.1f} s")
    print(f"corpus: {total} rows in {len(days)} days")
    return 0


def cmd_study(a):
    s = study.run(a.fit, a.test, a.to, k=a.k, pair=a.pair, per_day=a.per_day, ext_atr=a.ext_atr, seed=a.seed,
                  min_history=a.min_history)
    print(open(os.path.join(s['out'], 'report.md')).read())
    print(f"written to {s['out']}")
    return 0


def cmd_query(a):
    d = datetime.date.fromisoformat(a.day)
    df = bars.read_cached(d, a.ticker.upper())
    if df is None or df.empty:
        print(f"no cached 1 minute candles for {a.ticker} on {a.day}")
        return 1
    hh, mm = (int(x) for x in a.at.split(':'))
    sel = [j for j, t in enumerate(df.index) if t.date() == d and (t.hour, t.minute) <= (hh, mm)]
    if not sel:
        print(f"no bar at or before {a.at}")
        return 1
    pcs = corpus.prev_closes(a.day)
    out = analogs_for(df, sel[-1], d, a.ticker.upper(), pcs.get(a.ticker.upper()), k=a.k, pair=a.pair)
    print(json.dumps({'ticker': a.ticker.upper(), 'bar': df.index[sel[-1]].isoformat(), **out}, indent=1))
    return 0


def cmd_status(a):
    days = corpus.corpus_days('0000-00-00', '9999-99-99')
    size = sum(corpus.day_path(d).stat().st_size for d in days)
    print(f"{corpus.root()}: {len(days)} corpus days, {size / 1e6:.1f} MB" + (f", {days[0]} .. {days[-1]}" if days else ''))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    today = datetime.date.today().isoformat()
    b = sub.add_parser('build')
    b.add_argument('--from', dest='from_', type=_day, required=True)
    b.add_argument('--to', type=_day, default=today)
    b.add_argument('--every', type=int, default=corpus.EVERY)
    b.add_argument('--refresh', action='store_true')
    s = sub.add_parser('study')
    s.add_argument('--fit', type=_day, required=True, help='first history day')
    s.add_argument('--test', type=_day, required=True, help='first test day')
    s.add_argument('--to', type=_day, default=today)
    s.add_argument('--k', type=int, default=50)
    s.add_argument('--pair', default='t5_s3')
    s.add_argument('--per-day', type=int, default=2000)
    s.add_argument('--ext-atr', type=float, default=3.0)
    s.add_argument('--seed', type=int, default=7)
    s.add_argument('--min-history', type=int, default=5000)
    q = sub.add_parser('query')
    q.add_argument('--ticker', required=True)
    q.add_argument('--day', type=_day, required=True)
    q.add_argument('--at', required=True, help='HH:MM ET')
    q.add_argument('--k', type=int, default=50)
    q.add_argument('--pair', default='t5_s3')
    sub.add_parser('status')
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    return {'build': cmd_build, 'study': cmd_study, 'query': cmd_query, 'status': cmd_status}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())

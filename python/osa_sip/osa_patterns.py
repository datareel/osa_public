#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA patterns: the candlestick / chart / setup pattern database and its study (osa_sip/patterns).

    osa_patterns.py catalog                                   write the definitions (kind 20), print them
    osa_patterns.py collect --from 2026-10-19 --to 2026-10-30 detections, labels, own candles, baseline
                    [--tickers A,B] [--only-tickers] [--finviz] [--no-baseline] [--refresh]
    osa_patterns.py study --fit 2026-10-19:2026-10-28 --test 2026-10-29:2026-11-02 [--min-fit 30 --min-test 15]
    osa_patterns.py show --day 2026-10-30 [--ticker T] [--pattern P] [--tf 1m] [--limit 50]
    osa_patterns.py signal --ticker T --day 2026-10-30 [--at 09:45] [--tf 1m]   the trader interface on cached candles

Nothing here places or changes an order. Data: $OSA_DATA/patterns (OSA_PATTERNS_DIR overrides).
"""

import argparse
import datetime
import json
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.config import Paths, default_data_dir  # noqa: E402
from osa_sip.patterns import bars, catalog, collect, finviz, signal, store, study  # noqa: E402

log = logging.getLogger('osa_sip.patterns')


def _date(s: str) -> datetime.date:
    return datetime.date.fromisoformat(s)


def _range(spec: str) -> tuple[str, str]:
    a, _, b = spec.partition(':')
    return _date(a).isoformat(), _date(b or a).isoformat()


def weekdays(first: datetime.date, last: datetime.date):
    d = first
    while d <= last:
        if d.weekday() < 5:
            yield d
        d += datetime.timedelta(days=1)


def cmd_catalog(args) -> int:
    n = store.write_catalog()
    for p in catalog.PATTERNS:
        print(f"{p.name:28s} {p.family:7s} {p.direction:+d} {p.bars:3d}  {p.description}")
    print(f"{len(catalog.PATTERNS)} patterns, {n} new definition records in {store.root() / 'catalog.jsonl'}")
    return 0


def cmd_collect(args) -> int:
    store.write_catalog()
    paths = Paths(default_data_dir())
    extra = [t.strip().upper() for t in (args.tickers or '').split(',') if t.strip()]
    provider = None
    try:
        from osa_sip.marketdata import make_provider
        provider = make_provider()
    except Exception as error:          # noqa: BLE001
        log.warning("no market data provider (%s): Alpaca bars only", error)
    rc = 0
    for day in weekdays(_date(args.from_day), _date(args.to_day or args.from_day)):
        t0 = time.time()
        tickers = {} if args.only_tickers else collect.day_tickers(paths.reports, day)
        for t in extra:
            tickers.setdefault(t, 'extra')
        if not tickers:
            print(f"{day}: no tickers (no archived lists for the day)")
            continue
        try:
            counts = collect.collect_day(day, tickers, provider, with_baseline=not args.no_baseline,
                                         refresh=args.refresh)
            if args.finviz:
                recs = finviz.collect(day, tickers)
                counts['finviz'] = store.append_unique(store.day_file('detections', day.isoformat()), recs)
        except Exception as error:      # noqa: BLE001
            log.exception("collect %s failed", day)
            print(f"{day}: FAILED {type(error).__name__}: {error}")
            rc = 1
            continue
        print(f"{day}: {json.dumps(counts)} in {time.time() - t0:.0f} s")
    return rc


def cmd_study(args) -> int:
    res = study.run(_range(args.fit), _range(args.test), min_fit=args.min_fit, min_test=args.min_test,
                    min_win_lift=args.min_win_lift, known_only=not args.all_times)
    print(f"fit {res['fit']} {res['labels_fit']} labels ({res['baseline_fit']} baseline), test {res['test']} "
          f"{res['labels_test']} labels ({res['baseline_test']} baseline)")
    print(f"{len(res['edges'])} pattern groups with an out-of-sample edge; table in {res['out_dir']}")
    for r in res['edges'][:40]:
        print(f"  EDGE {r.get('use', '-'):5s} {r['pattern']:24s} {r['tf']:3s} {r['phase']:8s} dir {r['direction']:+d} {r['pair']}: "
              f"test n {r['n_test']} win {100 * r['test_win']:.0f}% (base {100 * (r['test_base_win'] or 0):.0f}%) "
              f"ev {r['test_ev']:+.2f}% (base {r['test_base_ev']:+.2f}%)")
    return 0


def cmd_show(args) -> int:
    recs = store.read(store.day_file('detections', args.day))
    n = 0
    for r in recs:
        if args.ticker and r['ticker'] != args.ticker.upper():
            continue
        if args.pattern and r['pattern'] != args.pattern:
            continue
        if args.tf and r['tf'] != args.tf:
            continue
        print(json.dumps(r) if args.json else
              f"{r['time'][:16]} {r['ticker']:6s} {r['tf']:3s} {r['pattern']:24s} {r['direction']:+d} "
              f"{r.get('price')} lvl {r.get('level')} stop {r.get('stop')} str {r.get('strength')}")
        n += 1
        if n >= args.limit:
            break
    return 0


def cmd_signal(args) -> int:
    day = _date(args.day)
    got = bars.minute_bars([args.ticker.upper()], day)
    df = got.get(args.ticker.upper())
    if df is None or df.empty:
        print("no candles")
        return 1
    if args.at:
        hh, mm = map(int, args.at.split(':'))
        df = df[df.index <= df.index[0].normalize() + datetime.timedelta(days=1 if df.index[0].date() < day else 0,
                                                                           hours=hh, minutes=mm)]
    if args.tf == '5m':
        df = bars.resample(df, 5)
    print(json.dumps({**signal.pattern_signal(df, args.tf, args.ticker.upper()),
                      'checks': signal.candle_checks(df.tail(args.bars) if args.bars else df),
                      'patterns': signal.pattern_checks(args.ticker.upper(), day, args.at, bars=got.get(args.ticker.upper()))}, indent=1))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--verbose', action='store_true')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('catalog')
    c = sub.add_parser('collect')
    c.add_argument('--from', dest='from_day', required=True)
    c.add_argument('--to', dest='to_day')
    c.add_argument('--tickers')
    c.add_argument('--only-tickers', action='store_true')
    c.add_argument('--finviz', action='store_true')
    c.add_argument('--no-baseline', action='store_true')
    c.add_argument('--refresh', action='store_true')
    s = sub.add_parser('study')
    s.add_argument('--fit', required=True)
    s.add_argument('--test', required=True)
    s.add_argument('--min-fit', type=int, default=30)
    s.add_argument('--min-test', type=int, default=15)
    s.add_argument('--min-win-lift', type=float, default=0.03)
    s.add_argument('--all-times', action='store_true',
                   help='count every detection of a list ticker, also before it was first listed that day (look-ahead)')
    w = sub.add_parser('show')
    w.add_argument('--day', required=True)
    w.add_argument('--ticker')
    w.add_argument('--pattern')
    w.add_argument('--tf')
    w.add_argument('--limit', type=int, default=50)
    w.add_argument('--json', action='store_true')
    g = sub.add_parser('signal')
    g.add_argument('--ticker', required=True)
    g.add_argument('--day', required=True)
    g.add_argument('--at')
    g.add_argument('--tf', default='1m', choices=('1m', '5m'))
    g.add_argument('--bars', type=int, default=0)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    return {'catalog': cmd_catalog, 'collect': cmd_collect, 'study': cmd_study, 'show': cmd_show,
            'signal': cmd_signal}[args.cmd](args)


if __name__ == '__main__':
    sys.exit(main())

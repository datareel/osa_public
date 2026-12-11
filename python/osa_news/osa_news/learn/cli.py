# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_news.sh learn: the runner-learning job from the command line."""

from __future__ import annotations

import datetime
import json
import logging
import os
import time

from .. import paths


def add_arguments(s) -> None:
    s.add_argument('--day', default='', help='one ET trading day (YYYY-MM-DD)')
    s.add_argument('--last', action='store_true', help='the last trading day before today (the nightly run)')
    s.add_argument('--from', dest='first', default='', help='first day of a range (default: the earliest news day)')
    # its own dest: sharing 'last' with --last made `--from A --to B` run only the last trading day
    s.add_argument('--to', dest='to', default='', help='last day of a range (default: yesterday)')
    s.add_argument('--data-out', default='', help='output folder (default $OSA_LEARN_OUT, else $OSA_DATA/learn)')
    s.add_argument('--offline', action='store_true', help='no bar requests: only the cached bars')
    s.add_argument('--rollup-only', action='store_true', help='only rebuild trends / priors / phrase stats')
    s.add_argument('--csv', default='', help='also export runners.csv, news_volume.csv, closed_market_items.csv here')
    s.add_argument('--queue', default='', help="rank the closed-market items waiting for this day's open by run "
                                               "probability (<out>/priors/queue_<day>.json)")
    s.add_argument('--min-n', type=int, default=5, help='phrases need this many items for the ranked lists')
    s.add_argument('--now', type=float, default=0, help="tests: the clock (unix) a day's completeness is judged by")


def last_trading_day(data: str, today: str = '') -> str:
    """The last trading day before today (ET; the market holidays of the learn calendar)."""
    from . import calendar as cal
    return cal.prev_trading_days(today or datetime.date.today().isoformat(), 1, cal.holidays(data))[0]


def run(args) -> int:
    from . import job, phrases, priors, trends, calendar as cal
    from .bars import AlpacaFetch, BarCache
    from .sources import news_days
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    data = paths.data_dir()
    out = job.out_dir(args.data_out or None, data)
    if os.path.realpath(out).startswith(os.path.realpath(os.path.join(data, 'news'))):
        print('learn: refusing to write inside the news database')
        return 2
    os.makedirs(out, exist_ok=True)
    if getattr(args, 'last', False) is True:   # the last trading day before today (as PROD osa_news_learn --last)
        args.day = last_trading_day(data)
    if not args.rollup_only:
        hol = cal.holidays(data)
        if args.day:
            days = [args.day]
        else:
            first = args.first or (news_days(data) or [''])[0]
            last = getattr(args, 'to', '') or (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
            days = cal.trading_days(first, last, hol)
        fetch = None if args.offline else AlpacaFetch()
        L = job.Learn(data, out, cache=BarCache(os.path.join(out, 'cache', 'bars'), fetch=fetch),
                      now=getattr(args, 'now', 0) or None)
        for d in days:
            t0 = time.time()
            try:
                r = L.run_day(d)
            except Exception as error:      # noqa: BLE001 - one bad day must not stop a backfill
                logging.exception('%s failed', d)
                print(f"{d}: FAILED {type(error).__name__}: {str(error)[:200]}", flush=True)
                continue
            r.pop('records_list', None)
            r.pop('phrase_list', None)
            print(f"{d}: {json.dumps(r, sort_keys=True)} ({time.time() - t0:.0f}s"
                  f"{', ' + str(fetch.requests) + ' requests so far' if fetch else ''})", flush=True)
        L.cache.flush()
    p = priors.build(out, data)
    t = trends.build(out)
    ph = phrases.build(out, min_n=args.min_n, day=args.day or None)
    print(f"priors: {p.get('items', 0)} closed-market items; trends: {t.get('days', 0)} days; "
          f"phrases: {ph.get('items', 0)} items")
    if args.queue:
        L = job.Learn(data, out, cache=BarCache(os.path.join(out, 'cache', 'bars'),
                                                fetch=None if args.offline else AlpacaFetch()))
        ranked = priors.rank_queue(out, L.queue(args.queue))
        L.cache.flush()
        path = os.path.join(out, 'priors', f'queue_{args.queue}.json')
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(ranked, handle, indent=1, sort_keys=True, default=str)
        print(f"queue {args.queue}: {len(ranked)} items ranked -> {path}")
        for r in ranked[:15]:
            print(f"  {r['p_run']:.3f} {r['symbol']:6} {r.get('rating')}/{r.get('rule')} {r.get('title', '')[:80]}")
    if args.csv:
        from .export import export_csv
        print(export_csv(out, args.csv))
    return 0

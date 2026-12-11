# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""python -m osa_news.calendar fetch | show (see __init__.py)"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import sys
import time

from ..httpget import Http, HttpError, RateLimit
from ..secrets import Secrets
from . import entries, sources

log = logging.getLogger('osa_news.calendar')
ALL = ('fomc', 'bea', 'census', 'bls_file', 'finnhub', 'finnhub_economic', 'fred')


def default_out() -> str:
    db = os.environ.get('OSAdb') or os.path.join(os.environ.get('OSA_DATA') or os.path.expanduser('~/osa_data'), 'db')
    return os.path.join(db, 'news', 'calendar')


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='osa_news.calendar')
    sub = ap.add_subparsers(dest='cmd', required=True)
    f = sub.add_parser('fetch')
    f.add_argument('--out', default=None)
    f.add_argument('--days', type=int, default=30)
    f.add_argument('--sources', default=','.join(ALL))
    m = sub.add_parser('set', help="a person's override; a manual value always wins")
    m.add_argument('name', help="the release or meeting (e.g. 'Consumer Price Index', CPI, 'FOMC rate decision'), "
                                "or the company with --symbol")
    m.add_argument('day', help='the day it is listed on (YYYY-MM-DD)')
    g = m.add_mutually_exclusive_group(required=True)
    g.add_argument('--moved-to', nargs='+', metavar=('DAY', 'HH:MM'), help='new day and ET time (time optional)')
    g.add_argument('--postponed', action='store_true')
    g.add_argument('--cancelled', action='store_true')
    g.add_argument('--actual', type=float)
    g.add_argument('--clear', action='store_true', help="forget this entry's manual values")
    m.add_argument('--symbol', default='')
    m.add_argument('--kind', default='', choices=('', 'macro_release', 'central_bank', 'earnings'))
    m.add_argument('--note', default='')
    m.add_argument('--out', default=None)
    s = sub.add_parser('show')
    s.add_argument('day')
    s.add_argument('--out', default=None)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s')
    out = a.out or default_out()
    store = entries.CalendarStore(out)
    if a.cmd == 'set':
        now = datetime.datetime.now(datetime.timezone.utc)
        action = ('moved' if a.moved_to else 'postponed' if a.postponed else 'cancelled' if a.cancelled else
                  'actual' if a.actual is not None else 'clear')
        to = (a.moved_to or []) + ['', '']
        if a.moved_to and len(a.moved_to) > 2:
            ap.error('--moved-to DAY [HH:MM]')
        try:
            req = entries.manual_request(a.name, a.day, action, now, to_day=to[0], to_time=to[1], actual=a.actual,
                                         kind=a.kind, symbol=a.symbol, note=a.note)
        except ValueError as error:
            ap.error(str(error))
        entries.append_manual(out, req)
        written = entries.update(store, [], now, bool(os.environ.get('FRED_API_KEY')),
                                 manual=entries.load_manual(out))
        print(json.dumps({'set': req, 'days_written': written}))
        return 0
    if a.cmd == 'show':
        for e in sorted(store.load(a.day).values(), key=lambda e: (e.get('time') or 'z', e['name'])):
            print(json.dumps(e, sort_keys=True))
        return 0
    secrets = Secrets()
    keys = [secrets.get('FINNHUB_API_KEY'), secrets.get('FRED_API_KEY')]
    http = Http(secrets=keys, user_agent=sources.USER_AGENT, rate=RateLimit(30))
    now = datetime.datetime.now(datetime.timezone.utc)
    today = now.astimezone(sources.ET).date()
    fred_on = bool(secrets.get('FRED_API_KEY'))
    if not fred_on:
        log.info("FRED_API_KEY is not set: no BLS release dates (CPI, PPI, jobs, JOLTS) and no actuals; past macro "
                 "releases stay 'unconfirmed'")
    raws, failed, not_on_plan = [], [], []
    for name in [x for x in a.sources.split(',') if x]:
        try:
            got = sources.fetch(http, name, secrets, today, a.days, inputs=os.path.join(out, 'inputs'))
            log.info("%s: %d entries", name, len(got))
            raws += got
        except sources.NotOnPlan as error:
            not_on_plan.append(name)
            log.warning("%s (the official schedules stand alone)", error)
        except (HttpError, ValueError) as error:
            failed.append(name)
            log.warning("%s: %s", name, error)
        if name != 'bls_file':
            time.sleep(1)
    lo, hi = (today - datetime.timedelta(days=a.days)).isoformat(), (today + datetime.timedelta(days=a.days)).isoformat()
    raws = [r for r in raws if lo <= r['day'] <= hi]
    actuals = (lambda e: sources.fetch_fred_actual(http, secrets, e['name'], e['day'])) if fred_on else None
    written = entries.update(store, raws, now, fred_on, actuals, manual=entries.load_manual(out))
    print(json.dumps({'entries': len(raws), 'days_written': written, 'failed': failed, 'not_on_plan': not_on_plan,
                      'fred': fred_on}))
    return 1 if failed and not raws else 0


if __name__ == '__main__':
    sys.exit(main())

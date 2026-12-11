# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""TEST ONLY (opt-in parity of run_osa_news_calendar_tests.sh; never run by production): osa_public's DEV
osa_news.calendar main() with a fixed now and the recorded answers, the twin of cpp/bin/osa_news_calendar --now /
--replay (same answer keys, same OSA_NEWS_CALENDAR_REQUEST_LOG). Needs PYTHONPATH=<osa_public>/python/osa_news.

  python3 dev_replay.py --now 2026-11-12T20:00:00Z --replay DIR fetch|set|show ...   (the main's own arguments)
"""
import datetime as _dt
import os
import re
import sys
import types
import urllib.parse

args = sys.argv[1:]
now_s = replay = None
rest = []
i = 0
while i < len(args):
    if args[i] == '--now':
        now_s = args[i + 1]; i += 2
    elif args[i] == '--replay':
        replay = args[i + 1]; i += 2
    else:
        rest.append(args[i]); i += 1

import osa_news.calendar.__main__ as M
from osa_news.httpget import HttpError

FIXED = None
if now_s:
    FIXED = _dt.datetime.strptime(now_s, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=_dt.timezone.utc)


class FixedDT(_dt.datetime):
    @classmethod
    def now(cls, tz=None):
        t = FIXED if FIXED is not None else _dt.datetime.now(_dt.timezone.utc)
        return t.astimezone(tz) if tz else t.replace(tzinfo=None)


M.datetime = types.SimpleNamespace(datetime=FixedDT, timezone=_dt.timezone, timedelta=_dt.timedelta, date=_dt.date,
                                   time=_dt.time)
M.time = types.SimpleNamespace(sleep=lambda s: None)


def key_of(url):
    u = url.split('://', 1)[-1]
    if '?' in u:
        base, q = u.split('?', 1)
        kept = [p for p in q.split('&') if not p.startswith('api_key=')]
        u = base + ('?' + '&'.join(kept) if kept else '')
    return re.sub(r'[^A-Za-z0-9._-]', '_', u)


class ReplayHttp:
    def __init__(self, secrets=(), user_agent='', rate=None):
        self.secrets = secrets

    def get(self, url, headers=None, timeout=20, params=None):
        if params:
            url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
        k = key_of(url)
        log = os.environ.get('OSA_NEWS_CALENDAR_REQUEST_LOG')
        if log:
            with open(log, 'a') as h:
                h.write(k + '\n')
        p = urllib.parse.urlsplit(url)
        where = p.netloc + p.path
        base = os.path.join(replay, k)
        if os.path.exists(base + '.status'):
            s = open(base + '.status').read().strip()
            raise HttpError(f"HTTP {s} from {where}", int(s.split()[0]))
        if not os.path.exists(base + '.body'):
            raise HttpError(f"no answer from {where}: no recorded answer")
        return 200, open(base + '.body', 'rb').read(), {}


if replay:
    M.Http = ReplayHttp
sys.exit(M.main(rest))

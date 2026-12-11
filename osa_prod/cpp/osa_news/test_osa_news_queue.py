#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_news's Queued view (cpp/bin/osa_news --queued --dump; the window's Queued box shows the same rows): the hot
entries read while the market was closed in the last 7 days and not requeued yet are 'queued' with the next
trading day's 4:00 recheck; entries requeued in the last day are 'fresh' (fresh_at) or 'dropped' (the check took
them off); entries read in market hours, older than 7 days or requeued long ago are not shown. Holidays come from
the SIP manager's config. The window starts in the view and its status bar counts the queue (needs DISPLAY).
    python3 cpp/osa_news/test_osa_news_queue.py
"""

import csv
import datetime
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin' / 'osa_news'
os.environ['TZ'] = 'America/New_York'
time.tzset()
UTC = datetime.timezone.utc
NOW = datetime.datetime.now(UTC).replace(microsecond=0)


def iso(dt):
    return dt.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def et(y, mo, d, h, mi=0):
    """A US Eastern wall clock time as an aware datetime."""
    return datetime.datetime(y, mo, d, h, mi).astimezone()


def last_weekday(wd, hour, before=None):
    """The latest wd (0 = Monday) at hour:00 ET before `before` (default now)."""
    t = (before or datetime.datetime.now().astimezone()).replace(minute=0, second=0, microsecond=0)
    t = t.replace(hour=hour)
    while t.weekday() != wd or t >= (before or datetime.datetime.now().astimezone()):
        t -= datetime.timedelta(days=1)
    return t


def entry(sym, seen, rating='up_lot', **extra):
    e = {'key': f"{sym}id:{sym}", 'id': f"{sym}id", 'symbol': sym, 'rating': rating, 'conf': 0.7,
         'title': f"{sym} news", 'published': iso(seen - datetime.timedelta(minutes=5)), 'seen': iso(seen),
         'apis': ['test'], 'check': None}
    e.update(extra)
    return e


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_news not built')
class QueueViewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / 'data'
        today = time.strftime('%Y-%m-%d')
        (self.data / 'news' / 'store' / today).mkdir(parents=True)
        (self.data / 'news' / 'store' / today / 'news.jsonl').write_text('')
        (self.data / 'news' / 'hot').mkdir(parents=True)
        self.var = self.tmp / 'var'
        (self.var / 'osa_sip_manager').mkdir(parents=True)
        self.env = dict(os.environ, OSAvar=str(self.var))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def dump(self, entries, holidays=()):
        (self.var / 'osa_sip_manager' / 'config.json').write_text(json.dumps({'holidays': list(holidays)}))
        (self.data / 'news' / 'hot' / 'hot_list.json').write_text(json.dumps({'items': entries}))
        r = subprocess.run([str(BIN), f"--data={self.data}", '--queued', '--dump'], env=self.env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return {row['Ticker']: row for row in csv.DictReader(io.StringIO(r.stdout))}

    def next_open(self, holidays=()):
        t = datetime.datetime.now().astimezone()
        for d in range(15):
            o = (t + datetime.timedelta(days=d)).replace(hour=4, minute=0, second=0, microsecond=0)
            if o > t and o.weekday() < 5 and o.strftime('%Y-%m-%d') not in holidays:
                return o
        return None

    def test_states(self):
        sat = last_weekday(5, 10)                                    # last Saturday 10:00 ET: market closed
        night = last_weekday(1, 22)                                  # last Tuesday 22:00 ET: closed
        day = last_weekday(2, 11)                                    # last Wednesday 11:00 ET: open
        old = sat - datetime.timedelta(days=8)
        now = datetime.datetime.now().astimezone()
        rows = self.dump([
            entry('SATQ', sat),
            entry('NIGHTQ', night, rating='down_lot', rating_after='down_lot'),
            entry('DAYX', day),                                      # read in market hours: never queued
            entry('OLDX', old),                                      # over 7 days: no longer kept
            entry('FRESH', sat, requeued_at=iso(now - datetime.timedelta(hours=2)),
                  fresh_at=iso(now - datetime.timedelta(hours=2)), rating_after='up_lot'),
            entry('DROP', sat, requeued_at=iso(now - datetime.timedelta(hours=2)), rating_after='up_little'),
            entry('GONE', sat, requeued_at=iso(now - datetime.timedelta(days=2)),
                  fresh_at=iso(now - datetime.timedelta(days=2))),
        ])
        recheck = 'recheck ' + self.next_open().strftime('%a %m/%d 04:00')
        self.assertEqual(rows['SATQ']['State'], 'queued')
        self.assertEqual(rows['SATQ']['Recheck'], recheck)
        self.assertEqual(rows['SATQ']['Confidence'], 'conf 0.70')
        self.assertEqual(rows['SATQ']['Seen_Day'], sat.strftime('%a %m/%d'))
        self.assertEqual(rows['NIGHTQ']['State'], 'queued')
        self.assertEqual(rows['FRESH']['State'], 'fresh')
        self.assertTrue(rows['FRESH']['Recheck'].startswith('fresh from '))
        self.assertEqual(rows['DROP']['State'], 'dropped')
        self.assertEqual(rows['DROP']['Rating'], 'up_lot -> up_little')
        for gone in ('DAYX', 'OLDX', 'GONE'):
            self.assertNotIn(gone, rows)
        self.assertEqual(list(rows)[:2], ['SATQ', 'NIGHTQ'] if sat > night else ['NIGHTQ', 'SATQ'])  # queued first

    def test_holiday_moves_the_recheck_and_queues_the_day(self):
        sat = last_weekday(5, 10)
        nxt = self.next_open()
        wed = last_weekday(2, 11)                                    # a weekday made a holiday: closed all day
        rows = self.dump([entry('SATQ', sat), entry('HOLQ', wed)],
                         holidays=[nxt.strftime('%Y-%m-%d'), wed.strftime('%Y-%m-%d')])
        later = self.next_open(holidays=[nxt.strftime('%Y-%m-%d')])
        self.assertEqual(rows['SATQ']['Recheck'], 'recheck ' + later.strftime('%a %m/%d 04:00'))
        self.assertEqual(rows['HOLQ']['State'], 'queued')

    @unittest.skipUnless(os.environ.get('DISPLAY'), 'needs DISPLAY')
    def test_window_counts_the_queue(self):
        sat = last_weekday(5, 10)
        self.dump([entry('SATQ', sat), entry('SATR', sat)])
        r = subprocess.run([str(BIN), f"--data={self.data}", '--queued', '--count-for=1'], env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        snap = self.tmp / 'q.png'
        r = subprocess.run([str(BIN), f"--data={self.data}", '--queued', f"--snapshot={snap}"], env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(snap.exists())


if __name__ == '__main__':
    unittest.main()

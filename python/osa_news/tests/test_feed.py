# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""`osa_news.sh feed` (osa_news/feed.py; DEV twin of osa_prod cpp/osa_news_hot/test_osa_news_feed.py, 12/02/2026): the
read-only reader OCA and OOA use for the OSA news database. A scratch store only; never touches ~/osa_data.

    cd python/osa_news && python3 -m unittest tests.test_feed
"""

import datetime
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from osa_news.feed import feed, parse_since  # noqa: E402

NOW = datetime.datetime.fromtimestamp(1796220000, datetime.timezone.utc)          # 2026-12-02T15:20:00Z


def item(i, time, symbols, api="finviz", kind="news", title=None):
    return {"id": "id%d" % i, "symbols": symbols, "time": time, "title": title or "Item %d" % i, "summary": "",
            "url": "", "publisher": "", "publishers": [], "api": api, "apis": [api], "kind": kind, "tags": [],
            "fetched": time}


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="osa_feed_test_")
        self.store = os.path.join(self.tmp, "db", "news", "store")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, day, items, partial=None):
        d = os.path.join(self.store, day)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "news.jsonl"), "a") as f:
            for i in items:
                f.write(json.dumps(i, separators=(",", ":")) + "\n")
            if partial:
                f.write(partial)

    def feed(self, since=None, hours=None, symbols="", apis="", kinds="", cursor="", limit=0):
        start = parse_since(since) if since else NOW - datetime.timedelta(hours=hours or 24)
        split = lambda v: [s for s in v.split(",") if s.strip()]      # noqa: E731
        lines, save = feed(self.store, start, split(symbols), split(apis), split(kinds), cursor, limit, now=NOW,
                           window_given=bool(since or hours))
        if save:
            save()
        return [json.loads(l) for l in lines]

    def test_window_filters_and_last_line_wins(self):
        self.write("2026-11-20", [item(1, "2026-11-20T15:00:00Z", ["AAPL"])])
        self.write("2026-12-01", [item(2, "2026-12-01T20:00:00Z", ["COIN"]),
                                  item(3, "2026-12-01T21:00:00Z", ["SPY"], api="email", kind="analyst")])
        self.write("2026-12-02", [item(4, "2026-12-02T14:00:00Z", ["MSTR", "COIN"]),
                                  item(2, "2026-12-01T20:00:00Z", ["COIN", "HOOD"])],
                   partial='{"id":"id9","time":"2026-12-02T15:00:00Z"')   # a line still being written
        got = self.feed()
        self.assertEqual([i["id"] for i in got], ["id2", "id3", "id4"])          # 24 h back, oldest first
        self.assertEqual(got[0]["symbols"], ["COIN", "HOOD"])                       # the last line of an id
        self.assertEqual([i["id"] for i in self.feed(symbols="coin")], ["id2", "id4"])
        self.assertEqual([i["id"] for i in self.feed(apis="email")], ["id3"])
        self.assertEqual([i["id"] for i in self.feed(kinds="analyst")], ["id3"])
        self.assertEqual([i["id"] for i in self.feed(hours=2)], ["id4"])
        self.assertEqual([i["id"] for i in self.feed(since="2026-11-01T00:00:00Z")], ["id1", "id2", "id3", "id4"])
        self.assertEqual([i["id"] for i in self.feed(since="1793491200")], ["id1", "id2", "id3", "id4"])
        self.assertEqual([i["id"] for i in self.feed(limit=1)], ["id4"])
        with self.assertRaises(ValueError):
            parse_since("yesterday")

    def test_cursor_reads_only_new_lines(self):
        cur = os.path.join(self.tmp, "reader", "cursor.json")
        self.write("2026-11-20", [item(1, "2026-11-20T15:00:00Z", ["AAPL"])])
        self.write("2026-12-02", [item(4, "2026-12-02T14:00:00Z", ["MSTR"])], partial='{"id":"id9"')
        self.assertEqual([i["id"] for i in self.feed(cursor=cur)], ["id4"])   # the old day is skipped
        self.assertEqual(self.feed(cursor=cur), [])
        # the partial line is finished, a new item, and an old item merged into an old day
        with open(os.path.join(self.store, "2026-12-02", "news.jsonl"), "a") as f:
            f.write(',"symbols":["X"],"time":"2026-12-02T15:00:00Z","title":"t","apis":["finviz"]}\n')
        self.write("2026-12-02", [item(5, "2026-12-02T15:10:00Z", ["COIN"])])
        self.write("2026-11-20", [item(1, "2026-11-20T15:00:00Z", ["AAPL", "MSFT"])])
        got = self.feed(cursor=cur)
        self.assertEqual([i["id"] for i in got], ["id1", "id9", "id5"])             # a cursor keeps old items' updates
        self.assertEqual(self.feed(cursor=cur), [])
        # a replaced file (another inode) is read again from its start
        p = os.path.join(self.store, "2026-12-02", "news.jsonl")
        os.rename(p, p + ".old")
        shutil.copy(p + ".old", p)
        self.assertEqual(len(self.feed(cursor=cur)), 3)
        with open(cur) as f:
            doc = json.load(f)
        self.assertEqual(doc["version"], 1)
        self.assertEqual(sorted(doc["files"]), ["2026-11-20", "2026-12-02"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

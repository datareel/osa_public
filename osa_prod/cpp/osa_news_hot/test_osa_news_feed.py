#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
# test_osa_news_feed.py - `osa_news.sh feed` (news_ops.h cmd_feed, 12/02/2026): the read-only reader OCA and OOA use
# for the OSA news database. A scratch store only (OSA_DATA = a temp folder); never touches ~/osa_data.
#
#   python3 cpp/osa_news_hot/test_osa_news_feed.py        (needs cpp/bin/osa_news_hot)
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BIN = os.path.join(REPO, "cpp", "bin", "osa_news_hot")
NOW = 1796220000          # 2026-12-02T15:20:00Z


def item(i, time, symbols, api="finviz", kind="news", title=None):
    return {"id": "id%d" % i, "symbols": symbols, "time": time, "title": title or "Item %d" % i, "summary": "",
            "url": "", "publisher": "", "publishers": [], "api": api, "apis": [api], "kind": kind, "tags": [],
            "fetched": time}


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="osa_feed_test_")
        self.store = os.path.join(self.tmp, "news", "store")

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

    def feed(self, *args):
        env = dict(os.environ, OSA_DATA=self.tmp, OSA_NEWS_FAKE_NOW=str(NOW))
        for k in ("OSA_CORE_MAIN_DATA", "OSAdata"):
            env.pop(k, None)
        p = subprocess.run([BIN, "feed"] + list(args), capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return [json.loads(l) for l in p.stdout.splitlines()]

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
        self.assertEqual([i["id"] for i in self.feed("--symbols", "coin")], ["id2", "id4"])
        self.assertEqual([i["id"] for i in self.feed("--apis", "email")], ["id3"])
        self.assertEqual([i["id"] for i in self.feed("--kinds", "analyst")], ["id3"])
        self.assertEqual([i["id"] for i in self.feed("--hours", "2")], ["id4"])
        self.assertEqual([i["id"] for i in self.feed("--since", "2026-11-01T00:00:00Z")], ["id1", "id2", "id3", "id4"])
        self.assertEqual([i["id"] for i in self.feed("--limit", "1")], ["id4"])

    def test_cursor_reads_only_new_lines(self):
        cur = os.path.join(self.tmp, "reader", "cursor.json")
        self.write("2026-11-20", [item(1, "2026-11-20T15:00:00Z", ["AAPL"])])
        self.write("2026-12-02", [item(4, "2026-12-02T14:00:00Z", ["MSTR"])], partial='{"id":"id9"')
        self.assertEqual([i["id"] for i in self.feed("--cursor", cur)], ["id4"])   # the old day is skipped
        self.assertEqual(self.feed("--cursor", cur), [])
        # the partial line is finished, a new item, and an old item merged into an old day
        with open(os.path.join(self.store, "2026-12-02", "news.jsonl"), "a") as f:
            f.write(',"symbols":["X"],"time":"2026-12-02T15:00:00Z","title":"t","apis":["finviz"]}\n')
        self.write("2026-12-02", [item(5, "2026-12-02T15:10:00Z", ["COIN"])])
        self.write("2026-11-20", [item(1, "2026-11-20T15:00:00Z", ["AAPL", "MSFT"])])
        got = self.feed("--cursor", cur)
        self.assertEqual([i["id"] for i in got], ["id1", "id9", "id5"])             # a cursor keeps old items' updates
        self.assertEqual(self.feed("--cursor", cur), [])
        # a replaced file (another inode) is read again from its start
        p = os.path.join(self.store, "2026-12-02", "news.jsonl")
        os.rename(p, p + ".old")
        shutil.copy(p + ".old", p)
        self.assertEqual(len(self.feed("--cursor", cur)), 3)


if __name__ == "__main__":
    if not os.access(BIN, os.X_OK):
        sys.exit("ERROR - %s is not built (cmake --build cpp/build --target osa_news_hot)" % BIN)
    unittest.main(verbosity=2)

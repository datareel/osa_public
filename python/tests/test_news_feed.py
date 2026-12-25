# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""news feed against the reference output, byte for byte (stdout, exit code, stderr, the cursor file without inodes).
The store (fixtures/news/feed/items) is synthetic: invented companies and headlines over 2026-12-11..13 (multi-line ids
included). The expected files are the reference engine's `news feed` output for the same cases on that store
(fixtures/news/feed/make_goldens.sh); the clock is fixed at 2026-12-13 23:00Z."""
import io
import os
import re
import shutil
import unittest
from unittest import mock

from osa.data.news.feed import feed_main, parse_iso_utc
from tests.scen import REPO, scratch

FX = REPO + "/tests/fixtures/news/feed"
NOW = 1797202800

CASES = [
    ("default", []),
    ("hours48", ["--hours", "48"]),
    ("hours_frac", ["--hours=30.5"]),
    ("symbols", ["--symbols", "glmq,DLBQ, mrqz", "--hours", "72"]),
    ("since_iso", ["--since", "2026-12-12T00:00:00Z"]),
    ("since_offset", ["--since", "2026-12-12T09:30:00-05:00", "--kinds", "news,filing", "--limit", "5"]),
    ("since_epoch", ["--since", "1797120000", "--apis", "finnhub,alpaca"]),
    ("kinds_halt", ["--kinds", "halt", "--hours", "100"]),
    ("limit", ["--limit", "3", "--hours", "100"]),
    ("bad_option", ["--bogus", "1"]),
    ("bad_hours", ["--hours", "x"]),
    ("bad_since", ["--since", "yesterday"]),
    ("positional", ["--hours", "5", "extra"]),
    ("missing_value", ["--limit"]),
]


def read_bytes(p):
    with open(p, "rb") as fh:
        return fh.read()


class FeedParity(unittest.TestCase):
    def setUp(self):
        self.root = scratch("news_feed")
        self.prod_root = self.root + "/prod_root"
        self.items = self.prod_root + "/news/items"
        os.makedirs(self.items)
        for n in sorted(os.listdir(FX + "/items")):
            shutil.copy(FX + "/items/" + n, self.items + "/" + n)
        self.env = mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": self.prod_root})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def run_case(self, name, args):
        out, err = io.BytesIO(), io.StringIO()
        rc = feed_main(args, out=out, err=err, now=NOW)
        self.assertEqual(read_bytes(FX + "/expected/" + name + ".out"), out.getvalue(), name + ".out")
        self.assertEqual(read_bytes(FX + "/expected/" + name + ".err").decode(), err.getvalue(), name + ".err")
        self.assertEqual(read_bytes(FX + "/expected/" + name + ".rc").decode().strip(), str(rc), name + ".rc")

    def cursor_check(self, name, path):
        text = read_bytes(path).decode()
        text = re.sub(r'"ino": [0-9]+', '"ino": 0', text)
        text = re.sub(r'"updated": "[^"]*"', '"updated": "-"', text, count=1)
        self.assertEqual(read_bytes(FX + "/expected/" + name + ".cursor").decode(), text, name + ".cursor")

    def test_cases(self):
        for name, args in CASES:
            with self.subTest(case=name):
                self.run_case(name, args)

    def test_cursor(self):
        c = self.root + "/cursor_state.json"
        self.run_case("cursor1", ["--cursor", c, "--since", "2026-12-13T00:00:00Z"])
        self.cursor_check("cursor1", c)
        with open(self.items + "/2026-12-11.jsonl", "rb") as fh:
            tail = b"".join(fh.read().splitlines(True)[-2:])
        with open(self.items + "/2026-12-13.jsonl", "ab") as fh:
            fh.write(tail)
            fh.write(b'{"id":"torn","symbols":["DLBQ"],"time":"2026-12-13T22:59:00Z","title":"torn')
        self.run_case("cursor2", ["--cursor", c])
        self.cursor_check("cursor2", c)
        with open(self.items + "/2026-12-13.jsonl", "ab") as fh:
            fh.write(b'","kind":"news"}\n')
        self.run_case("cursor3", ["--cursor", c, "--symbols", "DLBQ"])
        self.cursor_check("cursor3", c)

    def test_expected_set(self):
        self.assertGreaterEqual(len(os.listdir(FX + "/expected")), 50)

    def test_no_data_root(self):
        with mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": ""}):
            err = io.StringIO()
            self.assertEqual(1, feed_main([], out=io.BytesIO(), err=err, now=NOW))
            self.assertIn("OSA_PUBLIC_DATA", err.getvalue())

    def test_parse_iso(self):
        self.assertEqual(1797033600, parse_iso_utc("2026-12-12T00:00:00Z"))
        self.assertIsNone(parse_iso_utc("yesterday"))


if __name__ == "__main__":
    unittest.main()

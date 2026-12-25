# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""`osa_services news check` and `news status` (news_cli.cpp): saved files only, no source asked. check prints the
engine's keys and always answers 0; status prints news/status.json (or says there is none), the chain rows and one
line per source and the e-mail reader."""
import io
import json
import os
import unittest
from unittest import mock

from osa.data.news import cli
from tests.scen import scratch

KEYS = {"stale", "reason", "market_hours", "alerts", "problems", "exported_lines", "bus_events", "macro_events", "watch",
        "halts_alert", "error", "watch_symbols", "watch_error", "pruned_days", "providers_error"}


class NewsCheckStatus(unittest.TestCase):
    def setUp(self):
        self.prod_root = scratch("news_cli_check")
        self.env = mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": self.prod_root})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_check_prints_the_engine_keys(self):
        out = io.StringIO()
        rc = cli.main(["check", "--now", "1766584800"], out)   # a Wednesday, 09:00 ET
        self.assertEqual(rc, 0)
        doc = json.loads(out.getvalue())
        self.assertEqual(set(doc), KEYS)
        self.assertIsInstance(doc["macro_events"], list)
        self.assertTrue(os.path.exists(os.path.join(self.prod_root, "news", "watch_input.json")) or doc["watch_error"])

    def test_check_usage(self):
        err = io.StringIO()
        self.assertEqual(cli.check_main(["--bogus", "x"], cli._repo(), io.StringIO(), err), 64)
        self.assertEqual(cli.check_main(["--now", "soon"], cli._repo(), io.StringIO(), err), 64)

    def test_status_without_files(self):
        out = io.StringIO()
        self.assertEqual(cli.main(["status"], out), 0)
        lines = out.getvalue().split("\n")
        self.assertEqual(lines[0], "no news/status.json yet")
        self.assertTrue(any(l.startswith("email: last success never, failures in a row 0, new today 0") for l in lines))
        self.assertEqual(cli.status_main(["x"], io.StringIO(), io.StringIO()), 64)

    def test_status_prints_the_status_file(self):
        os.makedirs(os.path.join(self.prod_root, "news"), exist_ok=True)
        with open(os.path.join(self.prod_root, "news", "status.json"), "w") as f:
            f.write('{"stale":false}\n')
        out = io.StringIO()
        cli.main(["status"], out)
        self.assertTrue(out.getvalue().startswith('{"stale":false}\n'))


if __name__ == "__main__":
    unittest.main()

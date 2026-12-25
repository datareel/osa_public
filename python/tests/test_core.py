# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""core: value types, json_io (atomic writes, JSON lines under locks, the twin's write guard), the output root and the
SIP plan file layout setting."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from osa.core import json_io, output_root, sip_plan_settings, types

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repository root


class Scratch(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(prefix="osa_core_")

    def tearDown(self):
        shutil.rmtree(self.t, ignore_errors=True)

    def put(self, rel, text):
        ok, why = json_io.atomic_write(os.path.join(self.t, rel), text)
        self.assertTrue(ok, why)


class Types(unittest.TestCase):
    def test_prices(self):
        self.assertEqual(types.px(10.0), 100000)
        self.assertEqual(types.px(0.00005), 1)      # llround: halves away from zero
        self.assertEqual(types.px(-0.00005), -1)
        self.assertEqual(types.px(1.23456), 12346)
        self.assertEqual(types.dollars(12345), 1.2345)
        self.assertEqual(types.tick_round(12345), 12300)   # whole cents at 1 dollar and over
        self.assertEqual(types.tick_round(12350), 12400)
        self.assertEqual(types.tick_round(9999), 9999)     # 1/100 cent under
        self.assertTrue(types.buys(types.Side.Cover) and not types.buys(types.Side.Short))
        self.assertEqual(types.side_of("COVER"), types.Side.Cover)
        self.assertEqual(types.side_of("anything"), types.Side.Sell)
        self.assertEqual(types.dir_name(types.Dir.Short), "short")


class JsonIo(Scratch):
    def test_atomic_write_and_read(self):
        self.put("a/b/c.json", '{"x": 1}')
        self.assertEqual(json_io.read_json(os.path.join(self.t, "a/b/c.json")), ({"x": 1}, ""))
        self.assertEqual(os.listdir(os.path.join(self.t, "a/b")), ["c.json"])   # no temp file left
        self.put("bad.json", "{not json")
        v, why = json_io.read_json(os.path.join(self.t, "bad.json"))
        self.assertIsNone(v)
        self.assertIn("is not valid JSON", why)
        self.assertIn("cannot read", json_io.read_json(os.path.join(self.t, "none.json"))[1])

    def test_jsonl_append_read_and_torn_line(self):
        p = os.path.join(self.t, "j/day.jsonl")
        for i in range(3):
            self.assertEqual(json_io.append_jsonl(p, {"i": i, "b": "x"}), (True, ""))
        with open(p) as f:
            self.assertEqual(f.readline(), '{"b":"x","i":0}\n')   # compact, keys sorted
        with open(p, "a") as f:
            f.write("not json\n{\"i\": 9")                        # a bad line, then a torn last line
        recs, bad = json_io.read_jsonl(p)
        self.assertEqual([r["i"] for r in recs], [0, 1, 2])
        self.assertEqual(bad, 1)
        self.assertEqual(json_io.read_jsonl(os.path.join(self.t, "missing.jsonl")), ([], 0))

    def test_locked_read_append(self):
        p = os.path.join(self.t, "news.jsonl")
        mark = json_io.FileMark()
        seen = []

        def decide(tail, reset):
            seen.append((tail, reset))
            return '{"n":1}\n'

        self.assertEqual(json_io.locked_read_append(p, mark, decide), (True, ""))
        self.assertEqual(seen[-1], ("", True))
        with open(p, "a") as f:
            f.write('{"n":2}')                                   # another writer, torn
        self.assertTrue(json_io.locked_read_append(p, mark, lambda tail, reset: seen.append((tail, reset)) or "")[0])
        self.assertEqual(seen[-1], ('{"n":2}', False))
        self.assertTrue(json_io.locked_read_append(p, mark, lambda tail, reset: '{"n":3}\n')[0])
        with open(p) as f:
            self.assertEqual(f.read(), '{"n":1}\n{"n":2}\n{"n":3}\n')   # the torn line closed first
        self.assertEqual(mark.off, os.path.getsize(p))
        os.remove(p)
        with open(p, "w") as f:
            f.write('{"n":4}\n')
        self.assertTrue(json_io.locked_read_append(p, mark, lambda tail, reset: seen.append((tail, reset)) or "")[0])
        self.assertEqual(seen[-1], ('{"n":4}\n', True))          # replaced file: read from the start

    def test_with_lock(self):
        ran = []
        self.assertEqual(json_io.with_lock(os.path.join(self.t, "x.json"), lambda: ran.append(1)), (True, ""))
        self.assertEqual(ran, [1])

    def test_writes_only_inside_the_data_root_or_temp(self):
        outside = os.path.join(REPO, "should_never_exist.json")
        with mock.patch.object(json_io.tempfile, "gettempdir", return_value=self.t + "/tmp-only"), \
                mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": self.t + "/data"}):
            ok, why = json_io.atomic_write(outside, "{}")
            self.assertFalse(ok)
            self.assertIn("outside the twin's data folder", why)
            self.assertFalse(json_io.append_jsonl(outside, {})[0])
            self.assertFalse(json_io.locked_read_append(outside, json_io.FileMark(), lambda t, r: "x")[0])
            self.assertFalse(json_io.with_lock(outside, lambda: None)[0])
            self.assertFalse(os.path.exists(outside))
            self.assertTrue(json_io.atomic_write(self.t + "/data/etc/x.json", "{}")[0])
            self.assertFalse(json_io.atomic_write(self.t + "/data/../elsewhere.json", "{}")[0])
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(json_io.data_root(), "")


class OutputRoot(Scratch):
    def test_staging_until_handed_over(self):
        prod_root, shared = self.t + "/prod_root", self.t + "/shared_data"
        os.makedirs(prod_root + "/etc")
        os.makedirs(shared + "/screeners")
        o = output_root.read_output_root(prod_root)
        self.assertFalse(o.handed_over)
        self.assertEqual(o.root, prod_root + "/staging/osa_data")
        self.assertTrue(output_root.output_allowed(prod_root, o.root, shared))              # staging: fine
        self.assertFalse(output_root.output_allowed(prod_root, shared + "/screeners", shared))   # the shared data: refused
        self.put("prod_root/etc/output_root.json", '{"schema": "output_root/1", "root": "relative"}')
        o = output_root.read_output_root(prod_root)
        self.assertFalse(o.handed_over)
        self.assertTrue(o.error)
        own = prod_root + "/out"
        os.makedirs(own)
        self.put("prod_root/etc/output_root.json", '{"schema": "output_root/1", "root": "%s", "extra": 1}' % own)
        self.assertFalse(output_root.read_output_root(prod_root).handed_over)              # unknown key: refused, staging
        self.put("prod_root/etc/output_root.json", '{"schema": "output_root/1", "root": "%s/missing"}' % own)
        self.assertFalse(output_root.read_output_root(prod_root).handed_over)              # not a folder
        self.put("prod_root/etc/output_root.json", '{"schema": "output_root/1", "root": "%s"}' % shared)
        o = output_root.read_output_root(prod_root)
        self.assertFalse(o.handed_over)                                              # the twin never writes the shared data
        self.assertIn("outside the twin's data folder", o.error)
        self.put("prod_root/etc/output_root.json", '{"schema": "output_root/1", "root": "%s", "since": "2026-12-16"}' % own)
        o = output_root.read_output_root(prod_root)
        self.assertTrue(o.handed_over)
        self.assertEqual(o.root, own)
        self.assertTrue(output_root.output_allowed(prod_root, own + "/screeners", own))
        self.assertFalse(output_root.output_allowed(prod_root, self.t + "/elsewhere", self.t))
        os.remove(prod_root + "/etc/output_root.json")                                     # undo
        self.assertFalse(output_root.output_allowed(prod_root, own + "/screeners", own))


class SipPlanSettings(Scratch):
    def test_sip_plan_settings_file_is_typed(self):
        p = sip_plan_settings.parse_sip_plan_settings
        s, why = p({"schema": "sip_plan/1", "legacy_columns": False})
        self.assertFalse(s.legacy_columns)
        s, why = p({"schema": "sip_plan/1", "legacy_columns": True, "comment": "x"})
        self.assertTrue(s.legacy_columns)
        self.assertIsNone(p({"legacy_columns": False})[0])                           # no schema
        self.assertIsNone(p({"schema": "sip_plan/2", "legacy_columns": False})[0])
        s, why = p({"schema": "sip_plan/1", "legacy_columns": "no"})
        self.assertIsNone(s)
        self.assertIn("true or false", why)
        s, why = p({"schema": "sip_plan/1", "scale_in": False})
        self.assertIn("unknown key scale_in", why)
        prod_root, repo = self.t + "/prod_root", self.t + "/repo"
        s, why = sip_plan_settings.load_sip_plan_settings(prod_root, repo)                 # no file: the defaults
        self.assertTrue(s.legacy_columns)
        self.assertEqual(s.path, "")
        self.put("repo/etc/sip_plan.json", '{"schema": "sip_plan/1", "legacy_columns": true}')
        self.put("prod_root/etc/sip_plan.json", '{"schema": "sip_plan/1", "legacy_columns": false}')
        s, why = sip_plan_settings.load_sip_plan_settings(prod_root, repo)
        self.assertFalse(s.legacy_columns)
        self.assertEqual(s.path, prod_root + "/etc/sip_plan.json")
        self.put("prod_root/etc/sip_plan.json", "{not json")
        self.assertIsNone(sip_plan_settings.load_sip_plan_settings(prod_root, repo)[0])     # a broken file stops the run
        s, why = sip_plan_settings.load_sip_plan_settings("", REPO)
        self.assertTrue(s.legacy_columns)                                            # the repo's file: parity
        self.assertEqual(s.path, REPO + "/etc/sip_plan.json")
        self.assertEqual(sip_plan_settings.without_scale_in(["Ticker", "Add_Price", "Buy", "Entry_Style_Note"]), ["Ticker", "Buy"])


if __name__ == "__main__":
    unittest.main()

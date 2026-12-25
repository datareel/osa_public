# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""`news calendar` (osa.data.newscal) against the reference build, byte for byte: the 18 steps (3 fetches of every
source, the manual overrides, a fetch with no keys, failures, show, bad requests) run on recorded answers
(tests/fixtures/news_calendar_2026-11: the public FOMC, BEA and Census schedule pages, synthetic calendar API and FRED
answers with invented tickers, a synthetic BLS schedule); every step's stdout and exit code, the request sequence and
the whole output tree must equal what the reference engine's `news calendar` wrote on the same answers (expected/,
written by make_goldens.sh, which gives the engine its host-named copies of the answers and takes the hosts back off
its request log: the twin names a request by path and parameters only). Then the twin's own parts, checked against
the behaviour they describe rather than against engine output: the feeds-owner guard (nothing fetched or written while the reference owns the feeds, status HELD), --live
refused, the reference data refused as the output, the default output under the output root, the provider chain
status, and the macro calendar refresh. No network."""
import contextlib
import io
import json
import os
import shutil
import unittest
from unittest import mock

from osa.core import json_io
from osa.data import provider_chain as pc
from osa.data.newscal import entries as ent
from osa.data.newscal.cli import answer_key, calendar_main, refresh_macro_calendar
from tests.scen import REPO, scratch

FIX = REPO + "/tests/fixtures/news_calendar_2026-11"

STEPS = [
    ("1 fetch 2026-11-12 15:00 ET, every source", "test", "2026-11-12T20:00:00Z", True, ["fetch"]),
    ("2 fetch 2026-11-13 10:00 ET (CPI out, FRED dates fail)", "test", "2026-11-13T15:00:00Z", True, ["fetch"]),
    ("3 set CPI actual", "test", "2026-11-13T15:30:00Z", False,
     ["set", "CPI", "2026-11-13", "--actual", "0.4", "--note", "a person's number"]),
    ("4 set jobs moved", "test", "2026-11-13T15:40:00Z", False,
     ["set", "Employment Situation", "2026-12-04", "--moved-to", "2026-12-11", "10:00"]),
    ("5 set FOMC postponed", "test", "2026-11-13T15:41:00Z", False, ["set", "FOMC rate decision", "2026-12-09", "--postponed"]),
    ("6 set earnings cancelled", "test", "2026-11-13T15:42:00Z", False,
     ["set", "ACMQ earnings", "2026-11-12", "--symbol", "acmq", "--cancelled"]),
    ("7 set FOMC clear", "test", "2026-11-13T15:43:00Z", False, ["set", "FOMC rate decision", "2026-12-09", "--clear"]),
    ("8 set new entry, no keys", "none", "2026-11-13T15:44:00Z", False,
     ["set", "Quarterly Services Survey", "2026-11-30", "--cancelled"]),
    ("9 fetch 2026-11-20 12:00 ET (economic not on plan, earnings / dates no answer)", "test", "2026-11-20T17:00:00Z", True,
     ["fetch"]),
    ("10 fetch 2026-12-10 15:00 ET, 10 days", "test", "2026-12-10T20:00:00Z", True, ["fetch", "--days", "10"]),
    ("11 fetch with no keys", "none", "2026-11-21T12:00:00Z", True,
     ["fetch", "--sources", "fomc,bls_file,finnhub,fred,nosuch"]),
    ("12 show 2026-11-13", "none", "", False, ["show", "2026-11-13"]),
    ("13 show 2026-12-11", "none", "", False, ["show", "2026-12-11"]),
    ("14 show an empty day", "none", "", False, ["show", "2026-01-01"]),
    ("15 set bad day", "test", "2026-11-13T16:00:00Z", False, ["set", "CPI", "2026-11-13", "--moved-to", "2026-13-01"]),
    ("16 set bad time", "test", "2026-11-13T16:00:00Z", False,
     ["set", "CPI", "2026-11-13", "--moved-to", "2026-11-20", "25:00"]),
    ("17 set too many values", "test", "2026-11-13T16:00:00Z", False,
     ["set", "CPI", "2026-11-13", "--moved-to", "2026-11-20", "10:00", "11:00"]),
    ("18 fetch, every source failed", "test", "2026-11-25T17:00:00Z", True, ["fetch", "--sources", "finnhub"]),
]


def slurp(p):
    with open(p, "rb") as fh:
        return fh.read()


def tree(root):
    got = {}
    for base, dirs, names in os.walk(root):
        dirs.sort()
        for n in sorted(names):
            p = os.path.join(base, n)
            got[os.path.relpath(p, root)] = slurp(p)
    return got


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):   # the provider chain's own log lines
        rc = calendar_main(args, out=out, err=err)
    return rc, out.getvalue(), err.getvalue()


class NewsCalendar(unittest.TestCase):
    def setUp(self):
        self.w = scratch("news_calendar")
        self.prod_root = self.w + "/prod_root"
        self.ref = self.w + "/osa_data"
        for d in (self.prod_root + "/etc", self.ref, self.w + "/home"):
            os.makedirs(d)
        self.env = mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": self.prod_root, "OSA_PUBLIC_OSA_DATA": self.ref,
                                                "HOME": self.w + "/home"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.w, ignore_errors=True)

    def own_feeds(self):
        json_io.atomic_write(self.prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}\n')

    def test_held_while_the_reference_owns_the_feeds(self):
        o0 = self.w + "/held"
        rc, _, err = run(["fetch", "--out", o0, "--now", "2026-11-12T20:00:00Z", "--replay", FIX + "/answers"])
        self.assertEqual(rc, 2, err)
        self.assertFalse(os.path.exists(o0))
        st, _ = json_io.read_json(self.prod_root + "/services/calendar/status.json")
        self.assertEqual(st["last_error"], pc.FEEDS_HELD)
        self.assertEqual(pc.level_of(st), pc.HELD)

    def test_live_and_bad_outputs_are_refused(self):
        self.own_feeds()
        rc, _, err = run(["fetch", "--live", "--out", self.w + "/live"])
        self.assertEqual(rc, 2)
        self.assertIn("gate 1 (feeds owner)", err)   # osa_prod is the engine: the twin's own feed needs osa_public
        self.assertFalse(os.path.exists(self.w + "/live"))
        self.assertEqual(run(["fetch", "--live", "--test-keys", "--out", self.w + "/live"])[0], 64)
        rc, _, _ = run(["fetch", "--out", self.ref + "/db/news/calendar", "--now", "2026-11-12T20:00:00Z", "--replay",
                        FIX + "/answers"])
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(self.ref + "/db"))
        self.assertEqual(run(["nosuch"])[0], 64)

    def test_the_18_steps_equal_the_reference(self):
        self.own_feeds()
        o, r = self.w + "/run/out", self.w + "/run/out.requests"
        os.makedirs(o + "/inputs")
        for n in os.listdir(FIX + "/inputs"):
            shutil.copy(FIX + "/inputs/" + n, o + "/inputs/" + n)
        steps = []
        for desc, keys, now, rp, args in STEPS:
            extra = []
            if now:
                extra += ["--now", now]
            if rp:
                extra += ["--replay", FIX + "/answers"]
            if keys == "none":
                extra += ["--no-keys"]
            if keys == "test" and not rp:
                extra += ["--test-keys"]
            for f in ("status.json", "chain.json"):   # each step starts with no chain backoff
                p = self.prod_root + "/services/calendar/" + f
                if os.path.exists(p):
                    os.remove(p)
            if args[0] == "show":
                rc, out, _ = run(args + ["--out", o])
            else:
                rc, out, _ = run(args + ["--out", o, "--request-log", r] + extra)
            steps.append("== %s\nrc=%d\n%s" % (desc, rc, out))
        self.assertEqual("".join(steps), slurp(FIX + "/expected/steps.txt").decode())
        self.assertEqual(slurp(r), slurp(FIX + "/expected/out.requests"))
        got, want = tree(o), tree(FIX + "/expected/out")
        self.assertEqual(sorted(got), sorted(want))
        for k in want:
            self.assertEqual(got[k], want[k], k)
        days = [k for k in got if k.endswith("calendar.jsonl")]
        self.assertGreaterEqual(len(days), 20)
        for k in days:
            for line in got[k].decode().splitlines():
                self.assertTrue(line.startswith('{') and '"id":"cal:2' in line, line[:80])
        st, _ = json_io.read_json(self.prod_root + "/services/calendar/status.json")
        self.assertEqual(st["service"], "calendar")
        recs, _ = json_io.read_jsonl(self.prod_root + "/var/alerts.jsonl")
        self.assertFalse(any(x.get("key") == "news_calendar_source:nosuch" for x in recs))
        # the macro calendar: the jobs report moved to 2026-12-11 10:00 (step 4), the owner's other events kept
        m, _ = json_io.read_json(self.prod_root + "/etc/macro_calendar.json")
        repo_m, _ = json_io.read_json(REPO + "/etc/macro_calendar.json")
        self.assertEqual(m["schema"], "macro_calendar/1")
        ev = {(e["date"], e["name"]): e for e in m["events"]}
        self.assertEqual(ev[("2026-12-11", "Jobs report")]["time"], "10:00")
        self.assertNotIn(("2026-12-04", "Jobs report"), ev)
        for e in repo_m["events"]:
            if e["date"] >= "2027-01-01":
                self.assertIn((e["date"], e["name"]), ev)

    def test_default_output_is_the_output_root(self):
        self.own_feeds()
        rc, _, err = run(["fetch", "--now", "2026-11-12T20:00:00Z", "--replay", FIX + "/answers", "--sources", "fomc",
                          "--no-macro"])
        self.assertEqual(rc, 0, err)
        self.assertTrue(os.path.exists(self.prod_root + "/staging/osa_data/db/news/calendar/2026-12-09/calendar.jsonl"))
        rc, out, _ = run(["show", "2026-12-09"])
        self.assertIn('"FOMC rate decision (with projections)"', out)
        self.assertFalse(os.path.exists(self.prod_root + "/etc/macro_calendar.json"))

    def test_answer_key_and_macro_merge(self):
        self.assertEqual(answer_key("fred/release/dates", [("release_id", "10"), ("api_key", "{key:api_key}"),
                                                          ("file_type", "json")]),
                         "fred_release_dates_release_id_10_file_type_json")
        self.assertEqual(answer_key("a b", [("q", "x y&z")]), "a_b_q_x_y_26z")
        out = self.w + "/cal"
        store = ent.CalendarStore(out)
        now = __import__("datetime").datetime(2026, 12, 1, 12, tzinfo=ent.UTC)
        e = ent.new_entry({"kind": "macro_release", "name": "CPI", "day": "2026-12-10", "time_et": "08:30",
                           "source": "bls_file"}, now)
        store.write("2026-12-10", [e])
        f = ent.new_entry({"kind": "central_bank", "name": "FOMC rate decision", "day": "2026-12-09",
                           "time_et": "14:00", "source": "fomc"}, now)
        store.write("2026-12-09", [dict(f, status="cancelled")])
        base = self.w + "/macro.json"
        json_io.atomic_write(base, '{"schema": "macro_calendar/1", "events": [{"date": "2026-12-09", "time": "14:00", '
                                   '"name": "FOMC decision", "major": true}, {"date": "2026-12-10", "time": "08:00", '
                                   '"name": "CPI", "major": false}]}')
        mm, why = refresh_macro_calendar(out, base, self.w + "/macro_out.json", "2026-12-01", 30)
        self.assertEqual(why, "")
        self.assertEqual((mm.added, mm.moved, mm.removed), (0, 1, 1))
        doc = json.loads(slurp(self.w + "/macro_out.json"))
        self.assertEqual(doc["events"], [{"date": "2026-12-10", "time": "08:30", "name": "CPI", "major": False}])


if __name__ == "__main__":
    unittest.main()

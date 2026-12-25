# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The hot picks (docs/lists.md "Hot picks"). PicksParity replays make_goldens.sh's picks runs (the command line, and
the synthetic requests folder of tests/fixtures/lists_synth folded at four times) and checks requests.jsonl,
active.json and every printed line byte for byte against the reference engine's."""
import os
import shutil
import tempfile
import unittest

from osa.calendar import market as cal
from osa.data.lists import picks as P

from .test_lists import EXP, IN, Engine, slurp


def at(text):
    return P.parse_naive(text)


def add(t, source, suffix):
    return P.RequestArgs(ticker=t, source=source, id_suffix=suffix)


class PicksParity(unittest.TestCase):
    maxDiff = 6000

    def setUp(self):
        self.e = Engine()

    def tearDown(self):
        self.e.close()

    def log(self, name, *argv, env=None):
        _rc, text = self.e.run("picks", *argv, env=env)
        self.assertEqual(text, slurp(os.path.join(EXP, name + ".log")), name)

    def test_command_line(self):
        e = self.e
        e.fresh("picks_cli")
        env = {"OSA_PICKS_USER": "tester", "OSA_PICKS_TEST_ID": "abc123"}
        self.log("picks_add", "add", "qza1", "--reason", "hot  news", "--now", "2026-12-14T21:00:00", env=env)
        self.log("picks_add_short", "add", "QZB1", "--side", "short", "--size-factor", "2", "--sessions", "post,pre",
                 "--priority", "7", "--expires", "post", "--now", "2026-12-14T21:01:00", env=env)
        self.log("picks_add_bad", "add", "A;B", "--now", "2026-12-14T21:00:00", env=env)
        self.log("picks_list_json", "list", "--json", "--now", "2026-12-14T21:05:00", env=env)
        self.log("picks_remove", "remove", "QZA1", "--now", "2026-12-14T21:10:00", env=env)
        self.log("picks_list_all", "list", "--all", "--now", "2026-12-14T21:15:00", env=env)
        for f in ("requests.jsonl", "active.json"):
            self.assertEqual(slurp(e.stg() + "/picks/" + f), slurp(os.path.join(EXP, "picks_cli", f)), f)
        rc, _ = e.run("picks", "add", "QZC1", "--size-factor", "5", "--now", "2026-12-14T21:00:00", env=env)
        self.assertEqual(rc, 64)
        self.assertEqual(e.run("picks", "add", "--now", "2026-12-14T21:00:00", env=env)[0], 64)
        self.assertEqual(e.run("picks", "add", "QZC1", "--priority", "x", env=env)[0], 64)
        self.assertEqual(e.run("picks", "remove", env=env)[0], 64)
        self.assertEqual(e.run("picks", "list", "--now", "soon", env=env)[0], 64)
        self.assertEqual(e.run("picks", "frob", env=env)[0], 64)

    def test_fold_at_four_times(self):
        e = self.e
        e.fresh("picks_fold")
        os.makedirs(e.stg() + "/picks")
        shutil.copy(IN + "/picks/requests.jsonl", e.stg() + "/picks/requests.jsonl")
        for t in ("10:30:00", "11:30:00", "16:30:00", "20:30:00"):
            n = t.replace(":", "")
            self.log("picks_fold_expire_" + n, "expire", "--now", "2026-12-14T" + t)
            self.assertEqual(slurp(e.stg() + "/picks/active.json"),
                             slurp(os.path.join(EXP, "picks_fold", "active_%s.json" % n)), n)
            self.log("picks_fold_list_" + n, "list", "--all", "--now", "2026-12-14T" + t)
        self.log("picks_fold_list_json", "list", "--json", "--now", "2026-12-14T10:30:00")

    def test_lines_read_back_to_their_bytes(self):
        text = slurp(IN + "/picks/requests.jsonl")
        warns = []
        reqs = P.parse_requests(text, "requests.jsonl", warns)
        self.assertEqual((len(reqs), warns), (11, []))
        self.assertEqual("".join(P.request_line(r) for r in reqs), text)


class PicksUnits(unittest.TestCase):
    def test_request_line(self):
        a = add(" qza1", "manual:tester", "abc123")
        a.reason = "  hot \t news  "
        r = P.make_request(a, at("2026-12-14T21:00:00"))
        self.assertEqual(P.request_line(r),
                         '{"id": "20261214210000-QZA1-abc123", "ticker": "QZA1", "side": "long", "reason": "hot news", '
                         '"source": "manual:tester", "created": "2026-12-14T21:00:00", "expires": "day", '
                         '"expires_at": "2026-12-15T20:00:00", "size_factor": 1.0, "sessions": ["pre", "regular", '
                         '"post"], "priority": 5, "action": "add"}\n')
        f = add("QZP1", "finviz:afterhours_gainers", "000001")
        f.expires, f.sessions, f.size_factor = "post", "post", 0.55556
        g = P.make_request(f, at("2026-12-14T20:00:01"))
        self.assertEqual(g["priority"], P.FEED_PRIORITY)
        self.assertEqual(g["expires_at"], "2026-12-15T20:00:00")
        self.assertEqual(g["sessions"], ["post"])
        self.assertEqual(g["size_factor"], 0.5556)
        self.assertEqual(len(P.make_request(add("QZA1", "manual:t", ""), at("2026-12-14T21:00:00"))["id"]), 26)

    def test_bad_requests_are_refused(self):
        now = at("2026-12-14T21:00:00")

        def refused(a):
            try:
                P.make_request(a, now)
            except P.PickError:
                return True
            return False

        self.assertTrue(refused(add("A;B", "manual:t", "x")))
        self.assertTrue(refused(add("TOOLONGTICKER", "manual:t", "x")))
        self.assertTrue(refused(add("QZA1", "web:t", "x")))
        a = add("QZA1", "manual:t", "x")
        a.size_factor = 3.5
        self.assertTrue(refused(a))
        a.size_factor, a.priority = 1, 10
        self.assertTrue(refused(a))
        a.priority, a.sessions = None, "pre,night"
        self.assertTrue(refused(a))
        a.sessions, a.expires = "", "2026-12-14T20:00"
        self.assertTrue(refused(a))
        a.expires = "tomorrow"
        self.assertTrue(refused(a))
        a.expires, a.side = "day", "sideways"
        self.assertTrue(refused(a))
        a.side = "SHORT"
        self.assertFalse(refused(a))

    def test_manual_remove_keeps_the_feeds_out(self):
        reqs = [P.make_request(add("QZX1", "finviz:gainers", "000001"), at("2026-12-14T08:00:00"))]
        rm = P.RequestArgs(ticker="QZX1", action="remove", source="manual:tester", expires="regular",
                           id_suffix="000002")
        reqs.append(P.make_request(rm, at("2026-12-14T09:00:00")))
        reqs.append(P.make_request(add("QZX1", "finviz:gainers", "000003"), at("2026-12-14T10:00:00")))
        f = P.fold_state(reqs, at("2026-12-14T10:30:00"))
        self.assertEqual((f.picks, f.blocked), ([], {"QZX1": "2026-12-14T16:00:00"}))
        reqs.append(P.make_request(add("QZX1", "finviz:gainers", "000004"), at("2026-12-14T16:05:00")))
        reqs.append(P.make_request(add("QZX1", "manual:tester", "000005"), at("2026-12-14T16:01:00")))
        f = P.fold_state(reqs, at("2026-12-14T16:10:00"))
        self.assertEqual([p["id"] for p in f.picks], ["20261214160100-QZX1-000005"])
        self.assertEqual(f.blocked, {})
        frm = P.RequestArgs(ticker="QZX1", action="remove", source="finviz:gainers", expires="regular",
                            id_suffix="000006")
        reqs.append(P.make_request(frm, at("2026-12-14T16:20:00")))
        self.assertEqual(len(P.fold_state(reqs, at("2026-12-14T16:25:00")).picks), 1)
        two = [P.make_request(add("QZB1", "finviz:gainers", "1"), at("2026-12-14T08:00:00")),
               P.make_request(add("QZA1", "manual:t", "2"), at("2026-12-14T09:00:00"))]
        self.assertEqual(P.fold_state(two, at("2026-12-14T10:00:00")).picks[0]["ticker"], "QZA1")

    def test_times_and_session_ends(self):
        self.assertEqual(P.iso(at("2026-12-14T20:00:00-05:00")), "2026-12-14T20:00:00")
        self.assertEqual(P.iso(at("2026-12-15T01:00:00Z")), "2026-12-14T20:00:00")
        self.assertEqual(P.iso(at("2026-12-14T09:30")), "2026-12-14T09:30:00")
        self.assertEqual(P.iso(at("2026-12-14T09:30:05.250")), "2026-12-14T09:30:05")
        self.assertIsNone(P.parse_naive("2026-12-14X09:30"))
        self.assertIsNone(P.parse_naive("soon"))
        self.assertEqual(P.iso(P.session_end(at("2026-12-11T21:00:00"), "day")), "2026-12-14T20:00:00")
        self.assertEqual(P.iso(P.session_end(at("2026-12-24T21:00:00"), "pre")), "2026-12-28T09:30:00")
        if cal.is_early_close(cal.Date(2026, 11, 27)):
            self.assertEqual(P.iso(P.session_end(at("2026-11-27T10:00:00"), "regular")), "2026-11-27T13:00:00")

    def test_folder_append_and_expire(self):
        d = tempfile.mkdtemp(prefix="osa_picks_") + "/picks"
        try:
            a = add("QZA1", "manual:tester", "abc123")
            a.expires = "2026-12-14T21:30"
            doc = P.append(d, [P.make_request(a, at("2026-12-14T21:00:00"))], at("2026-12-14T21:00:00"))
            self.assertEqual(doc["counts"]["active"], 1)
            self.assertTrue(os.path.exists(P.active_path(d)))
            doc = P.write_active(d, at("2026-12-14T21:31:00"))
            self.assertEqual((doc["counts"]["active"], doc["counts"]["requests"]), (0, 1))
            with open(P.requests_path(d), "a") as f:
                f.write('not json\n{"action": "add"}\n')
            warns = []
            self.assertEqual(len(P.read_requests(d, warns)), 1)
            self.assertEqual(len(warns), 2)
            self.assertEqual(P.append(d, [], at("2026-12-14T21:31:00")), doc)
        finally:
            shutil.rmtree(os.path.dirname(d))

    def test_manual_source(self):
        self.assertEqual(P.manual_source("a b/c@d"), "manual:abc@d")
        self.assertEqual(P.manual_source("x" * 50), "manual:" + "x" * 40)



class PicksFeeds(unittest.TestCase):
    """The Finviz hot picks feed and the news hot path's picks (A196, A197), the engine's synthetic cases (its parity
    cases on recorded days are not shipped)."""

    def test_picks_finviz_feed_rules(self):
        from osa.data.lists import picks_feed as F
        d = tempfile.mkdtemp(prefix="osa_picks_feed_") + "/picks"
        self.addCleanup(shutil.rmtree, os.path.dirname(d), True)

        def g(t, change, price, volume):
            return F.Gainer(ticker=t, change=change, price=price, volume=volume)

        # ranked by change, the first of a repeated ticker, only gainers
        ranked = F.rank_gainers([g("bbb ", 0.30, 5, 1e6), g("AAA", 0.50, 5, 1e6), g("BBB", 0.90, 5, 1e6),
                                 g("DN", -0.1, 5, 1e6)])
        self.assertEqual(len(ranked), 2)
        self.assertEqual(ranked[0].ticker, "AAA")
        self.assertEqual(ranked[1].rank, 2)
        rules = F.FeedRules(max_=2, why_not=lambda x: "ETF not on the fast 3x list" if x.ticker == "ETFX" else "")
        # a manual pick and a manual remove are skipped and do not count; the change floor; the top 2 become picks
        m = add("MAN", "manual:tester", "000001")
        rm = P.RequestArgs(ticker="BLK", action="remove", source="manual:tester", id_suffix="000002")
        t0 = at("2026-12-14T10:00:00")
        P.append(d, [P.make_request(m, t0), P.make_request(rm, t0)], t0)
        top = F.rank_gainers([g("MAN", 0.9, 3, 2e6), g("BLK", 0.8, 3, 2e6), g("ETFX", 0.7, 3, 2e6),
                              g("ONE", 0.6, 3, 2e6), g("TWO", 0.5, 3, 2e6), g("LOW", 0.05, 3, 2e6)])
        o = F.feed(d, top, "regular", rules, at("2026-12-14T10:05:00"), "000003")
        self.assertEqual(o["written"], ["ONE", "TWO"])
        self.assertEqual(o["skipped"]["MAN"], "already a hot pick (manual:tester)")
        self.assertEqual(o["skipped"]["BLK"], "removed by hand")
        self.assertEqual(o["skipped"]["ETFX"], "ETF not on the fast 3x list")
        reqs = P.read_requests(d, None)
        self.assertEqual(P.request_line(reqs[2]),
                         '{"id": "20261214100500-ONE-000003", "ticker": "ONE", "side": "long", "reason": "Finviz '
                         'gainers #4: +60.0%, volume 2,000,000, $3.00", "source": "finviz:gainers", "created": '
                         '"2026-12-14T10:05:00", "expires": "regular", "expires_at": "2026-12-14T16:00:00", '
                         '"size_factor": 1.0, "sessions": ["regular"], "priority": 1, "action": "add"}\n')
        # the next run (top 3): ONE kept, TWO left the top (removed: the feed's own pick only), LOW under the floor
        rules.max = 3
        top = F.rank_gainers([g("ONE", 0.6, 3, 2e6), g("NEW", 0.4, 3, 2e6), g("LOW", 0.05, 3, 2e6)])
        o = F.feed(d, top, "regular", rules, at("2026-12-14T10:10:00"), "000004")
        self.assertEqual(o["kept"], ["ONE"])
        self.assertEqual(o["written"], ["NEW"])
        self.assertEqual(o["removed"], ["TWO"])
        self.assertEqual(o["skipped"]["LOW"], "change +5.0% under 10%")
        reqs = P.read_requests(d, None)
        self.assertEqual(P.request_line(reqs[-1]),
                         '{"id": "20261214101000-TWO-000004", "ticker": "TWO", "side": "long", "reason": "left the '
                         'Finviz top 3", "source": "finviz:gainers", "created": "2026-12-14T10:10:00", "expires": '
                         '"regular", "expires_at": "2026-12-14T16:00:00", "size_factor": 1.0, "sessions": ["pre", '
                         '"regular", "post"], "priority": 1, "action": "remove"}\n')
        f = P.fold_state(reqs, at("2026-12-14T10:11:00"))
        self.assertEqual({P.s_of(p, "ticker") for p in f.picks}, {"MAN", "ONE", "NEW"})
        # the screens per session; the switch files (off wins; default off)
        self.assertEqual(F.feed_screen("pre"), "premarket_gainers")
        self.assertEqual(F.feed_screen("post"), "afterhours_gainers")
        run = tempfile.mkdtemp(prefix="osa_picks_switch_")
        self.addCleanup(shutil.rmtree, run, True)
        self.assertFalse(F.feed_switch(run)[0])
        open(run + "/finviz_picks.on", "w").close()
        self.assertTrue(F.feed_switch(run)[0])
        open(run + "/finviz_picks.off", "w").close()
        self.assertEqual(F.feed_switch(run)[1], "finviz_picks.off")

    def test_hot_pick_line_and_the_budget_window(self):
        # the old OSA's `osa_sip_picks add SYM --reason R --expires day --user news_hot --priority 3`
        q = P.hot_pick("QZAB", "news hot UP: " + "x" * 300, "news_hot", at("2026-12-18T07:31:05"), "00a0b1")
        self.assertEqual(q["source"], "manual:news_hot")
        self.assertEqual(q["priority"], P.HOT_PICK_PRIORITY)
        self.assertEqual(len(q["reason"]), P.HOT_REASON_MAX)
        self.assertEqual(q["expires"], "day")
        reqs = [P.hot_pick("QZA%d" % i, "pm trigger", "pm_trigger", at("2026-12-18T04:02:%02d" % (10 + i)),
                           "00000%d" % i) for i in range(2)]
        self.assertEqual(P.adds_since(reqs, "manual:pm_trigger", at("2026-12-18T04:02:09"), 3600), 0)
        self.assertEqual(P.adds_since(reqs, "manual:pm_trigger", at("2026-12-18T04:02:11"), 3600), 2)
        self.assertEqual(P.adds_since(reqs, "manual:pm_trigger", at("2026-12-18T05:02:10"), 3600), 2)
        self.assertEqual(P.adds_since(reqs, "manual:pm_trigger", at("2026-12-18T05:02:11"), 3600), 1)
        self.assertEqual(P.adds_since(reqs, "manual:news_hot", at("2026-12-18T04:30:00"), 3600), 0)


if __name__ == "__main__":
    unittest.main()

# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news hot list (osa.data.news.hot_list, CHANGELOG A155, A197, A273, A474, A479) and the news hot pass's new
parts (A197 hot picks, A206 runners on the bus, A257 catalyst without subjects, A446 early close windows), on the
synthetic tests/fixtures/news/hot day. expected/hot_list_<at>.json and hot_list.txt: what the reference engine's
`news hot list --items DIR --facts FILE --at EPOCH --out FILE` wrote (make_goldens.sh)."""
import io
import json
import os
import time
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.lists import picks as P
from osa.data.news import hot_list as HL
from osa.data.news.hot import (FileMarket, defaults, detect_runners, fire_picks, fire_reason, gap_plan_reason,
                                load_facts, run_pass, runner_inputs, runner_spikes_sent, session_phase, store_catalyst,
                                window_of)
from tests.scen import REPO, scratch

FX = REPO + "/tests/fixtures/news/hot"


def slurp(p):
    return json_io.read_text(p) or ""


def utc(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(t)))


def entry(sym, rating, rule, title, pub, api):
    return {"key": "id:" + sym, "symbol": sym, "rating": rating, "rule": rule, "title": title, "apis": [api],
            "published": utc(pub)}


class HotList(unittest.TestCase):
    def test_equal_to_the_reference_on_the_recorded_store(self):
        want = slurp(FX + "/expected/hot_list.txt").splitlines(True)
        self.assertEqual(len(want), 3)
        for w in want:
            at = w.split(" ")[0]
            root = scratch("hot_list_ref")
            prod_root = scratch("hot_list_ref_prod_root")
            out, err = io.StringIO(), io.StringIO()
            saved = os.environ.pop("OSA_DATA", None)
            try:
                rc = HL.hot_list_main(prod_root, "", False, FX + "/items", FX + "/facts.json", root + "/hot_list.json",
                                      int(at), HL.WakePickSettings(), out, err)
            finally:
                if saved is not None:
                    os.environ["OSA_DATA"] = saved
            self.assertEqual("%s rc=%d %s" % (at, rc, out.getvalue().replace(root, "/data/osa_data")), w)
            self.assertEqual(slurp(root + "/hot_list.json"), slurp(FX + "/expected/hot_list_" + at + ".json"))

    def test_same_story(self):
        self.assertTrue(HL.same_story("Qzaa Wins Big Navy Contract For Drones", "QZAA wins big Navy contract for drones"))
        self.assertFalse(HL.same_story("Qzaa Wins Big Navy Contract", "Correction: Qzaa Wins Big Navy Contract"))
        self.assertFalse(HL.same_story("Qzaa", "Qzaa"))   # no word pairs
        self.assertTrue(HL.same_story("Qzaa wins navy contract", "Qzaa wins navy contract for drones and more ships"))
        self.assertFalse(HL.same_story("Qzaa wins navy contract for drones today", "Navy contract for drones goes to Qzaa"))

    def test_movers_and_the_moving_entry(self):
        root = scratch("hot_list_movers")
        now = cal.from_et(cal.parse_date("2026-12-14"), 8 * 60)
        json_io.atomic_write(root + "/news/hot/movers_1m.json",
                             json.dumps({"updated": float(now - 60), "phase": "pre",
                                         "movers": {"QZAA": {"day": 0.25, "dollars": 90000, "last": 2.5}}}))
        self.assertEqual(list(HL.load_movers(root, now)), ["QZAA"])
        self.assertEqual(HL.load_movers(root, now + 300), {})   # too old
        items = root + "/items"
        line = {"id": "a1", "symbols": ["QZAA"], "time": utc(now - 3 * 3600), "fetched": utc(now - 3 * 3600 + 30),
                "title": "Qzaa signs supply deal", "rating": "up_little", "rating_rule": "no rule (neutral)",
                "rating_conf": 0.3, "apis": ["alpaca"], "kind": "news", "tags": []}
        json_io.atomic_write(items + "/2026-12-14.jsonl", json.dumps(line) + "\n")
        facts = {"symbols": {"QZAA": {"price": 2.4, "avg_volume": 1000}}}
        self.assertEqual(HL.build_hot_list(items, facts, now)["items"], [])   # neutral, not moving: none
        doc = HL.build_hot_list(items, facts, now, HL.HotListSettings(), HL.load_movers(root, now))
        self.assertEqual(len(doc["items"]), 1)
        e = doc["items"][0]
        self.assertEqual((e["liquidity"], e["rating_after"], e["react"]), ("moving", "up_lot", True))
        self.assertEqual(e["check"]["verdict"], "upgrade")
        self.assertEqual(HL.news_feed_symbols(doc, now, 240), ["QZAA"])

    def test_wake_picks_follow_the_wake_rules(self):
        root = scratch("hot_list_picks")
        now = cal.from_et(cal.parse_date("2026-12-18"), 18 * 60 + 2, 42)
        doc = {"items": [entry("QZOL", "up_lot", "upgrade", "Old news", now - 46 * 60, "alpaca"),
                         entry("QZFN", "explode", "big deal", "Enrich only", now - 60, "finnhub"),
                         entry("QZWA", "up_little", "beat", "A reaction watch", now - 60, "alpaca"),
                         entry("QZDN", "dumped", "offering", "Down news", now - 60, "alpaca"),
                         entry("QZAA", "up_lot", "contract / launch", "Qzaa Breaks Ground On A New Plant", now - 120,
                               "benzinga")]}
        w, why = HL.load_wake_settings(root + "/no_osa_etc", REPO)
        self.assertEqual(why, "")
        self.assertEqual((len(w.enrich_apis), w.wake_max_age_min), (1, 45))
        bad = scratch("hot_list_settings")
        json_io.atomic_write(bad + "/etc/news_hot.json", '{"wake_pick": "yes"}')
        self.assertIsNone(HL.load_wake_settings(bad, REPO)[0])
        self.assertEqual(HL.wake_picks(root, doc, now, w, "2cfca6"), ["QZAA"])
        reqs = P.read_requests(root + "/picks")
        self.assertEqual(len(reqs), 1)
        self.assertEqual(P.request_line(reqs[0]),
                         '{"id": "20261218180242-QZAA-2cfca6", "ticker": "QZAA", "side": "long", "reason": '
                         '"news hot up_lot: Qzaa Breaks Ground On A New Plant", "source": "manual:news_hot", '
                         '"created": "2026-12-18T18:02:42", "expires": "day", "expires_at": "2026-12-18T20:00:00", '
                         '"size_factor": 1.0, "sessions": ["pre", "regular", "post"], "priority": 3, "action": "add"}\n')
        logged, _ = json_io.read_jsonl(root + "/news/hot/wake_picks.jsonl")
        self.assertEqual([(l["symbol"], l["event_time"], l["check"]) for l in logged],
                         [("QZAA", doc["items"][4]["published"], "unchecked")])
        self.assertEqual(HL.wake_picks(root, doc, now + 60, w), [])   # once a day per symbol and rule
        self.assertEqual(slurp(root + "/news/hot/wake_dedupe.json"),
                         '{"day": "2026-12-18", "woken": {"QZAA|contract / launch": 2}}')
        doc["items"][4]["rating"] = "explode"   # the score rose
        self.assertEqual(len(HL.wake_picks(root, doc, now + 120, w)), 1)
        # news of the closed market is aged from 04:00: a 03:00 item is fresh at 04:30, not at 04:46
        r2 = scratch("hot_list_picks_open")
        opn = cal.from_et(cal.parse_date("2026-12-18"), 4 * 60)
        night = {"items": [entry("QZNT", "up_lot", "upgrade", "Overnight news", opn - 3600, "alpaca")]}
        self.assertEqual(HL.wake_picks(r2, night, opn - 60), [])
        self.assertEqual(HL.wake_picks(r2, night, opn + 46 * 60), [])
        self.assertEqual(len(HL.wake_picks(r2, night, opn + 30 * 60)), 1)
        d = HL.WakePickSettings()
        self.assertFalse(HL.in_fast_window(cal.from_et(cal.parse_date("2026-12-18"), 20 * 60), d))
        self.assertFalse(HL.in_fast_window(cal.from_et(cal.parse_date("2026-12-19"), 10 * 60), d))   # a Saturday
        self.assertTrue(HL.in_fast_window(cal.from_et(cal.parse_date("2026-12-18"), 4 * 60), d))
        self.assertTrue(HL.in_fast_window(cal.from_et(cal.parse_date("2026-12-24"), 16 * 60 + 59), d))   # 13:00 close
        self.assertFalse(HL.in_fast_window(cal.from_et(cal.parse_date("2026-12-24"), 17 * 60), d))
        off = HL.load_wake_settings(root + "/no_osa_etc", REPO)[0]
        off.wake_pick = False
        r3 = scratch("hot_list_picks_off")
        self.assertEqual(HL.wake_picks(r3, doc, now, off), [])
        self.assertFalse(os.path.exists(r3 + "/picks"))

    def test_a479_stocks_in_the_news_go_to_the_feed(self):
        now = cal.parse_time("2026-12-22T15:00:00Z")

        def e(sym, rating, at):
            return {"symbol": sym, "rating": rating, "published": at}
        doc = {"items": [e("QZAA", "up_lot", "2026-12-22T14:59:00Z"), e("QZBB", "up_little", "2026-12-22T14:58:00Z"),
                         e("QZCC", "dumped", "2026-12-22T14:00:00Z"), e("QZAA", "explode", "2026-12-22T13:30:00Z"),
                         e("QZOL", "explode", "2026-12-22T12:00:00Z")]}
        m = e("QZMV", "up_little", "2026-12-22T14:00:00Z")
        m["rating_after"] = "up_lot"
        doc["items"].append(m)
        self.assertEqual(HL.news_feed_symbols(doc, now), ["QZAA", "QZCC", "QZMV"])
        self.assertEqual(len(HL.news_feed_symbols(doc, now, 120, 1)), 1)
        self.assertEqual(HL.news_feed_symbols(None, now), [])
        prod_root = scratch("a479")
        self.assertTrue(HL.write_news_symbols(prod_root, ["QZAA"]))
        self.assertEqual(slurp(prod_root + "/var/news/news_symbols.json"),
                         '{\n "schema": "news_symbols/1",\n "symbols": [\n  "QZAA"\n ]\n}\n')

    def test_live_is_refused_without_the_job(self):
        prod_root = scratch("hot_list_live")
        err = io.StringIO()
        self.assertEqual(HL.hot_list_main(prod_root, prod_root + "/etc/jobs.json", True, "", "", "", 0, None, io.StringIO(), err), 2)
        self.assertIn("refused", err.getvalue())


class HotPass(unittest.TestCase):
    def test_a446_early_close_windows(self):
        half, whole = cal.parse_date("2026-12-24"), cal.parse_date("2026-12-23")
        w = "04:00-09:30,09:30-16:00,16:00-20:00"
        self.assertEqual(window_of(w, 12 * 60 + 59, half), "regular")
        self.assertEqual(window_of(w, 13 * 60, half), "post")
        self.assertEqual(window_of(w, 16 * 60 + 59, half), "post")
        self.assertEqual(window_of(w, 17 * 60, half), "")
        self.assertEqual(window_of(w, 13 * 60, whole), "regular")
        self.assertEqual(window_of(w, 19 * 60, whole), "post")
        self.assertEqual(session_phase(cal.from_et(half, 13 * 60 + 5)), "post")
        self.assertEqual(session_phase(cal.from_et(whole, 13 * 60 + 5)), "regular")

    def test_runners_go_on_the_bus_once_a_day(self):   # A206
        root = scratch("hot_runner_bus")
        m = FileMarket(FX + "/bars", FX + "/snapshots", FX + "/assets.json")
        facts = load_facts(FX + "/facts.json")
        at = 1797296368.29685
        now = int(at)
        doc = detect_runners(root, runner_inputs(FX + "/items", now, {}), facts, {}, m, at)
        want = {x["Ticker"] for x in doc["runners"]}
        self.assertTrue(want)

        def spikes():
            ev, _ = json_io.read_jsonl(root + "/news/bus/events.jsonl")
            v = []
            for l in ev:
                if l["kind"] == "spike" and l["source"] == "runner_detector":
                    self.assertEqual(l["rating"], "runner")
                    self.assertEqual(l["title"], l["symbols"][0] + ": a runner (volume and price spike)")
                    v.append(l["symbols"][0])
            return v
        first = spikes()
        self.assertEqual((set(first), len(first)), (want, len(want)))
        self.assertEqual(first[0], doc["runners"][0]["Ticker"])
        detect_runners(root, runner_inputs(FX + "/items", now + 60, {}), facts, {}, m, at + 60)
        self.assertEqual(len(spikes()), len(want))
        self.assertEqual(runner_spikes_sent(root, now), want)
        self.assertEqual(runner_spikes_sent(root, now + 86400), set())
        quiet = scratch("hot_runner_bus_off")
        detect_runners(quiet, runner_inputs(FX + "/items", now, {}), facts, {}, m, at, False)
        self.assertFalse(os.path.exists(quiet + "/news/bus/events.jsonl"))

    def test_fire_picks_budget_and_reasons(self):
        cfg = defaults()
        fires = [{"symbol": "QZ%02d" % i, "recent": 0.06, "day": 0.12, "ratio": 11.8, "recent_dollars": 25000 + i,
                  "phase": "pre"} for i in range(8)]
        got = fire_picks(fires, cfg, 0)
        self.assertEqual([s for s, _ in got], ["QZ07", "QZ06", "QZ05", "QZ04", "QZ03"])   # the best 5 by dollars
        self.assertEqual(got[0][1], "1-min trigger: QZ07 +6% in 10 min (+12% on the day) on 11.8x volume, $25K traded")
        self.assertEqual(got[0][1], fire_reason(fires[7], cfg))
        self.assertEqual(len(fire_picks(fires, cfg, 28)), 2)   # 30 an hour
        self.assertEqual(fire_picks(fires[:1], cfg, 30), [])
        post = dict(fires[0], phase="post")
        self.assertEqual(fire_picks([post], cfg, 0), [])
        off = dict(cfg, pm_pick=False)
        self.assertEqual(fire_picks(fires, off, 0), [])
        r = {"score": 6.2, "after_hours": 1.62, "overnight": 1.52, "premarket": 0.52, "dollars": 12.6e6,
             "float": 3.7e6, "catalyst": {"title": "Qzaa wins a contract"}}
        self.assertEqual(gap_plan_reason(1, r), "gap plan #1 (score 6.2): AH +162%, overnight +152%, 04:00 +52%, "
                                                "$12.6M, float 3.7M, news: Qzaa wins a contract")

    def test_minute_passes_write_the_hot_picks(self):
        root, plain = scratch("hot_picks"), scratch("hot_no_picks")
        m = FileMarket(FX + "/bars", FX + "/snapshots", FX + "/assets.json")
        facts = load_facts(FX + "/facts.json")
        cfg = defaults()
        cfg["pm_max_picks_per_hour"] = 4
        fires = picked = 0
        for p in json.loads(slurp(FX + "/passes.json")):
            if p["kind"] != "minute":
                continue
            now = int(p["at"])
            if cal.to_et(now).date.d != 14:
                continue   # the premarket passes

            def cat(sym, since, now=now):
                return store_catalyst(FX + "/items", sym, since, now)

            def flt(sym):
                f = facts.get(sym)
                x = f.get("float_shares") if isinstance(f, dict) else None
                return float(x) if isinstance(x, (int, float)) else 0.0
            r = run_pass(root, now, cfg, "minute", m, cat, flt, False, True)
            self.assertEqual((r.error, r.picks_error), ("", ""))
            fires += len(r.triggers)
            moving = json.loads(slurp(root + "/news/hot/movers_1m.json"))   # A474
            self.assertEqual((moving["movers"], moving["updated"], moving["phase"]), (r.movers, float(now), r.phase))
            picked += len(r.picks)
            run_pass(plain, now, cfg, "minute", m, cat, flt, False, False)
        self.assertFalse(os.path.exists(plain + "/picks"))
        reqs = P.read_requests(root + "/picks")
        self.assertEqual(len(reqs), picked)
        trig = sum(1 for q in reqs if q["source"] == "manual:pm_trigger")
        gap = sum(1 for q in reqs if q["source"] == "manual:gap_plan")
        for q in reqs:
            self.assertEqual((q["priority"], q["expires_at"]), (3, "2026-12-14T20:00:00"))
        plan = json.loads(slurp(root + "/news/hot/gap_plan/2026-12-14.json"))
        self.assertEqual(gap, len(plan["top"]))
        self.assertTrue(0 < trig < fires)
        for q in reqs:
            if q["source"] == "manual:pm_trigger":
                self.assertLessEqual(P.adds_since(reqs, "manual:pm_trigger", P.parse_naive(q["created"]), 3600), 4)
        self.assertTrue(os.path.exists(root + "/picks/active.json"))

    def test_a257_catalyst_without_subjects(self):
        items = scratch("hot_a257") + "/items"
        now = cal.parse_time("2026-12-23T02:00:00Z")
        own = {"id": "b1", "symbols": ["QZPG"], "time": "2026-12-22T13:00:00Z", "fetched": "2026-12-22T13:00:30Z",
               "title": "Qzpg (QZPG) Stock Soars 19.4% in Premarket Trading", "rating": "up_lot",
               "rating_rule": "stock soars", "rating_conf": 0.8, "apis": ["alpaca"], "kind": "news", "subjects": []}
        roundup = dict(own, id="b2", symbols=["QZPG", "QZA1", "QZA2", "QZA3", "QZA4", "QZXX"],
                       title="10 stocks moving in Monday's pre-market session", rating="up_little",
                       rating_rule="no rule (neutral)")
        json_io.atomic_write(items + "/2026-12-22.jsonl", json.dumps(own) + "\n" + json.dumps(roundup) + "\n")
        p = store_catalyst(items, "QZPG", "2026-12-21T00:00:00Z", now)
        self.assertEqual(p["score"], 3.0)
        self.assertIn("Qzpg", p["title"])
        self.assertEqual(store_catalyst(items, "QZXX", "2026-12-21T00:00:00Z", now)["score"], 0.0)


if __name__ == "__main__":
    unittest.main()

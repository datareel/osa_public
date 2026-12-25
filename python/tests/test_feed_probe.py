# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The daily feed probe (osa.data.feed_probe), the twin of the engine's osa_prod/cpp/tests/test_feed_probe.cpp.

The engine asks each feed once over a stub HTTP; the twin asks no provider at all: it judges SAVED ANSWERS (one
<feed>.json per feed in a folder), so every case here writes the answers the engine's stub would have produced and
checks the same verdicts:
  - every chain feed (provider and supplement) is covered by exactly one probe row, every news source, e-mail and the
    Level 2 read have their row;
  - a paid primary that fails is a FAIL even when its backup answers; a free backup that fails is a WARN; a chain's
    only provider failing is a FAIL; a slow paid answer is a WARN that still serves its chain;
  - the Level 2 row: SKIP when its saved answer says skip (the switch off), PASS on an answer, FAIL when it fails;
  - a feed disabled in etc/feeds.json is SKIP "disabled: <reason>", its saved answer never read; the service lines;
  - a FAIL raises feed_probe:<day> (error) on the one alert path; a clean run raises nothing;
  - held: every row SKIP, no alert; the command is held while old_osa owns the feeds (exit 0, the file says held),
    and refuses without --answers (the twin never asks a provider)."""
import contextlib
import io
import json
import os
import unittest
from unittest import mock

from osa.calendar import market as cal
from osa.cli import osa_services
from osa.data import feed_probe as fp
from osa.data import provider_chain as pc
from osa.data.news.sources import source_names

from .scen import REPO, scratch

NOW = cal.from_et(cal.parse_date("2026-12-15"), 8 * 60 + 55)


def repo_providers():
    cfg, errs = pc.load_providers_file(os.path.join(REPO, "etc", "providers.json"))
    assert cfg is not None, errs
    return cfg


def answers(name, rule):
    """a folder of saved answers: rule(row) -> the answer dict (None = no file) for every row of the repo's plan"""
    d = scratch(name)
    cfg = repo_providers()
    for r in fp.plan_probes(cfg, source_names()):
        a = rule(r)
        if a is not None:
            with open(os.path.join(d, r.feed + ".json"), "w") as f:
                json.dump(a, f)
    return d


def ok(ms=120):
    return {"answered": True, "http": 200, "latency_ms": ms, "requests": 1}


def bad(http, reason):
    return {"answered": False, "http": http, "latency_ms": 50, "requests": 1, "reason": reason}


def row_of(run, feed):
    for r in run["rows"]:
        if r["feed"] == feed:
            return r
    return None


class FeedProbe(unittest.TestCase):
    def test_every_chain_feed_gets_exactly_one_probe(self):
        cfg = repo_providers()
        plan = fp.plan_probes(cfg, source_names())
        covered, feeds = {}, set()
        for r in plan:
            self.assertNotIn(r.feed, feeds)   # a feed once
            feeds.add(r.feed)
            for c in r.covers:
                covered[c] = covered.get(c, 0) + 1
            self.assertNotEqual(r.kind, "none")   # the repo's chains have a probe for every feed
        for svc, c in cfg.services.items():
            for p in c.chain:
                self.assertEqual(covered.get(svc + ":" + p.name), 1, svc + ":" + p.name)
            for s in c.supplements:
                self.assertEqual(covered.get(svc + ":" + s), 1, svc + ":" + s)
        for s in source_names():
            self.assertIn(s, feeds)
        self.assertIn("email", feeds)
        self.assertIn("level2_depth", feeds)
        # a run: each row reports the one request of its saved answer
        prod_root = scratch("fp_once")
        d = answers("fp_once_ans", lambda r: ok())
        run = fp.run_probes(cfg, plan, prod_root, NOW, d)
        for r in run["rows"]:
            self.assertEqual(r["requests"], 1, r["feed"])
            self.assertEqual(r["status"], "PASS", r["feed"])
        self.assertEqual(run["verdict"], "PASS")
        self.assertEqual(run["schema"], "feed_probe/1")
        self.assertEqual(run["run"], "0855")

    def test_paid_first_fail_logic(self):
        cfg = repo_providers()
        prod_root = scratch("fp_paid")

        def rule(r):
            if r.feed == "alpaca_sip":
                return bad(500, "HTTP 500")   # the paid SIP feed is down
            if r.feed == "calendar_finnhub":
                return bad(0, "timed out")    # the calendar chain's only provider
            if r.feed == "yfinance":
                return bad(200, "not the answer")
            return ok()

        run = fp.run_probes(cfg, fp.plan_probes(cfg, source_names()), prod_root, NOW, answers("fp_paid_ans", rule))
        sip, iex, yf = row_of(run, "alpaca_sip"), row_of(run, "alpaca_iex"), row_of(run, "yfinance")
        self.assertEqual(sip["status"], "FAIL")
        self.assertIn("paid feed failed: HTTP 500", sip["reason"])
        self.assertEqual(iex["status"], "PASS")
        self.assertEqual(yf["status"], "WARN")   # a free backup: a WARN, not a FAIL
        q = run["services"]["quotes"]
        self.assertEqual(q["level"], "FAIL")
        self.assertEqual(q["answered_by"], "alpaca_iex")
        self.assertIn("answered only through its backup alpaca_iex", q["reason"])
        self.assertEqual(row_of(run, "calendar_finnhub")["status"], "FAIL")
        self.assertIn("the chain's only provider failed: ", row_of(run, "calendar_finnhub")["reason"])
        self.assertEqual(run["services"]["calendar"]["level"], "FAIL")
        self.assertEqual(run["verdict"], "FAIL")
        self.assertGreaterEqual(run["counts"]["fail"], 2)
        self.assertIn("backup failed: ", yf["reason"])
        # every paid feed answering: the quotes chain passes
        run2 = fp.run_probes(cfg, fp.plan_probes(cfg, source_names()), prod_root, NOW,
                             answers("fp_paid_ok", lambda r: ok()))
        self.assertEqual(row_of(run2, "alpaca_sip")["status"], "PASS")
        self.assertEqual(run2["services"]["quotes"]["level"], "PASS")
        # a slow paid answer is a WARN, still an answer for its chain
        run3 = fp.run_probes(cfg, fp.plan_probes(cfg, source_names()), prod_root, NOW,
                             answers("fp_paid_slow", lambda r: ok(20000)))
        self.assertEqual(row_of(run3, "alpaca_sip")["status"], "WARN")
        self.assertIn("slow", row_of(run3, "alpaca_sip")["reason"])
        self.assertEqual(run3["services"]["quotes"]["level"], "PASS")

    def test_level2_skip_when_switch_off(self):
        cfg = pc.ProvidersConfig()   # no chain: only the extra rows
        prod_root = scratch("fp_depth")
        plan = fp.plan_probes(cfg, [], email=False, depth=True)
        self.assertEqual(len(plan), 1)
        d = scratch("fp_depth_ans")

        def put(a):
            with open(os.path.join(d, "level2_depth.json"), "w") as f:
                json.dump(a, f)

        # the switch off: the saved answer is a skip, no request
        put({"skip": True, "requests": 0, "reason": "the depth switch is off"})
        run = fp.run_probes(cfg, fp.plan_probes(cfg, [], False, True), prod_root, NOW, d)
        self.assertEqual(run["rows"][0]["status"], "SKIP")
        self.assertIn("switch is off", run["rows"][0]["reason"])
        self.assertEqual(run["rows"][0]["requests"], 0)
        self.assertEqual(run["rows"][0]["latency_ms"], -1)
        put(ok())
        run = fp.run_probes(cfg, fp.plan_probes(cfg, [], False, True), prod_root, NOW, d)
        self.assertEqual(run["rows"][0]["status"], "PASS")
        put(bad(401, "UNAUTHORIZED"))
        run = fp.run_probes(cfg, fp.plan_probes(cfg, [], False, True), prod_root, NOW, d)
        self.assertEqual(run["rows"][0]["status"], "FAIL")   # a paid read
        self.assertIn("paid feed failed: UNAUTHORIZED", run["rows"][0]["reason"])

    def test_disabled_feeds_are_skipped_not_probed(self):
        prod_root = scratch("fp_disabled")
        with open(os.path.join(REPO, "etc", "feeds.json")) as f:
            reg = json.load(f)
        off = {"market/finviz_elite", "market/alpaca_sip", "market/alpaca_contracts", "market/ooa_opra",
               "market/yfinance_options", "news/benzinga", "news/email", "market/webull_l2"}
        for e in reg["feeds"]:
            if e["stack"] + "/" + e["name"] in off:
                e["enabled"] = False
                e["reason"] = "plan cancelled"
        os.makedirs(os.path.join(prod_root, "etc"))
        with open(os.path.join(prod_root, "etc", "feeds.json"), "w") as f:
            json.dump(reg, f)
        cfg = repo_providers()
        # a disabled feed's saved answer would PASS; it is never read
        run = fp.run_probes(cfg, fp.plan_probes(cfg, source_names()), prod_root, NOW, answers("fp_dis_ans", lambda r: ok()))
        for feed in ("finviz_elite", "alpaca_contracts", "ooa_opra", "yfinance_options", "benzinga", "email", "level2_depth"):
            r = row_of(run, feed)
            self.assertIsNotNone(r, feed)
            self.assertEqual(r["status"], "SKIP", feed)
            self.assertTrue(r["reason"].startswith("disabled: "), r["reason"])
            self.assertIn("plan cancelled", r["reason"])
            self.assertEqual(r["requests"], 0)
        sv = run["services"]
        self.assertEqual(sv["options"]["level"], "DISABLED")
        self.assertEqual(sv["screener"]["level"], "FAIL")
        self.assertIn("every paid provider is disabled", sv["screener"]["reason"])
        self.assertEqual(sv["screener"]["primary"], "nasdaq_screener")
        self.assertEqual(sv["fundamentals"]["level"], "FAIL")
        self.assertEqual(sv["news"]["level"], "PASS")
        self.assertEqual(sv["news"]["disabled"], ["benzinga"])

    def test_email_row(self):
        # the engine's read-only IMAP probe (EXAMINE + one SEARCH) has no twin: the twin judges its saved answer
        cfg = pc.ProvidersConfig()
        prod_root = scratch("fp_mail")
        d = scratch("fp_mail_ans")
        plan = fp.plan_probes(cfg, [], True, False)
        self.assertEqual([r.feed for r in plan], ["email"])
        with open(os.path.join(d, "email.json"), "w") as f:
            json.dump({"answered": True, "requests": 1, "latency_ms": 10, "reason": "nothing marked or moved"}, f)
        run = fp.run_probes(cfg, plan, prod_root, NOW, d)
        self.assertEqual(run["rows"][0]["status"], "PASS")
        self.assertIn("nothing marked or moved", run["rows"][0]["reason"])
        with open(os.path.join(d, "email.json"), "w") as f:
            json.dump({"answered": False, "requests": 1, "reason": "IMAP login refused for key record alerts/mail"}, f)
        run = fp.run_probes(cfg, fp.plan_probes(cfg, [], True, False), prod_root, NOW, d)
        self.assertEqual(run["rows"][0]["status"], "WARN")   # a free source
        self.assertIn("IMAP login", run["rows"][0]["reason"])
        # no saved answer: a WARN row, never left out
        os.remove(os.path.join(d, "email.json"))
        run = fp.run_probes(cfg, fp.plan_probes(cfg, [], True, False), prod_root, NOW, d)
        self.assertEqual(run["rows"][0]["status"], "WARN")
        self.assertIn("no saved answer", run["rows"][0]["reason"])

    def test_probe_alerts(self):
        cfg = repo_providers()
        prod_root = scratch("fp_alert")
        none = pc.ProvidersConfig()
        d = scratch("fp_alert_depth")
        with open(os.path.join(d, "level2_depth.json"), "w") as f:
            json.dump(ok(), f)
        good = fp.run_probes(none, fp.plan_probes(none, [], False, True), prod_root, NOW, d)
        self.assertEqual(good["verdict"], "PASS")
        self.assertEqual(fp.write_probe(prod_root, good), (True, ""))
        self.assertTrue(os.path.exists(fp.probe_path(prod_root, good["day"])))
        self.assertFalse(os.path.exists(os.path.join(prod_root, "var", "alerts.jsonl")))
        # the paid SIP feed down
        badrun = fp.run_probes(cfg, fp.plan_probes(cfg, source_names()), prod_root, NOW, answers(
            "fp_alert_ans", lambda r: bad(403, "HTTP 403") if r.feed == "alpaca_sip" else ok()))
        self.assertEqual(badrun["verdict"], "FAIL")
        self.assertEqual(fp.write_probe(prod_root, badrun), (True, ""))
        with open(os.path.join(prod_root, "var", "alerts.jsonl")) as f:
            al = [json.loads(x) for x in f if x.strip()]
        self.assertEqual(len(al), 1)
        self.assertEqual(al[0]["key"], "feed_probe:" + badrun["day"])
        self.assertEqual(al[0]["level"], "error")
        self.assertIn("alpaca_sip (paid feed failed: HTTP 403", al[0]["text"])
        self.assertIn("feed probe 08:55 FAIL: ", al[0]["text"])
        with open(fp.probe_path(prod_root, badrun["day"])) as f:
            back = json.load(f)
        self.assertEqual(back["schema"], "feed_probe/1")
        self.assertEqual(back["counts"]["fail"], badrun["counts"]["fail"])

    def test_held_runs_nothing(self):
        cfg = repo_providers()
        prod_root = scratch("fp_held")
        run = fp.run_probes(cfg, fp.plan_probes(cfg, source_names()), prod_root, NOW, answers("fp_held_ans", lambda r: ok()),
                            held="old_osa owns the feeds")
        self.assertEqual(run["verdict"], "HELD")
        for r in run["rows"]:
            self.assertEqual(r["status"], "SKIP")
            self.assertEqual(r["requests"], 0)
        for s in run["services"].values():
            self.assertEqual(s["level"], "HELD")
        self.assertEqual(fp.write_probe(prod_root, run), (True, ""))
        self.assertFalse(os.path.exists(os.path.join(prod_root, "var", "alerts.jsonl")))


class FeedProbeCli(unittest.TestCase):
    def _run(self, prod_root, argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": prod_root}), contextlib.redirect_stderr(err):
            rc = osa_services.main(["providers", "check", "--probe"] + argv, out)
        return rc, out.getvalue(), err.getvalue()

    def test_cli_held_without_takeover(self):
        prod_root = scratch("fp_cli")
        d = answers("fp_cli_ans", lambda r: ok())
        rc, out, err = self._run(prod_root, ["--answers", d, "--now", str(NOW)])
        self.assertEqual(rc, 0, out + err)
        self.assertIn("feed probe held", err)
        with open(fp.probe_path(prod_root, "2026-12-15")) as f:
            j = json.load(f)
        self.assertTrue(j["held"])
        self.assertEqual(j["verdict"], "HELD")
        self.assertGreater(j["counts"]["skip"], 20)

    def test_cli_needs_saved_answers(self):
        prod_root = scratch("fp_cli_noans")
        rc, _out, err = self._run(prod_root, [])
        self.assertEqual(rc, 64)
        self.assertIn("the twin asks no provider", err)
        rc, _out, _err = self._run(prod_root, ["--answers", os.path.join(prod_root, "missing")])
        self.assertEqual(rc, 2)

    def test_cli_judges_when_the_twin_owns_the_feeds(self):
        prod_root = scratch("fp_cli_owner")
        os.makedirs(os.path.join(prod_root, "etc"))
        with open(os.path.join(prod_root, "etc", "feeds_owner.json"), "w") as f:
            json.dump({"schema": "feeds_owner/1", "owner": "osa_public"}, f)
        with open(os.path.join(REPO, "etc", "jobs.json")) as f:
            jobs = json.load(f)
        found = False
        for j in jobs.get("jobs", []):
            if j.get("name") == "feed_probe":
                # the repo ships it not_in_build (enabled false, refused by the scheduler): a developer's own
                # jobs.json that enables it is what the probe's guard reads
                j.pop("not_in_build", None)
                j["enabled"] = True
                found = True
        if not found:
            self.skipTest("etc/jobs.json has no feed_probe job")
        with open(os.path.join(prod_root, "etc", "jobs.json"), "w") as f:
            json.dump(jobs, f)
        d = answers("fp_cli_owner_ans", lambda r: bad(500, "HTTP 500") if r.feed == "alpaca_sip" else ok())
        rc, out, err = self._run(prod_root, ["--answers", d, "--now", str(NOW)])
        self.assertEqual(rc, 1, out + err)
        self.assertIn("verdict FAIL", out)
        with open(os.path.join(prod_root, "var", "alerts.jsonl")) as f:
            self.assertIn("feed_probe:2026-12-15", f.read())


if __name__ == "__main__":
    unittest.main()

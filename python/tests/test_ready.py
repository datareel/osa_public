# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""`osa ready`, the daily readiness check: a pass and a fail case for every check the twin runs, the service status
rules (a paid fallback FAIL, a free fallback WARN, a stale file FAIL), the feeds owner rule, the PROD core's entries
held after a FAIL (from that run on) and dev cores not held. Every data root is a scratch folder; nothing is
fetched, no process is started, no key is read."""
import fcntl
import json
import os
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.types import Side, px
from osa.broker.broker import OrderIntent, OrderType, Purpose
from osa.cores.regime import Regime
from osa.ready import ready as R
from osa.report import daily_report as D
from osa.report.ready_guard import read_ready_block, read_ready_latest, ready_guards_for, ready_line
from osa.trading.session import EntryGuard, Session
from tests import scen
from tests.scen import REPO, scratch


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def touch_at(path, t):
    os.utime(path, (t, t))


def T(hh, mm):
    return scen.at(hh, mm)   # Friday 2026-12-11, a trading day


def make_core(prod_root, name, extra=None, src="public"):
    j = json_io.read_json(os.path.join(REPO, "cores", src, "core.json"))[0]
    j["name"] = name
    j.update(extra or {})
    put(prod_root + "/cores/" + name + "/core.json", json.dumps(j, indent=2) + "\n")


PLAN_HEAD = ("Ticker,Session_Day,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,"
             "Day_Trade_Score,Direction\n")


class Root:
    """A data root that passes everything that can pass at 09:00 on 12/11: two cores (p = PROD, d = dev), the repo's
    jobs.json (all disabled) and ready.json, the regime kept, fresh bars, plan rows for today, news, the options feed,
    yesterday's report, a manager lock held by this test with a fresh status."""

    def __init__(self, name, now=None):
        now = T(9, 0) if now is None else now
        self.base = scratch("ready_" + name)
        self.prod_root, self.osa, self.ooa = self.base + "/prod_root", self.base + "/osa", self.base + "/ooa"
        self.lock_fd = -1
        make_core(self.prod_root, "p", {"osa_core": "x"})
        make_core(self.prod_root, "d", {"osa_core": "x"})
        put(self.prod_root + "/cores/registry.json", '{"production": "p"}\n')
        put(self.prod_root + "/etc/jobs.json", json_io.read_text(os.path.join(REPO, "etc/jobs.json")))
        put(self.prod_root + "/etc/ready.json", json_io.read_text(os.path.join(REPO, "etc/ready.json")))
        put(self.prod_root + "/regime/2026-12-11.json",
            json.dumps(Regime("bull", "2026-12-11", why="SPY over its 20 day average").to_json()))
        put(self.osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json", "[]")
        touch_at(self.osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json", now - 120)
        put(self.osa + "/var/osa_sip/cache/bars1m/2026-12-10/AAA.json", "[]")
        put(self.osa + "/cores/x/screeners/sip/reports/sip_daytrade_top10.csv",
            PLAN_HEAD + "AAA,2026-12-11,10.00,,9.50,11.00,12.00,2,50,Bullish\n")
        put(self.osa + "/db/news/store/2026-12-11/news.jsonl", "{}\n")
        touch_at(self.osa + "/db/news/store/2026-12-11/news.jsonl", now - 300)
        put(self.ooa + "/feed/options/latest.json", '{"schema": "ooa_shared_options_latest/1", "day": "2026-12-10"}')
        put(self.prod_root + "/cores/p/2026-12-10/summary.json", "{}")
        put(self.prod_root + "/reports/report_2026-12-10.json", '{"day": "2026-12-10", "cores": {"p": {}, "d": {}}}')
        self.manager(now)

    def close(self):
        self.stop_manager()

    def manager(self, now):
        put(self.prod_root + "/var/manager.pid", "%d\n" % os.getpid())
        put(self.prod_root + "/var/manager_status.json",
            json.dumps({"time": cal.et_iso(now - 5), "jobs_error": "", "health": {"flags": []}}))
        if self.lock_fd < 0:
            self.lock_fd = os.open(self.prod_root + "/var/manager.lock", os.O_CREAT | os.O_RDWR, 0o644)
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def stop_manager(self):
        if self.lock_fd >= 0:
            os.close(self.lock_fd)
        self.lock_fd = -1

    def jobs_enable(self, names):
        j = json_io.read_json(self.prod_root + "/etc/jobs.json")[0]
        for x in j["jobs"]:
            if x.get("name") in names:
                x["enabled"] = True
                x.pop("not_in_build", None)   # as a build that has the command (the fetcher rule's own test)
        put(self.prod_root + "/etc/jobs.json", json.dumps(j, indent=1))

    def ready_config(self, edit):
        j = json_io.read_json(self.prod_root + "/etc/ready.json")[0]
        edit(j)
        put(self.prod_root + "/etc/ready.json", json.dumps(j, indent=1))

    def opts(self, now=None):
        return R.ReadyOptions(self.prod_root, self.osa, self.ooa, REPO, T(9, 0) if now is None else now)


def row(run, id_):
    for r in run["checks"]:
        if r.get("id") == id_:
            return r
    return None


def st(run, id_):
    r = row(run, id_)
    return r["status"] if r else "(no row)"


class ReadyTest(unittest.TestCase):
    def root(self, name, now=None):
        r = Root(name, now)
        self.addCleanup(r.close)
        return r

    # ---------------- the config ----------------

    def test_repo_config_loads_and_bad_keys_are_refused(self):
        j = json_io.read_json(os.path.join(REPO, "etc/ready.json"))[0]
        c, errs = R.load_ready_config(j)
        self.assertEqual(errs, [])
        self.assertGreaterEqual(len(c.providers), 5)
        self.assertTrue(c.providers[0].paid)   # paid first
        self.assertEqual(c.services["news"].interval_sec, 300)   # A156
        bad = dict(j, live_probe=True)   # a typo
        self.assertIsNone(R.load_ready_config(bad)[0])
        bad2 = json.loads(json.dumps(j))
        bad2["providers"][0]["backup"] = ["nobody"]
        self.assertIsNone(R.load_ready_config(bad2)[0])
        # the engine's provider keys (one file for both code bases) are accepted and ignored; a typo is not
        ok3 = json.loads(json.dumps(j))
        ok3["providers"][0]["keys"] = [{"name": "SOME_TOKEN"}]
        self.assertEqual(R.load_ready_config(ok3)[1], [])
        bad3 = json.loads(json.dumps(j))
        bad3["providers"][0]["key"] = [{"name": "SOME_TOKEN"}]
        c3, errs3 = R.load_ready_config(bad3)
        self.assertIsNone(c3)
        self.assertIn('unknown key "key"', errs3[0])
        bad4 = dict(j, disk_fail_gb=50, disk_warn_gb=20)
        self.assertIsNone(R.load_ready_config(bad4)[0])
        bad5 = dict(j, site_from="4am")
        self.assertIsNone(R.load_ready_config(bad5)[0])

    # ---------------- the whole run on a good root ----------------

    def test_good_root_passes_and_the_dry_run_writes_nothing(self):
        r = self.root("good")

        def listing():
            out = []
            for d, _, fs in os.walk(r.prod_root):
                out.append(d)
                out.extend(os.path.join(d, f) for f in fs)
            return sorted(out)
        before = listing()
        run = R.run_ready(r.opts())
        self.assertEqual(listing(), before)   # run_ready (what --print runs) writes nothing
        self.assertEqual(run["schema"], "ready/1")
        self.assertEqual(run["run"], "0900")
        self.assertEqual([x for x in run["checks"] if x["status"] == "FAIL"], [])
        self.assertEqual(run["counts"]["fail"], 0)
        self.assertFalse(run["blocks_prod"])
        for id_ in ("cores", "regime", "bars", "plans:p", "news", "ooa_feed", "scorecard", "memory", "manager", "jobs",
                    "feeds_owner"):
            self.assertEqual(st(run, id_), "PASS", id_)
        for id_ in ("ai_login", "replication", "live", "keys", "site_pages"):
            self.assertEqual(st(run, id_), "SKIP", id_)
        self.assertEqual(row(run, "replication")["reason"], "replication off")
        self.assertEqual(row(run, "site_pages")["scope"], "site")
        self.assertEqual(st(run, "audit_anchor"), "SKIP")
        text = R.render_ready_text(run)
        self.assertTrue("== WARN" in text or "== PASS" in text)
        self.assertEqual(run["checks"], sorted(run["checks"], key=lambda x: x["check"]))

    def test_only_picks_checks(self):
        r = self.root("only")
        o = r.opts()
        o.only = {"disk"}
        run = R.run_ready(o)
        self.assertEqual({x["id"] for x in run["checks"]}, {"disk"})

    # ---------------- 1 cores ----------------

    def test_cores_bad_dev_file_fails_without_blocking_bad_prod_blocks(self):
        r = self.root("cores")
        put(r.prod_root + "/cores/d/core.json", '{"name": "d", "no_such_key": 1}')
        run = R.run_ready(r.opts())
        x = row(run, "core:d")
        self.assertEqual(x["status"], "FAIL")
        self.assertEqual(x["scope"], "dev:d")
        self.assertFalse(x["blocks"])
        self.assertFalse(run["blocks_prod"])
        put(r.prod_root + "/cores/p/core.json", "{not json")
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "core:p"), "FAIL")
        self.assertFalse(row(run, "core:p")["blocks"])   # A284: never blocks
        self.assertFalse(run["blocks_prod"])

    def test_registry_names_no_core_folder(self):
        r = self.root("cores_reg")
        put(r.prod_root + "/cores/registry.json", '{"production": "gone"}\n')
        self.assertEqual(st(R.run_ready(r.opts()), "cores"), "FAIL")

    # ---------------- 2 regime ----------------

    def test_regime_known_passes_unknown_warns(self):
        r = self.root("regime")
        self.assertEqual(st(R.run_ready(r.opts()), "regime"), "PASS")
        os.remove(r.prod_root + "/regime/2026-12-11.json")   # and no stock project feed to compute it from
        self.assertEqual(st(R.run_ready(r.opts()), "regime"), "WARN")
        # a PROD regime mismatch is named (the regime guard will hold its entries)
        make_core(r.prod_root, "p", {"osa_core": "x", "regime": "bear"})
        put(r.prod_root + "/regime/2026-12-11.json", json.dumps(Regime("bull", "2026-12-11").to_json()))
        run = R.run_ready(r.opts())
        self.assertIn("PROD regime guard", row(run, "regime")["reason"])

    # ---------------- 3 inputs ----------------

    def test_inputs_stale_bars_fail_missing_plans_and_feeds_warn(self):
        r = self.root("inputs")
        touch_at(r.osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json", T(9, 0) - 3600)
        put(r.osa + "/cores/x/screeners/sip/reports/sip_daytrade_top10.csv",
            PLAN_HEAD + "AAA,2026-12-14,10.00,,9.50,11.00,12.00,2,50,Bullish\n")
        os.remove(r.ooa + "/feed/options/latest.json")
        touch_at(r.osa + "/db/news/store/2026-12-11/news.jsonl", T(9, 0) - 4 * 3600)
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "bars"), "FAIL")   # stale data that would mislead
        self.assertFalse(row(run, "bars")["blocks"])   # A284: never blocks
        self.assertEqual(st(run, "plans:p"), "WARN")   # a missing input is reported, not a refusal
        self.assertIn("no row for Session_Day 2026-12-11", row(run, "plans:p")["reason"])
        self.assertEqual(st(run, "ooa_feed"), "WARN")
        self.assertEqual(st(run, "news"), "WARN")
        # before the session the cache is judged by the last day's folder
        import shutil
        shutil.rmtree(r.osa + "/var/osa_sip/cache/bars1m/2026-12-11")
        self.assertEqual(st(R.run_ready(r.opts(T(3, 30))), "bars"), "PASS")
        self.assertEqual(st(R.run_ready(r.opts(T(9, 0))), "bars"), "WARN")   # no folder of today in the session

    @staticmethod
    def svc(updated, on_fb, paid_fb, primary, ok=True):
        return {"schema": "service_status/1", "service": "news", "updated": updated, "ok": ok,
                "provider": "finnhub" if on_fb else primary, "primary": primary, "on_fallback": on_fb,
                "paid_fallback": paid_fb, "last_ok": updated, "last_error": "HTTP 401" if on_fb else ""}

    def test_service_status_paid_fallback_fails_free_fallback_warns_stale_fails(self):
        cfg, _ = R.load_ready_config(json_io.read_json(os.path.join(REPO, "etc/ready.json"))[0])
        paid = {"finviz", "alpaca"}
        now = T(10, 0)
        fresh = cal.et_iso(now - 30)
        svc = self.svc
        self.assertEqual(R.service_status_row("news", svc(fresh, False, False, "finviz"), now, cfg, paid).status, "PASS")
        self.assertEqual(R.service_status_row("news", svc(fresh, True, True, "finviz"), now, cfg, paid).status, "FAIL")
        self.assertEqual(R.service_status_row("news", svc(fresh, True, False, "finviz"), now, cfg, paid).status, "FAIL")
        self.assertEqual(R.service_status_row("news", svc(fresh, True, False, "nasdaq"), now, cfg, paid).status, "WARN")
        self.assertEqual(R.service_status_row("news", svc(fresh, False, False, "finviz", False), now, cfg, paid).status,
                         "FAIL")
        # stale: news is judged at 300 s (etc/ready.json, A156) -> older than 15 min in its hours is a FAIL
        old = cal.et_iso(now - 1200)
        self.assertEqual(R.service_status_row("news", svc(old, False, False, "finviz"), now, cfg, paid).status, "FAIL")
        # an unknown service: 300 s x 3 = 15 min by default
        self.assertEqual(R.service_status_row("quotes", svc(cal.et_iso(now - 600), False, False, "x"), now, cfg,
                                              paid).status, "PASS")
        # A156: a daily service is judged by its job, the screener by its 30 min job (90 min)
        self.assertEqual(R.service_status_row("calendar", svc(cal.et_iso(now - 5 * 3600), False, False, "finnhub"), now,
                                              cfg, paid).status, "PASS")
        self.assertEqual(R.service_status_row("screener", svc(cal.et_iso(now - 40 * 60), False, False, "finviz"), now,
                                              cfg, paid).status, "PASS")
        self.assertEqual(R.service_status_row("screener", svc(cal.et_iso(now - 100 * 60), False, False, "finviz"), now,
                                              cfg, paid).status, "FAIL")
        self.assertEqual(R.service_status_row("quotes", svc(cal.et_iso(now - 1000), False, False, "x"), now, cfg,
                                              paid).status, "FAIL")
        # outside its hours an old file is not stale
        self.assertEqual(R.service_status_row("news", svc(cal.et_iso(T(2, 0)), False, False, "finviz"), T(3, 30), cfg,
                                              paid).status, "PASS")
        self.assertEqual(R.service_status_row("news", {"schema": "x"}, now, cfg, paid).status, "FAIL")
        # held: the old OSA owns the feeds, the fetch is refused on purpose
        held = dict(svc(fresh, False, False, "finviz", False), last_error=R.FEEDS_HELD)
        self.assertEqual(R.service_status_row("news", held, now, cfg, paid).status, "SKIP")

    def test_service_status_files_are_read_in_the_run(self):
        r = self.root("svc")
        put(r.prod_root + "/services/news/status.json", json.dumps(self.svc(cal.et_iso(T(9, 0) - 20), True, True, "finviz")))
        put(r.prod_root + "/services/quotes/status.json",
            json.dumps(self.svc(cal.et_iso(T(9, 0) - 20), True, False, "nasdaq")))
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "service:news"), "FAIL")
        self.assertEqual(st(run, "service:quotes"), "WARN")
        self.assertFalse(run["blocks_prod"])   # A284: readiness never blocks

    def test_a_feed_test_status_is_a_warn_while_the_reference_owns_the_feeds(self):
        # a status written in a feed test (chain.json "feeds_owner": "osa") read while osa_prod does not own the feeds is a
        # WARN "from the feed test at <time>, not current", never a FAIL; once osa_prod owns the feeds the rules apply again
        r = self.root("svc_ft")
        at = cal.et_iso(T(9, 0) - 20)
        bad = {"schema": "service_status/1", "service": "sip_screens", "updated": at, "ok": False, "provider": "",
               "primary": "finviz_elite", "on_fallback": False, "paid_fallback": False, "last_ok": "",
               "last_error": "finviz_elite: 3 of 10 exports failed"}
        put(r.prod_root + "/services/sip_screens/status.json", json.dumps(bad))
        put(r.prod_root + "/services/sip_screens/chain.json",
            json.dumps({"service": "sip_screens", "feeds_owner": "osa", "level": "FAIL"}))
        run = R.run_ready(r.opts())   # no etc/feeds_owner.json: the old OSA owns the feeds
        self.assertEqual(st(run, "service:sip_screens"), "WARN")
        why = row(run, "service:sip_screens")["reason"]
        self.assertIn("from the feed test at " + at + ", not current", why)
        self.assertIn("3 of 10 exports failed", why)
        put(r.prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "old_osa"}')
        self.assertEqual(st(R.run_ready(r.opts()), "service:sip_screens"), "WARN")
        # written while the old OSA owned the feeds: no leftover, FAIL as before
        put(r.prod_root + "/services/sip_screens/chain.json", json.dumps({"service": "sip_screens", "feeds_owner": "old_osa"}))
        self.assertEqual(st(R.run_ready(r.opts()), "service:sip_screens"), "FAIL")
        # osa_prod owns the feeds again: a fresh failing status FAILs as normal
        put(r.prod_root + "/services/sip_screens/chain.json", json.dumps({"service": "sip_screens", "feeds_owner": "osa"}))
        put(r.prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}')
        self.assertEqual(st(R.run_ready(r.opts()), "service:sip_screens"), "FAIL")
        cfg, _ = R.load_ready_config(json_io.read_json(os.path.join(REPO, "etc/ready.json"))[0])
        paid = {"finviz", "alpaca"}
        now = T(10, 0)
        good_old = self.svc(cal.et_iso(now - 1200), False, False, "finviz")
        self.assertEqual(R.service_status_row("news", good_old, now, cfg, paid).status, "FAIL")   # stale: a FAIL
        lo = R.service_status_row("news", good_old, now, cfg, paid, "from the feed test at x, not current")
        self.assertEqual(lo.status, "WARN")
        self.assertTrue(lo.reason.startswith("from the feed test at x, not current"))

    def test_disabled_feeds_show_as_disabled_not_failed(self):
        cfg, _ = R.load_ready_config(json_io.read_json(os.path.join(REPO, "etc/ready.json"))[0])
        paid = {"finviz", "alpaca"}
        now = T(10, 0)
        fresh = cal.et_iso(now - 30)
        one = dict(self.svc(fresh, False, False, "alpaca"), disabled=["finviz"])   # one provider disabled: PASS, named
        r1 = R.service_status_row("news", one, now, cfg, paid)
        self.assertEqual(r1.status, "PASS")
        self.assertIn("disabled: finviz", r1.reason)
        alloff = dict(self.svc(fresh, False, False, "", False), all_disabled=True,
                      disabled=["ooa_opra", "yfinance_options"])
        self.assertEqual(R.service_status_row("options", alloff, now, cfg, paid).status, "DISABLED")
        nopaid = dict(self.svc(fresh, False, False, "yfinance"), paid_disabled=True)
        self.assertEqual(R.service_status_row("quotes", nopaid, now, cfg, paid).status, "FAIL")
        # the run: check 17 names the disabled feeds, counted apart, nothing blocks
        from osa.data import feeds_registry
        r = self.root("feeds")
        ch, why = feeds_registry.set_feed(r.prod_root, REPO, "news/wires", False, "the wire pages moved", "2026-12-15")
        self.assertIsNotNone(ch, why)
        ch, why = feeds_registry.set_feed(r.prod_root, REPO, "broker/schwab", False, "no account", "2026-12-15")
        self.assertIsNotNone(ch, why)
        o = r.opts()
        o.only = {"feeds"}
        run = R.run_ready(o)
        self.assertEqual(st(run, "feeds"), "PASS")
        self.assertIn("2 disabled", row(run, "feeds")["reason"])
        self.assertIn("the wire pages moved", row(run, "feeds")["reason"])
        self.assertFalse(run["blocks_prod"])
        # the last paid provider of a chain disabled: check 17 FAILs (and blocks the PROD core's new entries)
        ch, why = feeds_registry.set_feed(r.prod_root, REPO, "market/alpaca_sip", False, "plan cancelled", "2026-12-15")
        self.assertIsNotNone(ch, why)
        run = R.run_ready(o)
        self.assertEqual(st(run, "feeds_paid:quotes"), "FAIL")
        self.assertFalse(run["blocks_prod"])   # A284: readiness never blocks

    def test_feed_probe_check_three_states(self):
        # check 16: today's feed probe file. PASS (0 FAIL, after 03:30); before 03:40 a missing or failed probe is a
        # WARN; at 09:00 a FAIL; held, too early or WARN rows; SKIP while the old OSA owns the feeds and on a non-trading day
        prod_root = scratch("ready_probe")
        cfg = R.ReadyConfig()
        d = cal.parse_date("2026-12-15")   # a Tuesday
        t0330, t0341, t0900 = cal.from_et(d, 3 * 60 + 30), cal.from_et(d, 3 * 60 + 41), cal.from_et(d, 9 * 60)
        f = prod_root + "/var/ready/feed_probe_2026-12-15.json"

        def probe(ts, fail, warn, held=False):
            rows = ([{"feed": "alpaca_sip", "status": "FAIL"}] if fail else []) + \
                ([{"feed": "yfinance", "status": "WARN"}] if warn else [])
            put(f, json.dumps({"schema": "feed_probe/1", "day": "2026-12-15", "run": "0340", "ts": ts, "held": held,
                               "held_reason": "old_osa owns the feeds" if held else "",
                               "verdict": "FAIL" if fail else "WARN" if warn else "PASS",
                               "counts": {"pass": 20, "warn": warn, "fail": fail, "skip": 1, "service_fail": 0},
                               "rows": rows}))

        r = R.feed_probe_row(prod_root, t0330, "osa", True, cfg)   # missing: WARN in the 03:30 run, FAIL at 09:00
        self.assertEqual((r.status, r.check), ("WARN", 16))
        r = R.feed_probe_row(prod_root, t0900, "osa", False, cfg)
        self.assertEqual(r.status, "FAIL")
        self.assertIn("job feed_probe is OFF", r.reason)
        self.assertFalse(r.blocks())   # A284: a FAIL row alerts, it never blocks
        probe(t0341, 0, 0)
        self.assertEqual(R.feed_probe_row(prod_root, t0900, "osa", True, cfg).status, "PASS")
        probe(t0341, 0, 1)
        r = R.feed_probe_row(prod_root, t0900, "osa", True, cfg)
        self.assertEqual(r.status, "WARN")
        self.assertIn("yfinance", r.reason)
        probe(t0341, 1, 0)
        r = R.feed_probe_row(prod_root, t0900, "osa", True, cfg)
        self.assertEqual(r.status, "FAIL")
        self.assertIn("alpaca_sip", r.reason)
        probe(t0330 + 60, 1, 0)
        self.assertEqual(R.feed_probe_row(prod_root, t0330 + 120, "osa", True, cfg).status, "WARN")
        probe(cal.from_et(d, 3 * 60), 0, 0)   # a run before 03:30 is not today's probe
        self.assertEqual(R.feed_probe_row(prod_root, t0900, "osa", True, cfg).status, "FAIL")
        probe(t0341, 0, 0, True)   # held: not a probe
        r = R.feed_probe_row(prod_root, t0900, "osa", True, cfg)
        self.assertEqual(r.status, "FAIL")
        self.assertIn("held", r.reason)
        self.assertEqual(R.feed_probe_row(prod_root, t0900, "old_osa", False, cfg).status, "SKIP")
        self.assertEqual(R.feed_probe_row(prod_root, cal.from_et(cal.parse_date("2026-12-19"), 9 * 60), "osa", True, cfg).status,
                         "SKIP")
        c2, errs = R.load_ready_config({"schema": "ready_config/1", "feed_probe_after": "03:15", "feed_probe_due": "03:50"})
        self.assertEqual(errs, [])
        self.assertEqual(c2.feed_probe_due, 3 * 60 + 50)
        c3, errs = R.load_ready_config({"schema": "ready_config/1", "feed_probe_after": "04:00", "feed_probe_due": "03:40"})
        self.assertTrue(errs)

    # ---------------- 5 scorecard ----------------

    def test_scorecard_missing_report_and_every_entry_refused_fail(self):
        r = self.root("score")
        os.remove(r.prod_root + "/reports/report_2026-12-10.json")
        self.assertEqual(st(R.run_ready(r.opts()), "scorecard"), "FAIL")
        r2 = self.root("score2")
        jr = "".join(json.dumps({"type": "refused", "symbol": "S%d" % i, "purpose": "entry", "reason": "x"}) + "\n"
                     for i in range(25))
        put(r2.prod_root + "/cores/d/2026-12-10/journal.jsonl", jr)
        run = R.run_ready(r2.opts())
        self.assertEqual(st(run, "refused:d"), "FAIL")
        self.assertFalse(row(run, "refused:d")["blocks"])   # a dev core: flagged, not a block
        self.assertEqual(st(run, "refused:p"), "(no row)")

    # ---------------- 6 memory ----------------

    def test_memory_jsonl_readable_passes_damaged_fails(self):
        r = self.root("mem")
        put(r.prod_root + "/memory/trades.jsonl", '{"id": "a"}\n{"id": "b"}\n')
        self.assertEqual(st(R.run_ready(r.opts()), "memory"), "PASS")
        put(r.prod_root + "/memory/trades.jsonl", '{"id": "a"}\nnot json\n{"id": "b"}\n')
        self.assertEqual(st(R.run_ready(r.opts()), "memory"), "FAIL")
        put(r.prod_root + "/memory/store.json", '{"backend": "nosuch"}')
        self.assertEqual(st(R.run_ready(r.opts()), "memory"), "FAIL")
        # the database backend: the JSON Lines stand-in's walk
        put(r.prod_root + "/memory/store.json", '{"backend": "oodb"}')
        self.assertEqual(st(R.run_ready(r.opts()), "memory"), "PASS")   # no database yet
        put(r.prod_root + "/memory/trades.oodb/records.jsonl", '{"seq": 1, "key": "a", "body": "{}"}\n')
        self.assertEqual(st(R.run_ready(r.opts()), "memory"), "PASS")
        put(r.prod_root + "/memory/trades.oodb/records.jsonl", '{"seq": 2, "key": "a", "body": "{}"}\n')
        self.assertEqual(st(R.run_ready(r.opts()), "memory"), "FAIL")

    # ---------------- 7 disk ----------------

    def test_disk_under_the_limit_fails(self):
        r = self.root("disk")
        # limits of 0 GB: any free space passes, whatever the test machine's disk holds (a statvfs that fails would FAIL)
        r.ready_config(lambda j: j.update(disk_fail_gb=0, disk_warn_gb=0))
        self.assertEqual(st(R.run_ready(r.opts()), "disk"), "PASS")
        r.ready_config(lambda j: j.update(disk_fail_gb=99999, disk_warn_gb=99999))
        self.assertEqual(st(R.run_ready(r.opts()), "disk"), "FAIL")

    # ---------------- 8 manager ----------------

    def test_manager_not_running_stale_status_and_bad_jobs_fail(self):
        r = self.root("mgr")
        r.stop_manager()
        self.assertEqual(st(R.run_ready(r.opts()), "manager"), "FAIL")
        r.manager(T(9, 0) - 600)   # running, status 10 min old
        self.assertEqual(st(R.run_ready(r.opts()), "manager"), "FAIL")
        r.manager(T(9, 0))
        self.assertEqual(st(R.run_ready(r.opts()), "manager"), "PASS")
        put(r.prod_root + "/etc/jobs.json", '{"jobs": [{"name": "x", "command": ["true"], "bogus": 1}]}')
        self.assertEqual(st(R.run_ready(r.opts()), "jobs"), "FAIL")

    # ---------------- 9 / 10 / 11 / 4 / 14: not in the twin ----------------

    def test_replication_live_keys_ai_and_site_pages_are_not_in_the_twin(self):
        r = self.root("twin_skips")
        put(r.prod_root + "/etc/replication.json", '{"enabled": true}')
        make_core(r.prod_root, "d", {"osa_core": "x", "run_mode": "paper"})
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "replication"), "SKIP")
        self.assertEqual(st(run, "live:d"), "WARN")       # asks for paper: the twin is virtual only
        self.assertEqual(st(run, "core:d"), "FAIL")       # and the host refuses it
        self.assertFalse(row(run, "core:d")["blocks"])
        self.assertEqual(st(run, "keys"), "SKIP")
        self.assertEqual(st(run, "ai_login"), "SKIP")
        self.assertEqual(st(run, "site_pages"), "SKIP")
        self.assertEqual(st(run, "live"), "(no row)")

    # ---------------- 12 feeds owner ----------------

    def test_feeds_owner_rules(self):
        r = self.root("owner")
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "feeds_owner"), "PASS")   # no file = the old OSA, no fetcher job on
        self.assertEqual(run["feeds_owner"], "old_osa")
        self.assertEqual(st(run, "services"), "SKIP")
        self.assertEqual(st(run, "news_status"), "SKIP")
        r.jobs_enable(["news_source_sec"])
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "feeds_owner"), "FAIL")   # that would duplicate the feeds
        self.assertFalse(run["blocks_prod"])   # A284: readiness never blocks
        # osa_prod owns them: the fetcher job is fine, the service files are now expected
        put(r.prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}')
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "feeds_owner"), "PASS")
        self.assertEqual(run["feeds_owner"], "osa")
        self.assertEqual(st(run, "services"), "WARN")
        self.assertEqual(st(run, "news_status"), "FAIL")
        # a bad owner file reads as the old OSA (a WARN when no fetcher is on)
        r2 = self.root("owner_bad")
        put(r2.prod_root + "/etc/feeds_owner.json", '{"owner": "someone"}')
        self.assertEqual(R.read_feeds_owner(r2.prod_root)[0], "old_osa")
        self.assertEqual(st(R.run_ready(r2.opts()), "feeds_owner"), "WARN")

    # ---------------- the files, the alert and the PROD entry block ----------------

    def test_write_ready_files_alert_and_block(self):
        r = self.root("write")
        r.jobs_enable(["news_source_sec"])   # feeds owner FAIL: an alert (A284: nothing blocks)
        run = R.run_ready(r.opts(T(3, 30)))
        self.assertFalse(run["blocks_prod"])
        self.assertEqual(R.write_ready(r.prod_root, run), (True, ""))
        self.assertTrue(os.path.exists(r.prod_root + "/var/ready/2026-12-11_0330.json"))
        self.assertEqual(read_ready_latest(r.prod_root)["run"], "0330")
        # A284: the FAIL is one error alert that says every core keeps trading; no hold, no guard
        alerts = [a for a in json_io.read_jsonl(r.prod_root + "/var/alerts.jsonl")[0]
                  if a.get("key") == "ready_fail:2026-12-11" and a.get("level") == "error" and
                  "keeps trading" in (a.get("text") or a.get("message") or "")]
        self.assertEqual(len(alerts), 1)
        b = read_ready_block(r.prod_root, "2026-12-11")
        self.assertFalse(b.block or b.held)
        self.assertEqual(ready_guards_for(True, b) + ready_guards_for(False, b), [])
        self.assertIn("FAIL", ready_line(read_ready_latest(r.prod_root)))
        # a passing run writes no alert
        g = self.root("write_ok")
        ok = R.run_ready(g.opts())
        self.assertEqual(R.write_ready(g.prod_root, ok), (True, ""))
        self.assertFalse(os.path.exists(g.prod_root + "/var/alerts.jsonl"))
        self.assertFalse(read_ready_block(g.prod_root, "2026-12-11").block)

    # The guard starts at the failed run: an entry before it is not held
    def test_ready_guard_applies_from_the_failed_run_only(self):
        cfg = scen.core("open_momentum")
        s = Session(cfg, "", scen.day())
        s.set_entry_guards([EntryGuard("ready_guard", True, "readiness check 0900 failed", T(9, 0))])
        o = OrderIntent()
        o.symbol, o.side, o.type, o.qty = "AAA", Side.Buy, OrderType.Limit, 10
        o.limit, o.stop, o.risk_stop, o.purpose = px(5), 0, px(4.8), Purpose.Entry
        before = s.submit(o, T(8, 59))
        self.assertFalse(before.reason.startswith("ready_guard"))
        import copy
        o2 = copy.copy(o)
        o2.symbol = "BBB"
        after = s.submit(o2, T(9, 1))
        self.assertFalse(after.ok)
        self.assertTrue(after.reason.startswith("ready_guard: readiness check 0900 failed"))

    # ---------------- 13 the /stocks files ----------------

    def test_site_stale_missing_and_bad_json(self):
        d = scratch("ready_site")
        cfg = R.ReadyConfig()
        now = T(10, 0)
        good = json.dumps({"schema": "ocacore-site/1", "generated_epoch": now, "cores": []})
        put(d + "/stale.json", good)
        touch_at(d + "/stale.json", now - 46 * 60)
        put(d + "/osa_cores.json", '{"schema": "ocacore-site/1", "cores": ')   # cut short: bad JSON
        put(d + "/fresh.json", good)
        touch_at(d + "/fresh.json", now - 60)
        v = R.site_rows(d, ["stale.json", "missing.json", "osa_cores.json", "fresh.json"], now, True, cfg)
        self.assertEqual([x.status for x in v], ["WARN", "WARN", "WARN", "PASS"])   # A190: an output: WARN
        self.assertIn("stale", v[0].reason)
        self.assertIn("missing", v[1].reason)
        self.assertIn("not valid", v[2].reason)
        self.assertFalse(v[0].blocks())   # A150: a site problem is reported, it never holds a core
        self.assertEqual(v[0].scope, "site")
        # valid JSON in the wrong schema is not valid either
        put(d + "/osa_cores.json", '{"schema": "other"}')
        self.assertEqual(R.site_rows(d, ["osa_cores.json"], now, True, cfg)[0].status, "WARN")
        # outside the export's hours an old file is not stale
        self.assertEqual(R.site_rows(d, ["stale.json"], T(21, 30), True, cfg)[0].status, "PASS")
        # before the switch (site_export job off): WARN
        self.assertEqual(R.site_rows(d, ["missing.json"], now, False, cfg)[0].status, "WARN")

    def test_site_check_in_the_run(self):
        r = self.root("site")
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "site:osa_cores.json"), "WARN")   # osa_prod's export job is off
        self.assertEqual(st(run, "site_old_osa"), "WARN")         # no stock project file in this scratch root
        put(r.osa + "/ocacore/osa_cores.json",
            json.dumps({"schema": "ocacore-site/1", "generated_epoch": T(9, 0), "cores": []}))
        touch_at(r.osa + "/ocacore/osa_cores.json", T(9, 0) - 300)
        self.assertEqual(st(R.run_ready(r.opts()), "site_old_osa"), "PASS")
        r.jobs_enable(["site_export"])
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "site:osa_cores.json"), "WARN")   # A190: missing after the switch too
        self.assertFalse(run["blocks_prod"])   # A150: the site export failing does not stop trading
        self.assertEqual(st(run, "site_old_osa"), "(no row)")
        put(r.prod_root + "/website/staging/ocacore/osa_cores.json",
            json.dumps({"schema": "ocacore-site/1", "generated_epoch": T(9, 0), "cores": []}))
        touch_at(r.prod_root + "/website/staging/ocacore/osa_cores.json", T(9, 0) - 600)
        self.assertEqual(st(R.run_ready(r.opts()), "site:osa_cores.json"), "PASS")

    # ---------------- 15 audit anchoring ----------------

    def test_audit_anchor_off_skips_bad_file_warns(self):
        r = self.root("anchor")
        self.assertEqual(st(R.run_ready(r.opts()), "audit_anchor"), "SKIP")
        put(r.prod_root + "/etc/audit_anchor.json", "{not json")
        self.assertEqual(st(R.run_ready(r.opts()), "audit_anchor"), "WARN")

    # ---------------- the daily report lists the day's readiness runs ----------------

    def test_daily_report_shows_the_days_readiness(self):
        r = self.root("report")
        r.jobs_enable(["news_source_sec"])
        run = R.run_ready(r.opts(T(3, 30)))
        self.assertTrue(R.write_ready(r.prod_root, run)[0])
        o = D.ReportOptions(r.prod_root, r.osa, "2026-12-11", T(20, 30))
        rep = D.build_daily_report(o)
        self.assertEqual(len(rep["readiness"]), 1)
        self.assertFalse(rep["readiness"][0]["blocks_prod"])
        text = D.render_report_text(rep)
        self.assertIn("Readiness (osa ready):", text)
        self.assertIn("FAIL feeds owner", text)
        o.day = "2026-12-10"
        self.assertIn("no run this day", D.render_report_text(D.build_daily_report(o)))

    # ---------------- the pure parts ----------------

    def test_env_block_names_only(self):
        n = R.env_names_from_block("A=1\0EMPTY=\0B=two=2\0")
        self.assertEqual(n, {"A", "B"})
        d = scratch("ready_scan")
        put(d + "/x.log", "2026-12-10 HTTP 401\n2026-12-11 ok\n2026-12-11 HTTP 403 Forbidden\n")
        put(d + "/y_2026-12-11.log", "HTTP 401\n")
        cnt, ex = R.scan_lines([d + "/x.log", d + "/y_2026-12-11.log"], "2026-12-11", r"\b(401|403)\b")
        self.assertEqual(cnt, 2)
        self.assertIn("403", ex)


if __name__ == "__main__":
    unittest.main()

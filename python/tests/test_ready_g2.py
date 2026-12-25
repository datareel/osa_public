# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The readiness changes of the engine's cpp/tests/test_ready.cpp (12/15-12/23), case for case where the twin runs
the check: nightly services (A229), alert-only services (A230), the email source after the takeover (A193), every
row naming a known scope (A202), the ai group's manager row (A210), a shared news log line split by source (A228),
a backed-up feed probe row (A284), and readiness never holding a core (A284, the release as an acknowledgement,
A156). The key and AI login rows are SKIP in the twin (it reads no keys), so the engine's key cases have no twin."""
import fcntl
import json
import os
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.ready import ready as R
from osa.report.ready_guard import (read_ready_block, read_ready_releases, ready_block, ready_guards_for,
                                    release_ready_hold)
from tests.scen import REPO, scratch
from tests.test_ready import T, Root, put, row, st, make_core


def svc(updated, on_fallback, paid_fallback, provider, ok=True):
    return {"schema": "service_status/1", "service": "news", "provider": provider, "primary": "finviz",
            "on_fallback": on_fallback, "paid_fallback": paid_fallback, "ok": ok, "updated": updated, "last_error": ""}


def repo_cfg():
    cfg, errs = R.load_ready_config(json_io.read_json(os.path.join(REPO, "etc/ready.json"))[0])
    assert cfg is not None, errs
    return cfg


def fake_run(hm, ts, fails):
    checks = [{"id": n, "name": n, "status": "FAIL", "blocks": b} for n, b in fails]
    checks.append({"id": "regime", "name": "regime", "status": "PASS", "blocks": False})
    return {"schema": "ready/1", "day": "2026-12-11", "run": hm, "ts": ts, "blocks_prod": any(b for _, b in fails),
            "verdict": "FAIL" if fails else "PASS", "checks": checks}


class ReadyG2(unittest.TestCase):
    def root(self, name, now=None):
        r = Root(name, now)
        self.addCleanup(r.close)
        return r

    # A229
    def test_nightly_fam_services_are_judged_by_their_nightly_run(self):
        cfg = repo_cfg()
        self.assertEqual(cfg.services["quotes_history_fam"].nightly_at, 20 * 60 + 55)
        self.assertEqual(cfg.services["fundamentals_fam"].nightly_at, 20 * 60 + 45)
        paid = {"finviz_elite", "alpaca_sip"}
        thu, fri, mon, wed = (cal.parse_date(d) for d in ("2026-12-10", "2026-12-11", "2026-12-14", "2026-12-09"))

        def rw(name, up, now):
            return R.service_status_row(name, svc(cal.et_iso(up), False, False, "finviz_elite"), now, cfg, paid)
        for name in ("quotes_history_fam", "fundamentals_fam"):
            self.assertEqual(rw(name, cal.from_et(thu, 21 * 60 + 20), cal.from_et(fri, 9 * 60)).status, "PASS")
            m = rw(name, cal.from_et(fri, 21 * 60 + 20), cal.from_et(mon, 9 * 60))
            self.assertEqual(m.status, "PASS")
            self.assertIn("nightly at", m.reason)
            miss = rw(name, cal.from_et(wed, 21 * 60 + 20), cal.from_et(fri, 9 * 60))
            self.assertEqual(miss.status, "FAIL")
            self.assertIn("not written since its nightly run of 2026-12-10T20:", miss.reason)
            self.assertEqual(rw(name, cal.from_et(fri, 21 * 60 + 20), cal.from_et(mon, 21 * 60 + 30)).status, "PASS")
            self.assertEqual(rw(name, cal.from_et(fri, 21 * 60 + 20), cal.from_et(mon, 22 * 60)).status, "FAIL")
            bad = svc(cal.et_iso(cal.from_et(fri, 21 * 60)), False, False, "finviz_elite", False)
            self.assertEqual(R.service_status_row(name, bad, cal.from_et(mon, 9 * 60), cfg, paid).status, "FAIL")
        j = json_io.read_json(os.path.join(REPO, "etc/ready.json"))[0]
        j["services"]["fundamentals_fam"]["nightly_at"] = "25:99"
        self.assertIsNone(R.load_ready_config(j)[0])

    # A230
    def test_calendar_is_alert_only_and_does_not_block(self):
        cfg = repo_cfg()
        self.assertTrue(cfg.services["calendar"].alert_only)
        self.assertFalse(cfg.services["news"].alert_only)
        paid = {"finviz"}
        d = cal.parse_date("2026-12-15")
        t0900 = cal.from_et(d, 9 * 60)
        s = svc(cal.et_iso(cal.from_et(d, 5 * 60 + 45)), False, False, "finnhub", False)
        s["last_error"] = "finnhub: finnhub_economic: failed"
        r = R.service_status_row("calendar", s, t0900, cfg, paid)
        self.assertEqual(r.status, "WARN")
        self.assertFalse(r.blocks())
        self.assertIn("alert only", r.reason)
        self.assertIn("finnhub_economic", r.reason)
        self.assertEqual(R.service_status_row("calendar", svc(cal.et_iso(t0900 - 20 * 3600), False, False, "finnhub"),
                                              t0900, cfg, paid).status, "WARN")
        self.assertEqual(R.service_status_row("screener", s, t0900, cfg, paid).status, "FAIL")
        j = json_io.read_json(os.path.join(REPO, "etc/ready.json"))[0]
        j["services"]["calendar"]["alert_only"] = "yes"
        self.assertIsNone(R.load_ready_config(j)[0])
        prod_root = scratch("ready_cal_alert_only")

        def probe(other_fail):
            rows = [{"feed": "calendar_finnhub", "status": "FAIL", "covers": ["calendar:finnhub"]}]
            services = {"calendar": {"level": "FAIL"}, "news": {"level": "PASS"}}
            if other_fail:
                rows.append({"feed": "alpaca_sip", "status": "FAIL", "covers": ["quotes:alpaca_sip"]})
                services["quotes"] = {"level": "FAIL"}
            put(prod_root + "/var/ready/feed_probe_2026-12-15.json", json.dumps({
                "schema": "feed_probe/1", "day": "2026-12-15", "run": "0855", "ts": cal.from_et(d, 8 * 60 + 55),
                "held": False, "verdict": "FAIL",
                "counts": {"pass": 20, "warn": 0, "fail": 2 if other_fail else 1, "skip": 1,
                           "service_fail": 2 if other_fail else 1},
                "rows": rows, "services": services}))
        probe(False)
        r = R.feed_probe_row(prod_root, t0900, "osa", True, cfg)
        self.assertEqual(r.status, "WARN")
        self.assertIn("alert only (does not block): calendar_finnhub, chain calendar", r.reason)
        probe(True)
        r = R.feed_probe_row(prod_root, t0900, "osa", True, cfg)
        self.assertEqual(r.status, "FAIL")
        self.assertIn("1 FAIL: alpaca_sip, chain quotes", r.reason)
        self.assertIn("calendar_finnhub", r.reason)

    # A284
    def test_feed_probe_backed_row_is_a_warn(self):
        prod_root = scratch("ready_probe_backed")
        cfg = R.ReadyConfig()
        d = cal.parse_date("2026-12-15")
        t0341, t0900 = cal.from_et(d, 3 * 60 + 41), cal.from_et(d, 9 * 60)

        def probe(level):
            rows = [{"feed": "benzinga", "status": "FAIL", "covers": ["news:benzinga"]},
                    {"feed": "finviz", "status": "PASS", "covers": ["news:finviz"]}]
            put(prod_root + "/var/ready/feed_probe_2026-12-15.json", json.dumps({
                "schema": "feed_probe/1", "day": "2026-12-15", "run": "0340", "ts": t0341, "held": False,
                "verdict": "FAIL", "counts": {"pass": 19, "warn": 0, "fail": 1, "skip": 0,
                                              "service_fail": 1 if level == "FAIL" else 0},
                "rows": rows, "services": {"news": {"level": level}}}))
        probe("PASS")
        r = R.feed_probe_row(prod_root, t0900, "osa", True, cfg)
        self.assertEqual(r.status, "WARN")
        self.assertIn("backed up", r.reason)
        self.assertIn("benzinga", r.reason)
        probe("FAIL")
        r = R.feed_probe_row(prod_root, t0900, "osa", True, cfg)
        self.assertEqual(r.status, "FAIL")
        self.assertFalse(r.blocks())

    # A193
    def test_email_source_read_only_after_the_takeover_warns(self):
        r = self.root("email_ro")
        put(r.prod_root + "/news/email/api_settings.json",
            '{"enabled": true, "mark_seen": false, "processed_mailbox": "", "rules": []}')
        self.assertEqual(st(R.run_ready(r.opts()), "news_email"), "(no row)")   # feeds owner the old OSA
        put(r.prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}')
        self.assertEqual(st(R.run_ready(r.opts()), "news_email"), "(no row)")   # the job is off
        r.jobs_enable(["news_source_email"])
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "news_email"), "WARN")
        self.assertIn("OSA/processed_news", row(run, "news_email")["reason"])
        put(r.prod_root + "/news/email/api_settings.json",
            '{"enabled": true, "mark_seen": true, "processed_mailbox": "OSA/processed_news", "rules": []}')
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "news_email"), "PASS")
        self.assertIn("moves it to OSA/processed_news", row(run, "news_email")["reason"])

    # A202
    def test_every_row_names_a_known_scope(self):
        for good in ("system", "prod", "site", "dev:ai"):
            self.assertTrue(R.valid_ready_scope(good))
        for bad in ("", "dev:", "System", "public", None):
            self.assertFalse(R.valid_ready_scope(bad))
        with self.assertRaises(TypeError):
            R.ReadyRow()   # no default scope
        with self.assertRaises(ValueError):
            R.ReadyRow("everyone")
        r = self.root("scopes")
        make_core(r.prod_root, "ai", {"osa_core": "x"}, "ai_trader")
        for hh in (3, 9, 16):
            run = R.run_ready(r.opts(T(hh, 30)))
            self.assertGreater(len(run["checks"]), 10)
            for x in run["checks"]:
                self.assertTrue(R.valid_ready_scope(x["scope"]), x)
                self.assertFalse(x["blocks"])   # A284
            self.assertFalse(run["blocks_prod"])

    # A210
    def test_manager_ai_row_when_the_managers_are_split(self):
        r = self.root("mgr_ai")
        self.assertEqual(st(R.run_ready(r.opts()), "manager_ai"), "(no row)")
        put(r.prod_root + "/var/manager_status.json", json.dumps({"time": cal.et_iso(T(9, 0) - 5), "group": "rules",
                                                           "jobs_error": "", "health": {"flags": []}}))
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "manager"), "PASS")
        self.assertEqual(st(run, "manager_ai"), "WARN")
        self.assertFalse(row(run, "manager_ai")["blocks"])
        fd = os.open(r.prod_root + "/var/manager_ai.lock", os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        put(r.prod_root + "/var/manager_ai.pid", "%d\n" % os.getpid())
        put(r.prod_root + "/var/manager_ai_status.json", json.dumps({"time": cal.et_iso(T(9, 0) - 600), "group": "ai"}))
        self.assertEqual(st(R.run_ready(r.opts()), "manager_ai"), "WARN")
        put(r.prod_root + "/var/manager_ai_status.json", json.dumps({"time": cal.et_iso(T(9, 0) - 5), "group": "ai"}))
        self.assertEqual(st(R.run_ready(r.opts()), "manager_ai"), "PASS")

    def test_manager_ai_row_is_prod_scoped_for_an_ai_production_core(self):
        r = self.root("mgr_ai_prod")
        put(r.prod_root + "/var/manager_status.json", json.dumps({"time": cal.et_iso(T(9, 0) - 5), "group": "rules",
                                                           "jobs_error": "", "health": {"flags": []}}))
        make_core(r.prod_root, "p", {"osa_core": "x", "enabled": True}, "ai_trader")
        run = R.run_ready(r.opts())
        self.assertEqual(st(run, "manager_ai"), "FAIL")
        self.assertFalse(row(run, "manager_ai")["blocks"])   # A284: never blocks
        self.assertEqual(row(run, "manager_ai")["scope"], "prod")

    # A228
    def test_shared_news_log_counts_an_auth_error_only_for_its_source(self):
        line = ('{"chain":"news","event":"","level":"FAIL","polls":[{"error":"","failed":0,"items":401,"new":1,"ok":40,'
                '"ran":true,"skipped":"","source":"finviz"},{"error":"","failed":0,"items":254,"new":4,"ok":17,'
                '"ran":true,"skipped":"","source":"alpaca"}],"provider":"finviz","tried":["finviz: ok","benzinga: '
                'resting until 2026-12-11T11:03:01 (HTTP 401 from benzinga_news: blocked 300 s)","alpaca: ok"]}')
        part = R.source_part_of_line(line, '"source":"finviz"')
        self.assertNotIn("401", part)
        self.assertIn("finviz: ok", part)
        self.assertIn("HTTP 401 from benzinga_news", R.source_part_of_line(line, '"source":"benzinga"'))
        self.assertIsNone(R.source_part_of_line('2026-12-11 "source":"finviz" HTTP 401', '"source":"finviz"'))
        self.assertIsNone(R.source_part_of_line(line, "finviz"))
        d = scratch("ready_scan_split")
        put(d + "/news_chain.log", line + "\n")
        rx = r"\b(401|403)\b|unauthori[sz]ed|forbidden|invalid api key"
        self.assertEqual(R.scan_lines([d + "/news_chain.log"], "2026-12-11", rx, '"source":"finviz"')[0], 0)
        self.assertEqual(R.scan_lines([d + "/news_chain.log"], "2026-12-11", rx, '"source":"alpaca"')[0], 0)
        n, ex = R.scan_lines([d + "/news_chain.log"], "2026-12-11", rx, '"source":"benzinga"')
        self.assertEqual(n, 1)
        self.assertTrue(ex.startswith("benzinga: resting"))
        own = line.replace('"error":""', '"error":"HTTP 403 forbidden"', 1)   # the first poll is finviz's
        put(d + "/news_chain.log", own + "\n")
        self.assertEqual(R.scan_lines([d + "/news_chain.log"], "2026-12-11", rx, '"source":"finviz"')[0], 1)
        self.assertEqual(R.scan_lines([d + "/news_chain.log"], "2026-12-11", rx, '"source":"alpaca"')[0], 0)

    # A284, A156
    def test_ready_release_is_an_acknowledgement(self):
        prod_root = scratch("ready_release")

        def put_run(r):
            put(prod_root + "/var/ready/2026-12-11_" + r["run"] + ".json", json.dumps(r))
        self.assertFalse(release_ready_hold(prod_root, "2026-12-10", T(8, 0), " ")[0])
        ok, out = release_ready_hold(prod_root, "2026-12-10", T(8, 0), "nothing held")
        self.assertTrue(ok)
        self.assertTrue(out.startswith("acknowledged:"))
        put_run(fake_run("0330", T(3, 30), [("key:benzinga", True), ("feed_probe", True)]))
        self.assertTrue(read_ready_block(prod_root, "2026-12-11").held)
        ok, out = release_ready_hold(prod_root, "2026-12-11", T(8, 5), "backup news works", ["key:benzinga", "feed_probe"])
        self.assertTrue(ok)
        self.assertIn("0330", out)
        self.assertIn("key:benzinga", out)
        b = read_ready_block(prod_root, "2026-12-11")
        self.assertFalse(b.held)
        self.assertEqual(len(b.spans), 1)
        self.assertEqual(b.spans[0].until, T(8, 5))
        self.assertEqual(len(read_ready_releases(prod_root, "2026-12-11")), 1)
        self.assertTrue(all(not g.enforce for g in ready_guards_for(True, b, False)))
        self.assertTrue(release_ready_hold(prod_root, "2026-12-11", T(8, 6), "again", ["anything"])[0])

    def test_ready_guard_never_holds_any_core(self):
        b = ready_block([fake_run("0330", T(3, 30), [("service:quotes", True)])])
        self.assertTrue(b.held)
        for g in (ready_guards_for(True, b, False), ready_guards_for(True, b, True), ready_guards_for(False, b, True)):
            self.assertEqual(len(g), 1)
            self.assertFalse(g[0].enforce)
            self.assertIn("keeps trading", g[0].why)

    def test_a_later_blocking_run_opens_a_new_hold_unless_waived(self):
        runs = [fake_run("0330", T(3, 30), [("a", True)]), fake_run("0900", T(9, 0), [("a", True)]),
                fake_run("1000", T(10, 0), [("b", True)])]
        rel = [{"schema": "ready_release/1", "day": "2026-12-11", "ts": T(8, 0), "reason": "x", "waive": ["a"]}]
        b = ready_block(runs, rel)
        self.assertEqual([(s.run, s.until) for s in b.spans], [("0330", T(8, 0)), ("1000", 0)])
        self.assertEqual(b.waived, ["a"])
        self.assertTrue(b.held)


if __name__ == "__main__":
    unittest.main()

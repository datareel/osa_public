# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The provider chain: paid primary first, free backups after; a fallback from a paid primary is logged, shown in
services/<service>/status.json, counted (FAIL) and alerted; the primary is probed on a short backoff; a free-only
chain on its backup is a WARN; records carry their source; nothing fetches while old_osa owns the feeds. Fake
providers only: nothing here touches the network."""
import copy
import os
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import provider_chain as pc
from osa.manager.alerts import AlertLog
from tests.scen import REPO, scratch


def fri(hh, mm):
    return cal.from_et(cal.parse_date("2026-12-11"), hh * 60 + mm)


def mon(hh, mm):
    return cal.from_et(cal.parse_date("2026-12-14"), hh * 60 + mm)


def repo_providers():
    return REPO + "/etc/providers.json"


def set_owner(prod_root, owner):
    json_io.atomic_write(prod_root + "/etc/feeds_owner.json", json_io.dumps({"schema": "feeds_owner/1", "owner": owner}) + "\n")


def make_root(name, osa_owns=True):
    prod_root = scratch("prov_" + name)
    if osa_owns:
        set_owner(prod_root, "osa")
    return prod_root


def chain_of(service, provs, probe=60, cap=300):
    return pc.ChainConfig(service, [pc.ProviderSpec(n, n, paid, "") for n, paid in provs], probe, cap)


class Fake:
    def __init__(self, up=()):
        self.up = set(up)
        self.asked = []

    def __call__(self, p):
        self.asked.append(p.name)
        ok = p.name in self.up
        return pc.Attempt(ok, "" if ok else "HTTP 503 from " + p.name)


def status_of(prod_root, svc):
    return json_io.read_json(pc.service_status_path(prod_root, svc))[0]


def alerts(prod_root):
    return json_io.read_jsonl(prod_root + "/var/alerts.jsonl")[0]


class Config(unittest.TestCase):
    def test_repo_providers_file_is_valid_and_paid_first(self):
        cfg, errs = pc.load_providers_file(repo_providers())
        self.assertEqual(errs, [])
        self.assertEqual(len(cfg.services), len(pc.service_names()))
        for name in pc.service_names():
            c = cfg.services[name]
            self.assertTrue(c.chain)
            self.assertEqual(c.primary().paid, name != "calendar")
            free_seen = False
            for p in c.chain:
                self.assertFalse(p.paid and free_seen)
                free_seen = free_seen or not p.paid
            # and a free backup; news (D46): the paid sources in the reference order (finviz, benzinga, alpaca), then
            # nasdaq, the free backup; the other free company news sources are supplements
            self.assertTrue(free_seen)
            if name == "news":
                self.assertEqual([p.name for p in c.chain], ["finviz", "benzinga", "alpaca", "nasdaq"])
                self.assertTrue(c.poll_all())   # every paid news source every cycle
                for s in ("finnhub", "google"):
                    self.assertIn(s, c.supplements)
                self.assertNotIn("nasdaq", c.supplements)
        self.assertEqual(cfg.services["news"].primary().name, "finviz")
        self.assertEqual(cfg.services["screener"].primary().name, "finviz_elite")
        self.assertEqual(cfg.services["quotes"].primary().name, "alpaca_sip")

    def refused(self, edit, want):
        j = json_io.read_json(repo_providers())[0]
        edit(j)
        cfg, errs = pc.load_providers(j)
        self.assertIsNone(cfg, "expected a refusal with %r" % want)
        self.assertTrue(any(want in e for e in errs), "expected %r in %r" % (want, errs))

    def test_config_validation_refuses_bad_files(self):
        s = lambda j: j["services"]
        self.refused(lambda j: j.__setitem__("extra", 1), "providers.extra: unknown key")
        self.refused(lambda j: j.__setitem__("schema", "providers/2"), "providers.schema")
        self.refused(lambda j: s(j)["news"].__setitem__("polling", 5), "services.news.polling: unknown key")
        self.refused(lambda j: s(j)["news"].__setitem__("poll", 5), 'services.news.poll: "first" or "all"')
        self.refused(lambda j: s(j)["news"].__setitem__("poll", "some"), ".poll")
        self.refused(lambda j: s(j)["news"]["chain"][0].__setitem__("api_key", "x"), "credential keys are refused")
        self.refused(lambda j: s(j)["news"]["chain"][0].__setitem__("token", "x"), "credential keys are refused")
        self.refused(lambda j: s(j)["quotes"]["chain"][0].__setitem__("title", "see example.com"), "names a host")
        self.refused(lambda j: s(j)["quotes"]["chain"][0].__setitem__("note", "https://x/y"), "names a host")
        self.refused(lambda j: s(j)["quotes"]["chain"][0].__setitem__("name", "Alpaca.SIP"), ".name: required")
        self.refused(lambda j: s(j)["quotes"]["chain"][0].pop("paid"), ".paid: required")

        def swap(j):
            c = s(j)["quotes"]["chain"]
            c[0], c[1] = c[1], c[0]
        self.refused(swap, "after free provider yfinance")
        self.refused(lambda j: s(j)["news"]["chain"].append(copy.deepcopy(s(j)["news"]["chain"][0])), "listed twice")
        self.refused(lambda j: s(j)["news"]["supplements"].append("finviz"), "also in the chain")
        self.refused(lambda j: s(j)["news"].__setitem__("chain", []), "a list of 1 to 12 providers")
        self.refused(lambda j: s(j).pop("options"), "services.options: missing")
        self.refused(lambda j: s(j).__setitem__("crypto", s(j)["news"]), "unknown data type")
        self.refused(lambda j: s(j)["news"].__setitem__("probe_sec", 1), "out of range")
        self.refused(lambda j: s(j)["news"].__setitem__("probe_cap_sec", 20), "must not be under probe_sec")
        self.refused(lambda j: s(j)["news"].__setitem__("probe_sec", "60"), "whole number")

    def test_feeds_owner_defaults_to_old_osa(self):
        prod_root = scratch("prov_owner")
        self.assertEqual(pc.read_feeds_owner(prod_root).owner, "old_osa")
        self.assertFalse(pc.read_feeds_owner(prod_root).from_file)
        json_io.atomic_write(prod_root + "/etc/feeds_owner.json", "{not json")
        self.assertFalse(pc.read_feeds_owner(prod_root).osa())
        self.assertNotEqual(pc.read_feeds_owner(prod_root).error, "")
        json_io.atomic_write(prod_root + "/etc/feeds_owner.json", '{"schema":"feeds_owner/1","owner":"osa_prod"}')
        self.assertFalse(pc.read_feeds_owner(prod_root).osa())
        json_io.atomic_write(prod_root + "/etc/feeds_owner.json", '{"schema":"feeds_owner/1","owner":"osa","extra":1}')
        self.assertFalse(pc.read_feeds_owner(prod_root).osa())
        set_owner(prod_root, "old_osa")
        self.assertTrue(not pc.read_feeds_owner(prod_root).osa() and pc.read_feeds_owner(prod_root).from_file)
        set_owner(prod_root, "osa")
        self.assertTrue(pc.read_feeds_owner(prod_root).osa())


class Chain(unittest.TestCase):
    def test_old_osa_owns_the_feeds_no_fetch_and_status_held(self):
        for with_file in (False, True):
            prod_root = make_root("held_file" if with_file else "held_nofile", False)
            if with_file:
                set_owner(prod_root, "old_osa")
            ch = pc.ProviderChain(chain_of("quotes", [("alpaca_sip", True), ("yfinance", False)]), prod_root)
            f = Fake(["alpaca_sip", "yfinance"])
            r = ch.run(fri(10, 0), f)
            self.assertEqual(f.asked, [])
            self.assertTrue(r.held and not r.ok)
            self.assertEqual(r.level, pc.HELD)
            s = status_of(prod_root, "quotes")
            self.assertEqual(s["last_error"], "old_osa owns the feeds (one poller per provider)")
            self.assertFalse(s["ok"] or s["on_fallback"] or s["paid_fallback"])
            self.assertEqual(pc.level_of(s), pc.HELD)
            self.assertEqual(alerts(prod_root), [])
            c = json_io.read_json(pc.service_dir(prod_root, "quotes") + "/chain.json")[0]
            self.assertEqual(c["feeds_owner"], "old_osa")

    def test_status_file_has_exactly_the_service_status_shape(self):
        prod_root = make_root("shape")
        ch = pc.ProviderChain(chain_of("news", [("finviz", True), ("finnhub", False)]), prod_root)
        ch.run(fri(10, 0), Fake(["finviz"]))
        s = status_of(prod_root, "news")
        self.assertEqual(set(s), {"schema", "service", "updated", "ok", "provider", "primary", "on_fallback",
                                  "paid_fallback", "last_ok", "last_error"})
        self.assertEqual(s["schema"], "service_status/1")
        self.assertEqual(s["updated"], "2026-12-11T10:00:00")
        self.assertTrue(s["ok"])
        self.assertEqual((s["provider"], s["primary"]), ("finviz", "finviz"))
        self.assertEqual(s["last_ok"], "2026-12-11T10:00:00")
        self.assertEqual(s["last_error"], "")
        self.assertEqual(pc.level_of(s), pc.PASS)
        self.assertEqual(alerts(prod_root), [])
        self.assertFalse(os.path.exists(pc.service_dir(prod_root, "news") + "/events.jsonl"))

    def test_paid_primary_down_backup_used_logged_alerted_fail(self):
        prod_root = make_root("paid_down")
        ch = pc.ProviderChain(chain_of("quotes", [("alpaca_sip", True), ("yfinance", False)]), prod_root)
        f = Fake(["alpaca_sip", "yfinance"])
        ch.run(fri(10, 0), f)
        f.up = {"yfinance"}
        f.asked = []
        r = ch.run(fri(10, 1), f)
        self.assertEqual(f.asked, ["alpaca_sip", "yfinance"])
        self.assertTrue(r.ok and r.provider == "yfinance")
        self.assertEqual(r.event, "fallback")
        self.assertEqual(r.level, pc.FAIL)
        self.assertTrue(r.alerted)
        s = status_of(prod_root, "quotes")
        self.assertTrue(s["on_fallback"] and s["paid_fallback"])
        self.assertEqual(s["last_error"], "alpaca_sip: HTTP 503 from alpaca_sip")
        al = alerts(prod_root)
        self.assertEqual(len(al), 1)
        self.assertEqual(al[0]["key"], "provider_fallback:quotes")
        self.assertEqual(al[0]["level"], "error")
        self.assertIn("PAID primary alpaca_sip", al[0]["text"])
        ev = json_io.read_jsonl(pc.service_dir(prod_root, "quotes") + "/events.jsonl")[0]
        self.assertEqual([(e["event"], e["level"]) for e in ev], [("fallback", "FAIL")])
        f.asked = []
        r = ch.run(fri(10, 1) + 30, f)
        self.assertEqual(f.asked, ["yfinance"])
        self.assertTrue(r.event == "" and not r.alerted and r.level == pc.FAIL)
        self.assertEqual(len(alerts(prod_root)), 1)
        rows = pc.read_service_rows(prod_root)
        self.assertEqual(sum(1 for row in rows if row.level == pc.FAIL), 1)
        q = [row for row in rows if row.service == "quotes"][0]
        self.assertIn("on backup yfinance, paid primary alpaca_sip down", pc.row_text(q))

    def test_primary_probed_on_short_backoff_and_switched_back(self):
        prod_root = make_root("recover")
        cfg = chain_of("screener", [("finviz_elite", True), ("nasdaq_screener", False)], 60, 300)
        ch = pc.ProviderChain(cfg, prod_root)
        f = Fake(["nasdaq_screener"])
        t = fri(9, 0)
        probes = []
        for s in range(0, 1200, 30):
            f.asked = []
            ch.run(t + s, f)
            if f.asked and f.asked[0] == "finviz_elite":
                probes.append(s)
        self.assertEqual(probes, [0, 60, 180, 420, 720, 1020])
        self.assertEqual(pc.level_of(status_of(prod_root, "screener")), pc.FAIL)
        f.up = {"finviz_elite", "nasdaq_screener"}
        f.asked = []
        r = ch.run(t + 1320, f)
        self.assertEqual(f.asked, ["finviz_elite"])
        self.assertEqual((r.provider, r.event), ("finviz_elite", "recovered"))
        s = status_of(prod_root, "screener")
        self.assertFalse(s["on_fallback"] or s["paid_fallback"])
        self.assertEqual(s["last_error"], "")
        self.assertEqual(pc.level_of(s), pc.PASS)
        ev = json_io.read_jsonl(pc.service_dir(prod_root, "screener") + "/events.jsonl")[0]
        self.assertEqual(len(ev), 2)
        self.assertEqual(ev[-1]["event"], "recovered")
        again = pc.ProviderChain(cfg, prod_root)
        self.assertEqual(again.state().mode, "primary")
        self.assertEqual(again.state().providers["finviz_elite"].failures_in_row, 0)

    def test_a_long_fallback_is_alerted_again_each_day(self):
        prod_root = make_root("daily")
        f = Fake(["yfinance"])
        cfg = chain_of("fundamentals", [("finviz_elite", True), ("yfinance", False)])
        ch = pc.ProviderChain(cfg, prod_root)
        ch.run(fri(10, 0), f)
        ch.run(fri(15, 0), f)
        self.assertEqual(len(alerts(prod_root)), 1)
        r = pc.ProviderChain(cfg, prod_root).run(mon(9, 0), f)
        self.assertTrue(r.event == "" and r.alerted)
        self.assertEqual(len(alerts(prod_root)), 2)

    def test_free_only_chain_fallback_is_warn_not_fail(self):
        prod_root = make_root("free_only")
        r = pc.ProviderChain(chain_of("options", [("free_a", False), ("free_b", False)]), prod_root).run(fri(10, 0), Fake(["free_b"]))
        self.assertTrue(r.ok and r.provider == "free_b")
        self.assertEqual(r.level, pc.WARN)
        s = status_of(prod_root, "options")
        self.assertTrue(s["on_fallback"] and not s["paid_fallback"])
        al = alerts(prod_root)
        self.assertEqual(len(al), 1)
        self.assertEqual(al[0]["level"], "warn")
        self.assertIn("(WARN)", al[0]["text"])

    def test_second_paid_provider_is_still_a_paid_fallback(self):
        prod_root = make_root("paid2")
        ch = pc.ProviderChain(chain_of("news", [("finviz", True), ("alpaca", True), ("finnhub", False)]), prod_root)
        r = ch.run(fri(10, 0), Fake(["alpaca"]))
        self.assertTrue(r.provider == "alpaca" and r.level == pc.FAIL)
        self.assertTrue(status_of(prod_root, "news")["paid_fallback"])

    def test_nothing_answers_is_a_fail_with_provider_empty(self):
        prod_root = make_root("all_down")
        r = pc.ProviderChain(chain_of("quotes", [("alpaca_sip", True), ("yfinance", False)]), prod_root).run(fri(10, 0), Fake())
        self.assertTrue(not r.ok and r.event == "down" and r.level == pc.FAIL)
        s = status_of(prod_root, "quotes")
        self.assertEqual((s["ok"], s["provider"], s["last_ok"]), (False, "", ""))
        self.assertEqual([a["key"] for a in alerts(prod_root)], ["provider_down:quotes"])

    def test_usable_and_record(self):
        prod_root = make_root("parts")
        ch = pc.ProviderChain(chain_of("quotes", [("alpaca_sip", True), ("yfinance", False)]), prod_root)
        self.assertEqual([p.name for p in ch.usable(fri(10, 0))], ["alpaca_sip", "yfinance"])
        r = ch.record(fri(10, 0), {"yfinance": pc.Attempt(True)})
        self.assertEqual((r.provider, r.event), ("yfinance", "fallback"))
        self.assertEqual([p.name for p in ch.usable(fri(10, 0) + 30)], ["yfinance"])
        set_owner(prod_root, "old_osa")
        self.assertEqual(ch.usable(fri(10, 5)), [])

    def test_json_records_are_tagged_with_their_source(self):
        recs = [{"symbol": "ABCD", "last": 1.5}, {"symbol": "EFGH", "source": "old"}]
        pc.tag_records(recs, "yfinance")
        self.assertEqual([r["source"] for r in recs], ["yfinance", "yfinance"])

    def test_paid_partial_warns_for_a_few_then_fails(self):
        # 12/24 (the engine's fam_fund cycle test): a paid partial of a few symbols is a WARN naming them; one left
        # unanswered the next cycle too is a FAIL, as is a cycle with many left out; a whole answer ends the streaks
        prod_root = make_root("partial_streak")
        ch = pc.ProviderChain(chain_of("fundamentals_fam", [("paidq", True), ("freeq", False)]), prod_root)
        ch.run(fri(10, 0), Fake(["paidq"]))
        ch.note_partial(fri(10, 0), "paidq", "freeq", ["QZAA", "QZBB"], ["QZBB"], 2)
        s = status_of(prod_root, "fundamentals_fam")
        self.assertFalse(s["partial"]["fail"])
        self.assertEqual(pc.level_of(s), pc.WARN)
        a = [x for x in alerts(prod_root) if x["key"] == "provider_partial:fundamentals_fam"]
        self.assertEqual((len(a), a[0]["level"]), (1, "warn"))
        self.assertIn("(WARN: a few left out;", a[0]["text"])
        streak = pc.service_dir(prod_root, "fundamentals_fam") + "/partial_streak.json"
        self.assertEqual(json_io.read_json(streak)[0]["unanswered"], {"QZAA": 1})
        ch.run(mon(10, 0), Fake(["paidq"]))   # the next cycle: QZAA unanswered again
        ch.note_partial(mon(10, 0), "paidq", "freeq", ["QZAA"], [], 2)
        s = status_of(prod_root, "fundamentals_fam")
        self.assertTrue(s["partial"]["fail"])
        self.assertEqual(pc.level_of(s), pc.FAIL)
        self.assertIn("unanswered 2 cycles in a row: QZAA", alerts(prod_root)[-1]["text"])
        ch.run(mon(11, 0), Fake(["paidq"]))   # a whole answer: the streak ended
        ch.note_partial(mon(11, 0), "paidq", "", [], [], 2)
        self.assertFalse(os.path.exists(streak))
        # many left out in one cycle (an outage): a FAIL at once (over max(2, asked / 50))
        self.assertEqual((pc.partial_warn_max(0), pc.partial_warn_max(200)), (2, 4))
        ch.run(mon(12, 0), Fake(["paidq"]))
        ch.note_partial(mon(12, 0), "paidq", "freeq", ["QZ%02d" % i for i in range(5)], [], 200)
        s = status_of(prod_root, "fundamentals_fam")
        self.assertTrue(s["partial"]["fail"])
        self.assertIn("over 4 left out", alerts(prod_root)[-1]["text"])
        # a free provider's partial stays a WARN
        self.assertEqual(pc.level_of({"schema": "service_status/1", "ok": True, "partial": {"paid": False, "fail": False}}),
                         pc.WARN)


class Alerts(unittest.TestCase):
    def test_daily_cap_and_rebuilt_counts(self):
        prod_root = scratch("alerts_cap")
        log = AlertLog(prod_root + "/var/alerts.jsonl", 2)
        self.assertEqual([log.raise_("k", "warn", "t", fri(10, i)) for i in range(4)], [True, True, False, False])
        self.assertEqual((log.written_today("k"), log.suppressed_today("k")), (2, 2))
        again = AlertLog(prod_root + "/var/alerts.jsonl", 2)
        self.assertFalse(again.raise_("k", "warn", "t", fri(11, 0)))
        self.assertTrue(again.raise_("k", "warn", "t", mon(9, 0)))
        self.assertEqual(again.status(), {"day": "2026-12-14", "daily_cap": 2, "written": {"k": 1}, "suppressed": {}})
        rec = alerts(prod_root)[0]
        self.assertEqual(rec, {"time": "2026-12-11T10:00:00", "day": "2026-12-11", "key": "k", "level": "warn",
                               "text": "t", "source": "osa_manager"})


if __name__ == "__main__":
    unittest.main()

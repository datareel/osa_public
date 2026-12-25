# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news service on the provider chain (the news part of the engine's provider tests): the chain polls all three
paid sources every cycle and merges their items, a paid source that fails is a FAIL naming it, none answering is the
hard fail, the free backup is asked only when every paid source is down (a fallback FAIL), the staleness check watches
every paid chain source (the backup only while the chain is on it); nothing is asked while the reference project owns the feeds; a free
source with no paid backup answering 403 is shown, backed off and alerted once. Answers come from a scripted fetcher
and the synthetic recorded folder (tests/fixtures/news/replay_2026-12-11); no network."""
import os
import shutil
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import provider_chain as pc
from osa.data.news.service import (job_enabled, load_recorded, poll_chain, poll_supplement, watched_sources)
from osa.data.news.source import Fetcher, Response, load_status
from osa.data.news.sources import make_source
from osa.data.news.store import Store
from tests.scen import REPO, scratch


def fri(hh, mm):
    return cal.from_et(cal.parse_date("2026-12-11"), hh * 60 + mm)


def set_owner(prod_root, owner):
    json_io.atomic_write(prod_root + "/etc/feeds_owner.json", '{"owner": "%s", "schema": "feeds_owner/1"}\n' % owner)


def make_root(name, osa_owns=True):
    prod_root = scratch("prov_" + name)
    if osa_owns:
        set_owner(prod_root, "osa")
    return prod_root


def status_of(prod_root, svc):
    j, _ = json_io.read_json(pc.service_status_path(prod_root, svc))
    return j if isinstance(j, dict) else {}


def alerts(prod_root):
    return json_io.read_jsonl(prod_root + "/var/alerts.jsonl")[0]


def alerts_with(prod_root, key):
    return sum(1 for a in alerts(prod_root) if a.get("key") == key)


FINVIZ_EMPTY = "Title,Source,Date,Url,Category,Ticker\n"
NASDAQ_EMPTY = '{"data": {"rows": []}, "status": {"rCode": 200}}'
BZ = REPO + "/tests/fixtures/news/benzinga/news.json"


class BySource(Fetcher):
    """answers by source: a recorded body for some, an HTTP status for others; counts what was asked"""

    def __init__(self):
        self.ans = {}
        self.asked = []

    def get(self, req):
        self.asked.append(req.source)
        return self.ans.get(req.source, Response(0, "", "no script"))


def first_of(rec, source):
    for r in rec:
        if r.source == source and r.status == 200:
            return r
    return None


def providers():
    cfg, errs = pc.load_providers_file(REPO + "/etc/providers.json")
    assert cfg is not None, errs
    return cfg


class NewsProviders(unittest.TestCase):
    def tearDown(self):
        for n in ("news_all", "news_reqs", "news_dedupe", "news_one_fail", "news_all_down", "news_backup", "news_held",
                  "halts403"):
            shutil.rmtree(scratch("prov_" + n), ignore_errors=True)

    def test_news_chain_polls_all_three_paid_sources_every_cycle(self):
        # finviz, benzinga and alpaca are each asked every cycle (poll "all")
        rec, why = load_recorded(REPO + "/tests/fixtures/news/replay_2026-12-11")
        self.assertIsNotNone(rec, why)
        fz, al = first_of(rec, "finviz"), first_of(rec, "alpaca")
        self.assertTrue(fz and al)
        cfg = providers()
        self.assertTrue(cfg.services["news"].poll_all())
        prod_root = make_root("news_all")
        store = Store(prod_root, 3650)
        ch = pc.ProviderChain(cfg.services["news"], prod_root)
        f = BySource()
        f.ans["finviz"] = Response(200, fz.body, "")
        f.ans["benzinga"] = Response(200, "[]", "")
        f.ans["alpaca"] = Response(200, al.body, "")
        watch = al.symbols or ["NVDA"]
        now = al.t
        r = poll_chain(ch, f, store, prod_root, watch, now)
        self.assertTrue(r.cycle.ok)
        self.assertEqual(r.cycle.level, pc.PASS)
        self.assertEqual(r.cycle.provider, "finviz")   # the first that answered
        self.assertEqual(f.asked, ["finviz", "benzinga", "alpaca"])
        self.assertEqual(len(r.polls), 3)
        s = status_of(prod_root, "news")
        self.assertEqual(s.get("poll"), "all")
        self.assertEqual((s["failed"], s["paid_failed"]), ([], []))
        self.assertFalse(s.get("on_fallback", True))
        apis = set()
        for name in os.listdir(prod_root + "/news/items"):
            if name.endswith(".jsonl"):
                for line in json_io.read_jsonl(prod_root + "/news/items/" + name)[0]:
                    apis.add(line.get("api"))
        self.assertIn("alpaca", apis)
        jobs = prod_root + "/jobs.json"   # the staleness check watches every chain source
        json_io.atomic_write(jobs, '{"jobs":[{"name":"news_chain","enabled":true},{"name":"news_source_sec","enabled":true}]}')
        self.assertEqual(watched_sources(jobs, cfg.services["news"], prod_root), ["sec", "finviz", "benzinga", "alpaca"])
        f.asked = []   # the next cycle, a minute later: all three again
        poll_chain(ch, f, store, prod_root, watch, now + 60)
        self.assertEqual(f.asked, ["finviz", "benzinga", "alpaca"])

    def test_news_chain_requests_per_cycle(self):
        # 500 watched symbols at the defaults: finviz 400 in batches of 10 (40), benzinga 500 in 50 (10), alpaca 500
        # in 30 (17): 67 requests a cycle
        cfg = providers()
        prod_root = make_root("news_reqs")
        ch = pc.ProviderChain(cfg.services["news"], prod_root)
        f = BySource()
        f.ans["finviz"] = Response(200, FINVIZ_EMPTY, "")
        f.ans["benzinga"] = Response(200, "[]", "")
        f.ans["alpaca"] = Response(200, '{"news": []}', "")
        r = poll_chain(ch, f, Store(prod_root, 3650), prod_root, ["S%d" % (1000 + i) for i in range(500)], fri(10, 0))
        self.assertTrue(r.cycle.ok and r.cycle.level == pc.PASS)
        n = {k: f.asked.count(k) for k in set(f.asked)}
        self.assertEqual(n, {"finviz": 40, "benzinga": 10, "alpaca": 17})
        self.assertEqual(len(f.asked), 67)

    def test_news_chain_dedupes_the_same_story_across_sources(self):
        # benzinga and alpaca carry the same story (same headline and day, different ids and URLs): one stored item
        # with both apis and the symbols of both; a different story with the same URL stays its own item
        cfg = providers()
        prod_root = make_root("news_dedupe")
        store = Store(prod_root, 3650)
        ch = pc.ProviderChain(cfg.services["news"], prod_root)
        f = BySource()
        f.ans["finviz"] = Response(200, FINVIZ_EMPTY, "")
        f.ans["benzinga"] = Response(200, json_io.read_text(BZ), "")
        f.ans["alpaca"] = Response(200, """{"news": [
    {"id": 77, "headline": "ABCD Quarterly Sales Top Forecasts As Orders Climb", "created_at": "2026-12-11T14:36:00Z",
     "symbols": ["ABCD", "IJKL"], "url": "https://other.example.invalid/abcd", "summary": "", "source": "benzinga"},
    {"id": 78, "headline": "IJKL Board Names New Chief Financial Officer", "created_at": "2026-12-11T14:40:00Z",
     "symbols": ["IJKL"], "url": "https://www.example.com/news/efgh-target", "summary": "", "source": "benzinga"}]}""", "")   # public-endpoint: none (an example.com test URL, never fetched)
        now = fri(10, 30)
        r = poll_chain(ch, f, store, prod_root, ["ABCD", "EFGH", "IJKL"], now)
        self.assertTrue(r.cycle.ok)
        items = store.day_items("2026-12-11")
        self.assertEqual(len(items), 4)   # benzinga's 3 + alpaca's new story
        abcd = [i for i in items if i.title.startswith("ABCD Quarterly Sales")]
        self.assertEqual(len(abcd), 1)
        self.assertEqual(abcd[0].apis, ["benzinga", "alpaca"])
        self.assertIn("IJKL", abcd[0].symbols)
        poll_chain(ch, f, store, prod_root, ["ABCD", "EFGH", "IJKL"], now + 60)   # the same answers again: nothing new
        self.assertEqual(len(store.day_items("2026-12-11")), 4)

    def test_news_chain_paid_source_failure_is_a_fail_naming_it(self):
        cfg = providers()
        prod_root = make_root("news_one_fail")
        store = Store(prod_root, 3650)
        ch = pc.ProviderChain(cfg.services["news"], prod_root)
        f = BySource()
        f.ans["finviz"] = Response(200, FINVIZ_EMPTY, "")
        f.ans["benzinga"] = Response(500, "", "")
        f.ans["alpaca"] = Response(200, '{"news": []}', "")
        now = fri(10, 0)
        r = poll_chain(ch, f, store, prod_root, ["ABCD"], now)
        self.assertTrue(r.cycle.ok)                  # news still flows from finviz and alpaca
        self.assertEqual(r.cycle.level, pc.WARN)     # A284: a paid source is down, the others answer: WARN
        self.assertEqual(r.cycle.event, "failed")
        s = status_of(prod_root, "news")
        self.assertEqual(s["paid_failed"], ["benzinga"])
        self.assertTrue(s.get("last_error", "").startswith("benzinga: HTTP 500"), s.get("last_error"))
        self.assertEqual(pc.level_of(s), pc.WARN)
        self.assertEqual(alerts_with(prod_root, "provider_failed:news:benzinga"), 1)
        self.assertEqual(alerts_with(prod_root, "provider_down:news"), 0)
        al = alerts(prod_root)
        self.assertTrue(al and al[-1].get("level") == "error" and "PAID provider benzinga failed" in al[-1].get("text", ""))
        rows = [row for row in pc.read_service_rows(prod_root) if row.service == "news"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].level, pc.WARN)
        self.assertIn("benzinga failing", pc.row_text(rows[0]))
        f.asked = []   # the next cycles: benzinga rests, no second alert the same day
        poll_chain(ch, f, store, prod_root, ["ABCD"], now + 30)
        self.assertNotIn("benzinga", f.asked)
        self.assertEqual(pc.level_of(status_of(prod_root, "news")), pc.WARN)
        poll_chain(ch, f, store, prod_root, ["ABCD"], now + 120)   # asked again, fails again
        self.assertEqual(alerts_with(prod_root, "provider_failed:news:benzinga"), 1)
        f.ans["finviz"] = Response(403, "", "")   # finviz failing is the same kind of FAIL: no fallback any more
        f.ans["benzinga"] = Response(200, "[]", "")
        r3 = poll_chain(ch, f, store, prod_root, ["ABCD"], now + 600)
        s3 = status_of(prod_root, "news")
        self.assertTrue(r3.cycle.ok and not s3.get("on_fallback", True) and not s3.get("paid_fallback", True))
        self.assertEqual(s3["paid_failed"], ["finviz"])
        self.assertEqual(alerts_with(prod_root, "provider_failed:news:finviz"), 1)
        self.assertEqual(alerts_with(prod_root, "provider_fallback:news"), 0)
        f.ans["finviz"] = Response(200, FINVIZ_EMPTY, "")   # all answering again: PASS
        poll_chain(ch, f, store, prod_root, ["ABCD"], now + 600 + 1800)   # after finviz's 403 rest (A247: 30 minutes)
        self.assertEqual(pc.level_of(status_of(prod_root, "news")), pc.PASS)

    def test_news_chain_all_paid_sources_down_is_a_hard_fail(self):
        cfg = providers()
        prod_root = make_root("news_all_down")
        ch = pc.ProviderChain(cfg.services["news"], prod_root)
        f = BySource()
        f.ans["finviz"] = Response(403, "", "")
        f.ans["benzinga"] = Response(500, "", "")
        f.ans["alpaca"] = Response(0, "", "no answer from alpaca_news: timeout")
        r = poll_chain(ch, f, Store(prod_root, 3650), prod_root, ["ABCD"], fri(10, 0))
        self.assertFalse(r.cycle.ok)
        self.assertEqual(r.cycle.event, "down")
        self.assertEqual(r.cycle.level, pc.FAIL)
        s = status_of(prod_root, "news")
        self.assertFalse(s.get("ok", True))
        self.assertEqual(len(s["paid_failed"]), 3)
        self.assertEqual(alerts_with(prod_root, "provider_down:news"), 1)
        for n in ("finviz", "benzinga", "alpaca"):
            self.assertEqual(alerts_with(prod_root, "provider_failed:news:" + n), 1)
        self.assertIn("nasdaq", f.asked)   # the free backup was asked too: no alert of its own
        self.assertEqual(alerts_with(prod_root, "provider_failed:news:nasdaq"), 0)
        self.assertEqual(alerts_with(prod_root, "provider_fallback:news"), 0)

    def test_news_chain_nasdaq_is_the_backup_only_when_every_paid_source_is_down(self):
        cfg = providers()
        prod_root = make_root("news_backup")
        store = Store(prod_root, 3650)
        ch = pc.ProviderChain(cfg.services["news"], prod_root)
        f = BySource()
        f.ans["finviz"] = Response(200, FINVIZ_EMPTY, "")
        f.ans["benzinga"] = Response(500, "", "")
        f.ans["alpaca"] = Response(200, '{"news": []}', "")
        f.ans["nasdaq"] = Response(200, NASDAQ_EMPTY, "")
        now = fri(10, 0)
        poll_chain(ch, f, store, prod_root, ["ABCD"], now)   # one paid source down: the backup is not asked, not "failing"
        self.assertNotIn("nasdaq", f.asked)
        self.assertEqual(status_of(prod_root, "news")["failed"], ["benzinga"])
        self.assertEqual(alerts_with(prod_root, "provider_fallback:news"), 0)
        f.ans["finviz"] = Response(403, "", "")   # all three paid sources down: the backup answers, a FAIL
        f.ans["alpaca"] = Response(0, "", "no answer from alpaca_news: timeout")
        f.asked = []
        r = poll_chain(ch, f, store, prod_root, ["ABCD"], now + 120)
        self.assertIn("nasdaq", f.asked)
        self.assertTrue(r.cycle.ok)
        self.assertEqual(r.cycle.event, "fallback")
        self.assertEqual(r.cycle.level, pc.FAIL)
        self.assertEqual(r.cycle.provider, "nasdaq")
        s = status_of(prod_root, "news")
        self.assertTrue(s.get("on_fallback") and s.get("paid_fallback"))
        self.assertEqual(s.get("provider"), "nasdaq")
        self.assertEqual(len(s["paid_failed"]), 3)
        self.assertEqual(pc.level_of(s), pc.FAIL)
        self.assertEqual(alerts_with(prod_root, "provider_fallback:news"), 1)   # the fallback FAIL ...
        for n in ("finviz", "benzinga", "alpaca"):                         # ... on top of one FAIL per paid source
            self.assertEqual(alerts_with(prod_root, "provider_failed:news:" + n), 1)
        self.assertEqual(alerts_with(prod_root, "provider_down:news"), 0)
        fb = [a for a in alerts(prod_root) if a.get("key") == "provider_fallback:news"]
        self.assertTrue(fb[-1].get("level") == "error" and "free backup nasdaq" in fb[-1].get("text", ""))
        jobs = prod_root + "/jobs.json"   # the staleness check watches the backup only while the chain is on it
        json_io.atomic_write(jobs, '{"jobs":[{"name":"news_chain","enabled":true}]}')
        self.assertEqual(watched_sources(jobs, cfg.services["news"], prod_root), ["finviz", "benzinga", "alpaca", "nasdaq"])
        poll_chain(ch, f, store, prod_root, ["ABCD"], now + 150)   # still down: the backup again, no second fallback alert
        self.assertEqual(alerts_with(prod_root, "provider_fallback:news"), 1)
        self.assertEqual(status_of(prod_root, "news").get("provider"), "nasdaq")
        f.ans["finviz"] = Response(200, FINVIZ_EMPTY, "")   # the paid sources answer again: recovered
        f.ans["benzinga"] = Response(200, "[]", "")
        f.ans["alpaca"] = Response(200, '{"news": []}', "")
        f.asked = []
        r = poll_chain(ch, f, store, prod_root, ["ABCD"], now + 120 + 1800)   # after finviz's 403 rest (A247)
        self.assertNotIn("nasdaq", f.asked)
        self.assertEqual(r.cycle.event, "recovered")
        self.assertEqual(pc.level_of(status_of(prod_root, "news")), pc.PASS)
        self.assertEqual(watched_sources(jobs, cfg.services["news"], prod_root), ["finviz", "benzinga", "alpaca"])

    def test_news_chain_held_while_the_reference_owns_the_feeds_even_with_the_job_enabled(self):
        cfg = providers()
        prod_root = make_root("news_held", False)
        json_io.atomic_write(prod_root + "/etc/jobs.json", '{"jobs":[{"name":"news_chain","enabled":true}]}')
        self.assertTrue(job_enabled(prod_root + "/etc/jobs.json", "news_chain"))
        store = Store(prod_root, 3650)
        ch = pc.ProviderChain(cfg.services["news"], prod_root)
        f = BySource()
        r = poll_chain(ch, f, store, prod_root, ["NVDA"], fri(10, 0))
        self.assertTrue(r.cycle.held)
        self.assertEqual(f.asked, [])
        self.assertEqual(r.polls, [])
        self.assertEqual(pc.level_of(status_of(prod_root, "news")), pc.HELD)
        self.assertEqual(status_of(prod_root, "news").get("last_error"), pc.FEEDS_HELD)

    def test_halts_403_is_shown_backed_off_and_alerted_once(self):
        prod_root = make_root("halts403")
        store = Store(prod_root, 3650)
        src = make_source("nasdaq_halts")                   # backoff base 60 s, cap 900 s
        f = BySource()
        f.ans["nasdaq_halts"] = Response(403, "Forbidden", "")
        t = fri(10, 0)
        r = poll_supplement(src, f, store, prod_root, [], t)
        self.assertEqual(len(f.asked), 1)
        st = load_status(prod_root, "nasdaq_halts")
        self.assertEqual(st.last_http, 403)
        self.assertEqual(st.failures_in_row, 1)
        self.assertTrue(st.blocked)
        for b in st.blocked.values():
            self.assertEqual(b.http, 403)
            self.assertEqual(b.until, t + 60)
        self.assertIn("HTTP 403", st.last_error)
        s = status_of(prod_root, "news_nasdaq_halts")
        self.assertEqual(s.get("schema"), "service_status/1")
        self.assertEqual(s.get("service"), "news_nasdaq_halts")
        self.assertTrue(not s.get("ok", True) or s.get("on_fallback", False))
        self.assertIn("HTTP 403", s.get("last_error", ""))
        self.assertEqual(pc.level_of(s), pc.FAIL)
        self.assertTrue(r.cycle.event == "down" and r.cycle.alerted)
        for k in range(1, 41):
            poll_supplement(src, f, store, prod_root, [], t + 30 * k)
        self.assertLess(len(f.asked), 10)                   # backed off: no request while blocked
        st = load_status(prod_root, "nasdaq_halts")
        self.assertGreaterEqual(st.failures_in_row, 2)
        for b in st.blocked.values():
            self.assertGreater(b.until, t + 60)
        al = alerts(prod_root)
        self.assertEqual(sum(1 for a in al if a.get("key") == "provider_down:news_nasdaq_halts"), 1)
        self.assertEqual(len(al), 1)
        seen = False
        for row in pc.read_service_rows(prod_root):
            if row.service == "news_nasdaq_halts":
                seen = row.level == pc.FAIL
        self.assertTrue(seen)


if __name__ == "__main__":
    unittest.main()

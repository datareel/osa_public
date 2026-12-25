# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news service: sources (parse, failure and recovery, 403 backoff), the store (dedupe, crash mid-write),
staleness alerts (once per cap), the fail-safe news veto, and the replay of a recorded news day against the day
files the reference engine's `news replay` wrote from the same synthetic answers
(tests/fixtures/news/replay_2026-12-11/make_goldens.sh). Nothing fetches: answers are scripted or recorded
(tests/fixtures/news)."""
import json
import os
import shutil
import time
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import provider_chain as pc
from osa.data.news.alert import alerts_path, alerts_today
from osa.data.news.item import (When, et_day, item_id, iso_utc, make_item, normalize_title, parse_when, sha1_hex,
                                 to_line)
from osa.data.news.service import (Recorded, StaleSettings, check_staleness, load_recorded, poll_source, replay)
from osa.data.news.source import (DisabledFetcher, Fetcher, Request, Response, SourceStatus, backoff_sec,
                                   blocking_status, load_status, save_status, status_path)
from osa.data.news.sources import make_source, source_names
from osa.data.news.store import Store
from osa.data.news.view import NewsView, news_gate
from osa.settings.settings import TradeSettings, load_core_config
from tests.scen import REPO, scratch

FX = REPO + "/tests/fixtures/news"


def et(y, m, d, hh, mm):
    return cal.from_et(cal.parse_date("%04d-%02d-%02d" % (y, m, d)), hh * 60 + mm)


def fri(hh, mm):
    return et(2026, 12, 11, hh, mm)


class Scripted(Fetcher):
    def __init__(self, answers=None):
        self.answers = answers or []
        self.next = 0
        self.asked = []

    def get(self, r):
        self.asked.append(r)
        if self.next < len(self.answers):
            self.next += 1
            return self.answers[self.next - 1]
        return self.answers[-1] if self.answers else Response(0, "", "no script")



class Sleepy(Fetcher):
    """a nasdaq stub that sleeps sleep_s a request and answers an empty page"""

    def __init__(self, sleep_s=0.0):
        self.sleep_s = sleep_s
        self.asked = []

    def get(self, r):
        self.asked.append(r)
        if self.sleep_s:
            time.sleep(self.sleep_s)
        return Response(200, '{"data": {"rows": []}, "status": {"rCode": 200}}', "")


class Pacer(Fetcher):
    """records each pace call (rate per minute) and answers an empty news page"""

    def __init__(self):
        self.paced = []

    def pace(self, r, rate_per_min):
        self.paced.append(rate_per_min)

    def get(self, r):
        return Response(200, '{"news": []}', "")


def halts_body(sym, code):
    return ('<?xml version="1.0" encoding="utf-8"?><rss version="2.0" xmlns:ndaq="http://www.nasdaqtrader.com/"><channel>'
            "<item><title>" + sym + "</title><ndaq:HaltDate>12/11/2026</ndaq:HaltDate><ndaq:HaltTime>10:01:02.123"
            "</ndaq:HaltTime><ndaq:IssueSymbol>" + sym + "</ndaq:IssueSymbol><ndaq:IssueName>" + sym +
            " Inc</ndaq:IssueName><ndaq:Market>NASDAQ</ndaq:Market><ndaq:ReasonCode>" + code +
            "</ndaq:ReasonCode><ndaq:ResumptionDate></ndaq:ResumptionDate><ndaq:ResumptionTradeTime>"
            "</ndaq:ResumptionTradeTime></item></channel></rss>")


def item(api, title, t, syms=("ABCD",), url="", fetched=0):
    return make_item(api, title, When.at(t), list(syms), url, "", "Test Wire", "news", None, fetched or t)


def veto_on(policy):
    t = TradeSettings()
    t.news_veto = True
    t.news_stale_policy = policy
    return t


class Items(unittest.TestCase):
    def test_times_parse(self):
        t = fri(9, 35)
        for s in ("2026-12-11 09:35:00", "2026-12-11T14:35:00Z", "2026-12-11T09:35:00-05:00",
                  "Fri, 11 Dec 2026 14:35:00 GMT", "Fri, 11 Dec 2026 09:35:00 -0500", "Fri, 11 Dec 2026 09:35:00 EST",
                  "12/11/2026 09:35:00"):
            self.assertEqual(parse_when(When.of_text(s)), t, s)
        self.assertEqual(parse_when(When.of_text("Dec 11, 2026")), fri(0, 0))
        self.assertEqual(parse_when(When.of_number(float(t))), t)
        self.assertEqual(parse_when(When.of_number(float(t) * 1000)), t)
        self.assertIsNone(parse_when(When.of_text("yesterday")))
        self.assertIsNone(parse_when(When.of_text("2026-13-11")))
        self.assertEqual(iso_utc(t), "2026-12-11T14:35:00Z")
        self.assertEqual(et_day(fri(23, 30)), "2026-12-11")

    def test_make_item_cleans(self):
        i = make_item("x", "  <b>Acme</b> &amp; Co.\n\tprices $5 million public offering  ", When.at(fri(8, 0)),
                      [" abcd ", "ABCD", "brk/b", "1BAD", "toolongsymbol"], "u", "", "P", "weird_kind", None, fri(8, 1))
        self.assertIsNotNone(i)
        self.assertEqual(i.title, "Acme & Co. prices $5 million public offering")
        self.assertEqual(i.symbols, ["ABCD", "BRK.B"])
        self.assertEqual((i.kind, i.rating, i.rating_rule), ("news", "down_lot", "offering"))
        self.assertIsNone(make_item("x", "", When.at(fri(8, 0)), ["ABCD"], "", "", "", "news", None, 0))
        self.assertIsNone(make_item("x", "t", When.of_text("never"), ["ABCD"], "", "", "", "news", None, 0))
        self.assertIsNone(make_item("x", "t", When.at(fri(8, 0)), ["123"], "", "", "", "news", None, 0))
        self.assertEqual(normalize_title("Acme Beats Q3 - Reuters"), "acme beats q3")
        self.assertEqual(item_id("Acme Beats Q3 - Reuters", fri(8, 0)), item_id("ACME beats Q3!", fri(17, 0)))
        self.assertNotEqual(item_id("Acme Beats Q3", fri(8, 0)), item_id("Acme Beats Q3", fri(8, 0) + 86400))
        self.assertEqual(sha1_hex("abc"), "a9993e364706816aba3e25717850c26c9cd0d89d")


class Sources(unittest.TestCase):
    def test_every_source_parses_its_recorded_answer(self):
        root = scratch("src_parse")
        os.makedirs(root + "/news/sec", exist_ok=True)
        shutil.copyfile(FX + "/replay_2026-12-11/company_tickers.json", root + "/news/sec/company_tickers.json")
        self.assertEqual(len(source_names()), 11)
        rec, why = load_recorded(FX + "/replay_2026-12-11")
        self.assertIsNotNone(rec, why)
        # benzinga is not in the 12/11 recording: its synthetic answer, fixtures/news/benzinga/news.json
        bz = Recorded()
        bz.source, bz.label, bz.symbols, bz.t = "benzinga", "benzinga_news", ["ABCD", "EFGH", "IJKL"], fri(10, 30)
        bz.status, bz.body = 200, json_io.read_text(FX + "/benzinga/news.json")
        # A477: massive and marketaux are not in the recording either (synthetic answers, fixtures/news/free)
        added = {}
        for n in ("massive", "marketaux"):
            r = Recorded()
            r.source, r.symbols, r.t = n, ["ABCD"] if n == "massive" else ["ABCD", "EFGH"], fri(10, 30)
            r.status, r.body = 200, json_io.read_text(FX + "/free/" + n + ".json")
            added[n] = r
        for name in source_names():
            src = make_source(name)
            src.set_data_root(root)
            a = bz if name == "benzinga" else added[name] if name in added else next(
                (r for r in rec if r.source == name and r.status == 200), None)
            self.assertIsNotNone(a, name)
            reqs = src.requests(a.symbols or ["NVDA"], fri(0, 0), a.t)
            self.assertTrue(reqs)
            req = reqs[0]
            req.symbols = a.symbols
            req.since = 0
            p = src.parse(req, a.body, a.t)
            self.assertTrue(p.ok and p.items, name + ": " + p.error)
            for i in p.items:
                self.assertEqual(i.api, name)
                self.assertTrue(i.id and i.title and i.symbols and i.rating)

    def test_news_chain_order_is_the_paid_sources(self):
        # finviz, benzinga, alpaca (all paid), then nasdaq, the free backup asked only when all three fail or rest;
        # the other free company news sources are supplements; every cycle asks all three
        cfg, errs = pc.load_providers_file(REPO + "/etc/providers.json")
        self.assertIsNotNone(cfg, errs)
        news = cfg.services["news"]
        self.assertEqual([p.name for p in news.chain], ["finviz", "benzinga", "alpaca", "nasdaq"])
        for p in news.chain:
            self.assertEqual(p.paid, p.name != "nasdaq")
        self.assertNotIn("nasdaq", news.supplements)
        self.assertNotIn("benzinga", news.supplements)
        self.assertTrue(news.poll_all())
        n = source_names()
        self.assertTrue(n.index("finviz") < n.index("benzinga") < n.index("alpaca") < n.index("finnhub"))

    def test_benzinga_requests_match_the_engine(self):
        src = make_source("benzinga")
        self.assertEqual(src.kind(), "batch")
        st = src.settings   # poll 60 s, 500 symbols, batches of 50; its 30 a minute is the shared limiter's entry
        self.assertEqual((st.poll_sec, st.max_symbols, st.batch_size, st.rate_per_min, st.lookback_hours),
                         (60, 500, 50, 0, 72))
        w = ["S%d" % (1000 + i) for i in range(500)]
        reqs = src.requests(w, fri(0, 0) - 72 * 3600, fri(9, 0))
        self.assertEqual(len(reqs), 10)
        for i, r in enumerate(reqs):
            self.assertEqual((r.label, r.key_record, r.url), ("benzinga_news", "news/benzinga", ""))
            self.assertEqual(len(r.symbols), 50)
            self.assertEqual(r.symbols[0], w[i * 50])
            self.assertEqual(r.params, [("tickers", ",".join(r.symbols)), ("pageSize", "100"),
                                        ("displayOutput", "abstract"), ("dateFrom", "2026-12-08")])
        # the twin's own feed adds the engine's key parameter (first, a placeholder) and header
        from osa.data.feeds import endpoints
        lp = endpoints.news(reqs[0])
        self.assertEqual(lp.params[0], ("token", "{key:token}"))
        self.assertEqual(lp.params[1:], reqs[0].params)
        self.assertIn(("Accept", "application/json"), lp.headers)
        one = src.requests(w[:70], fri(9, 0), fri(9, 0))
        self.assertEqual([len(r.symbols) for r in one], [50, 20])

    def test_benzinga_parses_a_canned_answer(self):
        body = json_io.read_text(FX + "/benzinga/news.json")
        src = make_source("benzinga")
        req = src.requests(["ABCD", "EFGH", "IJKL"], fri(0, 0), fri(10, 30))[0]
        p = src.parse(req, body, fri(10, 30))
        self.assertTrue(p.ok, p.error)
        self.assertEqual(len(p.items), 3)   # 5 stories: one names only a symbol outside the batch, one has no time
        a, b, c = p.items
        self.assertEqual((a.api, a.publisher, a.symbols, a.time, a.kind), ("benzinga", "Benzinga", ["ABCD"], fri(9, 35), "news"))
        self.assertEqual(a.url, "https://www.example.com/news/abcd-sales")   # public-endpoint: none (an example.com test URL, never fetched)
        self.assertEqual(a.summary, "ABCD said quarterly sales came in above forecasts.")
        self.assertEqual(a.source_id, "61000001")
        self.assertEqual(b.symbols, ["EFGH"])   # ZZZZ was not asked about
        self.assertEqual(b.kind, "analyst")
        self.assertEqual(c.kind, "press_release")
        self.assertEqual(c.rating, "down_lot")   # an offering
        arr = json.loads(body)
        self.assertEqual(len(src.parse(req, json.dumps({"data": arr}), fri(10, 30)).items), 3)
        self.assertEqual(len(src.parse(req, json.dumps({"news": arr}), fri(10, 30)).items), 3)
        e = src.parse(req, "[]", fri(10, 30))
        self.assertTrue(e.ok and not e.items)
        plain = src.parse(req, '[{"id": 9, "created": "2026-12-11T15:00:00Z", "title": "IJKL news", "stocks": ["IJKL"]}]',
                          fri(10, 30))
        self.assertTrue(plain.ok and len(plain.items) == 1 and plain.items[0].symbols == ["IJKL"])

    def test_benzinga_error_path_never_carries_the_key(self):
        src = make_source("benzinga")
        p = src.parse(Request(), '{"error": "bad url ?token=abcdef0123456789&tickers=X"}', fri(9, 0))
        self.assertFalse(p.ok)
        self.assertNotIn("abcdef0123456789", p.error)
        self.assertIn("token=...", p.error)
        prod_root = scratch("bz_key")
        r = poll_source(src, Scripted([Response(200, '{"message": "invalid token=FAKEbz0123"}', "")]), Store(prod_root), prod_root,
                        ["ABCD", "EFGH"], fri(9, 0))
        self.assertTrue(r.ran)
        self.assertEqual(r.ok, 0)
        self.assertTrue(r.error.startswith("benzinga: invalid token"), r.error)
        self.assertNotIn("FAKEbz", r.error)
        self.assertNotIn("FAKEbz", json_io.read_text(status_path(prod_root, "benzinga")))

    def test_paid_news_sources_are_paced_like_the_engine(self):
        # the shared limits (etc/rate_limits.json): benzinga 30 a minute, finviz 30, finnhub 50; alpaca news keeps
        # its own per-source 60 a minute (its domain also carries the market data)
        lim, _ = json_io.read_json(REPO + "/etc/rate_limits.json")
        prov = lim["providers"]
        for name, per_min in (("benzinga", 30), ("finviz", 30), ("finnhub", 50)):
            self.assertEqual(prov[name]["rate_per_min"], per_min)
        self.assertNotIn("alpaca", prov)
        self.assertEqual(make_source("alpaca").settings.rate_per_min, 60)
        self.assertEqual(make_source("finviz").settings.rate_per_min, 0)
        self.assertEqual(make_source("benzinga").settings.rate_per_min, 0)
        f = Pacer()
        poll_source(make_source("alpaca"), f, Store(scratch("al_pace")), scratch("al_pace"),
                    ["S%d" % (1000 + i) for i in range(500)], fri(9, 0))
        self.assertEqual(f.paced, [60] * 17)   # one pace call before each of the 17 requests

    def test_nasdaq_backup_asks_the_top_20_watched_with_a_10_s_timeout(self):
        src = make_source("nasdaq")
        st = src.settings
        self.assertEqual((st.max_symbols, st.rotate_symbols, st.request_timeout_sec, st.poll_deadline_sec), (20, False, 10, 60))
        prod_root = scratch("nasdaq_top20")
        store = Store(prod_root)
        f = Sleepy()
        watch = ["S%d" % (1000 + i) for i in range(50)]
        r = poll_source(src, f, store, prod_root, watch, fri(9, 0))
        self.assertEqual(r.requests, 20)
        self.assertEqual([q.symbols for q in f.asked], [[w] for w in watch[:20]])
        self.assertEqual({q.timeout_sec for q in f.asked}, {10})
        f.asked = []   # the next poll: the same top 20 again (no rotation)
        poll_source(src, f, store, prod_root, watch, fri(9, 0) + st.poll_sec)
        self.assertEqual(len(f.asked), 20)
        self.assertEqual(f.asked[0].symbols, [watch[0]])

    def test_nasdaq_poll_deadline_cuts_a_source_that_hangs(self):
        src = make_source("nasdaq")
        src.settings.poll_deadline_sec = 1
        prod_root = scratch("nasdaq_deadline")
        f = Sleepy(0.4)
        t0 = time.monotonic()
        r = poll_source(src, f, Store(prod_root), prod_root, ["S%d" % (1000 + i) for i in range(50)], fri(9, 0))
        self.assertTrue(2 <= len(f.asked) <= 5, len(f.asked))
        self.assertLess(time.monotonic() - t0, 4)
        self.assertTrue(r.error.startswith("poll deadline 1 s reached after"), r.error)
        self.assertGreater(r.ok, 0)   # what answered before the cut is kept

    def test_sources_refuse_answers_that_are_not_theirs(self):
        r = Request(symbols=["ABCD"])
        for name, body in (("finnhub", '{"error": "API limit reached"}'), ("finviz", "<html><body>login</body></html>"),
                           ("alpaca", '{"message": "forbidden"}'), ("nasdaq_halts", "<html><body>Access Denied"),
                           ("nasdaq", '{"data": null, "status": {"rCode": 400, "bCodeMessage": ["bad"]}}'),
                           ("google", "not xml")):
            self.assertFalse(make_source(name).parse(r, body, fri(9, 0)).ok, name)
        h = make_source("nasdaq_halts").parse(r, halts_body("ABCD", "H11"), fri(10, 2))
        self.assertTrue(h.ok and len(h.items) == 1)
        self.assertEqual(h.items[0].time, fri(10, 1) + 2)
        self.assertEqual(h.items[0].title, "ABCD trading halted (H11 regulatory concern)")
        self.assertEqual((h.items[0].rating, h.items[0].kind), ("down_lot", "halt"))

    def test_requests_name_a_label_and_no_address(self):
        # the twin's requests are labels for recorded answers: no URL and no key, ever
        for name in source_names():
            for r in make_source(name).requests(["ABCD", "EFGH"], fri(0, 0), fri(9, 0)):
                self.assertTrue(r.label)
                self.assertEqual(r.url, "")
                for _, v in r.params:
                    self.assertNotIn("{key:", v)
        r = DisabledFetcher().get(make_source("nasdaq_halts").requests([], 0, fri(9, 0))[0])
        self.assertEqual(r.status, 0)
        self.assertIn("disabled", r.error)


class FailureAndBackoff(unittest.TestCase):
    def test_source_failure_and_recovery(self):
        prod_root = scratch("fail_recover")
        store = Store(prod_root)
        src = make_source("nasdaq_halts")
        f = Scripted([Response(0, "", "no answer from the halts feed: timeout"), Response(200, "<html>oops</html>", ""),
                      Response(200, halts_body("ABCD", "T1"), "")])
        t = fri(10, 0)
        p1 = poll_source(src, f, store, prod_root, [], t)
        self.assertTrue(p1.ran and p1.ok == 0)
        s = load_status(prod_root, "nasdaq_halts")
        self.assertEqual(s.failures_in_row, 1)
        self.assertIn("timeout", s.last_error)
        self.assertEqual(s.next_try, t + 20)   # poll_sec 20 (A113)
        self.assertFalse(poll_source(src, f, store, prod_root, [], t + 10).ran)
        self.assertEqual(len(f.asked), 1)
        p2 = poll_source(src, f, store, prod_root, [], t + 60)
        self.assertTrue(p2.ok == 0 and "not a feed" in p2.error)
        self.assertEqual(load_status(prod_root, "nasdaq_halts").failures_in_row, 2)
        p3 = poll_source(src, f, store, prod_root, [], t + 120)
        self.assertTrue(p3.ok == 1 and p3.added.new_items == 1)
        s = load_status(prod_root, "nasdaq_halts")
        self.assertEqual((s.failures_in_row, s.last_success, s.last_new_at, s.polls_today, s.errors_today),
                         (0, t + 120, t + 120, 3, 2))

    def test_http_403_backs_off_exponentially_to_the_cap(self):
        prod_root = scratch("b403")
        store = Store(prod_root)
        src = make_source("nasdaq_halts")
        f = Scripted([Response(403, "Forbidden", "")])
        t = fri(10, 0)
        waits = []
        for _ in range(6):
            p = poll_source(src, f, store, prod_root, [], t)
            self.assertTrue(p.ran and p.failed == 1)
            s = load_status(prod_root, "nasdaq_halts")
            waits.append(s.next_try - t)
            self.assertFalse(poll_source(src, f, store, prod_root, [], s.next_try - 1).ran)
            t = s.next_try
        self.assertEqual(waits, [60, 120, 240, 480, 900, 900])
        self.assertEqual(len(f.asked), 6)
        self.assertEqual(backoff_sec(1, 60, 3600), 60)
        self.assertEqual(backoff_sec(7, 60, 3600), 3600)
        self.assertTrue(blocking_status(429) and blocking_status(503) and blocking_status(401))
        self.assertFalse(blocking_status(404))
        f.answers = [Response(200, halts_body("WXYZ", "LUDP"), "")]
        f.next = 0
        self.assertEqual(poll_source(src, f, store, prod_root, [], t).ok, 1)
        s = load_status(prod_root, "nasdaq_halts")
        self.assertEqual((s.blocked, s.next_try, s.failures_in_row), ({}, t + 20, 0))

    def test_a_403_stops_the_rest_of_a_per_symbol_poll(self):
        prod_root = scratch("b403sym")
        f = Scripted([Response(200, "[]", ""), Response(429, "", "")])
        p = poll_source(make_source("finnhub"), f, Store(prod_root), prod_root, ["AAA", "BBB", "CCC", "DDD"], fri(10, 0))
        self.assertEqual(len(f.asked), 2)
        self.assertEqual((p.blocked, p.ok), (2, 1))
        b = load_status(prod_root, "finnhub").blocked["finnhub_news"]
        self.assertEqual((b.http, b.until), (429, fri(10, 0) + 60))

    def test_a_blocked_wire_feed_does_not_stop_the_others(self):
        prod_root = scratch("wires")
        store = Store(prod_root)
        src = make_source("wires")
        rss = ("<rss><channel><item><title>Acme (NASDAQ: ACME) wins contract</title><link>https://example.invalid/a</link>"
               "<pubDate>Fri, 11 Dec 2026 15:00:00 GMT</pubDate></item></channel></rss>")
        f = Scripted([Response(200, rss, ""), Response(200, "<rss><channel></channel></rss>", ""),
                      Response(403, "Access Denied", "")])
        p = poll_source(src, f, store, prod_root, [], fri(10, 0))
        self.assertEqual((p.ok, p.added.new_items), (2, 1))
        s = load_status(prod_root, "wires")
        self.assertIn("GlobeNewswire", s.blocked)
        self.assertEqual(s.failures_in_row, 0)
        self.assertEqual(s.blocked["GlobeNewswire"].until, fri(10, 1))
        f.next = 0
        f.asked = []
        poll_source(src, f, store, prod_root, [], fri(10, 1))
        self.assertEqual(len(f.asked), 3)
        self.assertEqual(load_status(prod_root, "wires").blocked["GlobeNewswire"].until, fri(10, 3))
        f.answers = [Response(200, rss, "")]
        f.next = 0
        f.asked = []
        poll_source(src, f, store, prod_root, [], fri(10, 2))
        self.assertEqual(len(f.asked), 2)


class StoreTests(unittest.TestCase):
    def test_dedupe_by_headline_and_source_id(self):
        prod_root = scratch("dedupe")
        store = Store(prod_root)
        t = fri(9, 40)
        a = item("finnhub", "Acme wins a big contract", t, ["ACME"], "https://example.invalid/1")
        a.source_id = "777"
        s1 = store.add([a, a], t)
        self.assertEqual((s1.new_items, s1.duplicates), (1, 1))
        s2 = store.add([a], t + 60)
        self.assertEqual(s2.new_items + s2.merged, 0)
        b = item("nasdaq", "ACME Wins a Big Contract - Reuters", t + 30, ["ACME", "BIGCO"], "https://example.invalid/2")
        s3 = store.add([b], t + 60)
        self.assertEqual(s3.merged, 1)
        self.assertEqual(s3.written[0].apis, ["finnhub", "nasdaq"])
        self.assertEqual(s3.written[0].symbols, ["ACME", "BIGCO"])
        c = item("finnhub", "Acme wins a $2 billion contract", t + 90, ["ACME"], "https://example.invalid/1")
        c.source_id = "777"
        s4 = store.add([c], t + 120)
        self.assertEqual((s4.new_items, s4.sid_duplicates), (0, 1))
        d = item("alpaca", "Story one about Acme", t, ["ACME"], "https://example.invalid/index")
        e = item("alpaca", "Story two about Bigco", t, ["BIGCO"], "https://example.invalid/index")
        self.assertEqual(store.add([d, e], t + 120).new_items, 2)
        again = Store(prod_root)
        s5 = again.add([a, b, c, d, e], t + 180)
        self.assertEqual((s5.new_items, s5.merged), (0, 0))
        self.assertEqual(len(again.day_items("2026-12-11")), 3)
        w1, w2 = Store(prod_root), Store(prod_root)
        f1 = item("finviz", "Brand new item", t, ["NEWW"])
        self.assertEqual(w1.add([f1], t + 200).new_items, 1)
        self.assertEqual(w2.add([f1], t + 200).new_items, 0)

    def test_crash_mid_write_loses_nothing_and_is_repaired(self):
        prod_root = scratch("torn")
        store = Store(prod_root)
        t = fri(9, 40)
        a = item("finnhub", "First story of the day", t, ["AAAA"])
        self.assertEqual(store.add([a], t).new_items, 1)
        path = store.day_path("2026-12-11")
        half = to_line(item("finnhub", "Second story cut short", t, ["BBBB"]))[:57]
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(half)
        bad = []
        self.assertEqual(len(store.day_items("2026-12-11", bad)), 1)
        self.assertEqual(bad, [0])
        restarted = Store(prod_root)
        b = item("finnhub", "Second story cut short", t, ["BBBB"])
        c = item("nasdaq", "Third story", t, ["CCCC"])
        self.assertEqual(restarted.add([a, b, c], t + 60).new_items, 2)
        bad = []
        self.assertEqual(len(restarted.day_items("2026-12-11", bad)), 3)
        self.assertEqual(bad, [1])
        text = json_io.read_text(path)
        self.assertIn(half + "\n", text)
        self.assertTrue(text.endswith("\n"))
        recs, jbad = json_io.read_jsonl(path)
        self.assertEqual((len(recs), jbad), (3, 1))

    def test_old_items_are_not_stored(self):
        prod_root = scratch("old")
        s = Store(prod_root, 8).add([item("google", "A story from last month", fri(9, 0) - 30 * 86400, ["AAAA"])], fri(9, 0))
        self.assertEqual((s.too_old, s.new_items), (1, 0))


class Staleness(unittest.TestCase):
    def test_stale_source_alert_fires_once_per_cap(self):
        prod_root = scratch("stale")
        s = SourceStatus("nasdaq_halts")
        s.last_success = s.last_new_at = fri(9, 30)
        self.assertTrue(save_status(prod_root, s)[0])
        ss = StaleSettings(daily_cap=2)
        written = sum(check_staleness(prod_root, ["nasdaq_halts"], fri(11, 0) + k * 300, ss).alerts_written for k in range(6))
        self.assertEqual(alerts_today(prod_root, fri(11, 0), "news_stale_nasdaq_halts"), 2)
        self.assertEqual(alerts_today(prod_root, fri(11, 0), "news_stale_all"), 2)
        self.assertEqual(written, 4)
        self.assertEqual(check_staleness(prod_root, ["nasdaq_halts"], et(2026, 12, 14, 10, 0), ss).alerts_written, 2)
        recs, _ = json_io.read_jsonl(alerts_path(prod_root))
        for r in recs:
            self.assertEqual(sorted(r), ["key", "level", "text", "time"])

    def test_staleness_uses_the_calendar(self):
        prod_root = scratch("stale_cal")
        s = SourceStatus("nasdaq_halts")
        s.last_success = s.last_new_at = fri(16, 0)
        save_status(prod_root, s)
        self.assertFalse(check_staleness(prod_root, ["nasdaq_halts"], et(2026, 12, 12, 11, 0)).market_hours)
        self.assertEqual(alerts_today(prod_root, et(2026, 12, 12, 11, 0), "news_stale_nasdaq_halts"), 0)
        self.assertFalse(check_staleness(prod_root, ["nasdaq_halts"], et(2026, 12, 25, 11, 0)).market_hours)
        s.last_success = fri(11, 0)
        s.last_new_at = fri(10, 55)
        save_status(prod_root, s)
        ok = check_staleness(prod_root, ["nasdaq_halts"], fri(11, 5))
        self.assertTrue(ok.market_hours and not ok.stale)
        quiet = check_staleness(prod_root, ["nasdaq_halts"], fri(11, 26))
        self.assertTrue(quiet.stale)
        self.assertIn("no new item", quiet.reason)
        none = check_staleness(prod_root, [], fri(11, 0))
        self.assertTrue(none.stale)
        self.assertEqual(none.reason, "no news source is enabled")


class Veto(unittest.TestCase):
    def test_news_view_vetoes_dilution_and_fails_safe_when_stale(self):
        prod_root = scratch("view")
        store = Store(prod_root)
        now = fri(10, 0)
        off = make_item("wires", "Acme Announces Pricing of $10 Million Registered Direct Offering", When.at(now - 3600),
                        ["ACME"], "u1", "", "PR Newswire", "press_release", None, now)
        s3 = make_item("sec", "S-3 Bigco Inc.", When.at(now - 7200), ["BIGC"], "u2", "", "SEC EDGAR", "filing", None, now,
                       {"form": "S-3", "role": "Filer"})
        good = item("finnhub", "Cleanco beats estimates", now - 600, ["CLEN"])
        self.assertTrue(off and s3 and good)
        store.add([off, s3, good], now)
        st = SourceStatus("finnhub")
        st.last_success = st.last_new_at = now - 60
        save_status(prod_root, st)
        check_staleness(prod_root, ["finnhub"], now)
        v = NewsView(prod_root)
        v.refresh(now)
        self.assertFalse(v.stale())
        a = v.check("ACME", now, 24)
        self.assertTrue(a.veto and not a.stale)
        self.assertIn("offering", a.reason)
        self.assertTrue(v.check("BIGC", now, 24).veto)
        c = v.check("CLEN", now, 24)
        self.assertTrue(not c.veto and not c.stale and c.reason == "")
        self.assertTrue(v.check("ACME", now, 1).veto)
        self.assertFalse(v.check("BIGC", now, 1).veto)
        self.assertTrue(news_gate(veto_on("block"), a).refuse)
        gc = news_gate(veto_on("block"), c)
        self.assertTrue(not gc.refuse and gc.reason == "")
        g = news_gate(TradeSettings(), a)
        self.assertTrue(not g.refuse and g.reason == "")
        v.refresh(now + 20 * 60)
        self.assertTrue(v.stale())
        sc = v.check("CLEN", now + 20 * 60, 24)
        self.assertTrue(sc.stale and not sc.veto)
        self.assertIn("min old", sc.reason)
        blocked = news_gate(veto_on("block"), sc)
        self.assertTrue(blocked.refuse)
        self.assertIn("news stale, entry blocked", blocked.reason)
        allowed = news_gate(veto_on("allow"), sc)
        self.assertFalse(allowed.refuse)
        self.assertIn("news stale, entry allowed", allowed.reason)
        self.assertTrue(news_gate(veto_on("allow"), v.check("ACME", now + 20 * 60, 24)).refuse)
        empty = NewsView(scratch("view_none"))
        empty.refresh(now)
        self.assertTrue(empty.check("CLEN", now, 24).stale)

    def test_news_settings_are_typed_and_the_policy_is_required(self):
        j = {"name": "t1", "run_mode": "virtual", "model": "sip_rules", "settings": {"news_veto": True}}
        c, e = load_core_config(j)
        self.assertIsNone(c)
        self.assertTrue(any("news_stale_policy (block|allow) is required" in x for x in e))
        j["settings"]["news_stale_policy"] = "block"
        c, e = load_core_config(j)
        self.assertIsNotNone(c, e)
        self.assertTrue(c.trade.news_veto and c.trade.news_stale_policy == "block")
        j["settings"]["news_stale_policy"] = "maybe"
        self.assertIsNone(load_core_config(j)[0])
        j["settings"]["news_stale_policy"] = "allow"
        j["settings"]["news_veto_hours"] = 0
        self.assertIsNone(load_core_config(j)[0])


class Chain(unittest.TestCase):
    def test_news_service_chain_names_every_source(self):
        # the company news sources are one chain; the supplements are the rest (etc/providers.json). The twin ships
        # no etc/jobs.json: its sources only read recorded answers.
        cfg, errs = pc.load_providers_file(REPO + "/etc/providers.json")
        self.assertIsNotNone(cfg, errs)
        news = cfg.services["news"]
        self.assertEqual(len(news.chain) + len(news.supplements), len(source_names()))
        for p in news.chain:
            self.assertIsNotNone(make_source(p.name))
        for n in news.supplements:
            self.assertIsNotNone(make_source(n))


class Replay(unittest.TestCase):
    def test_replay_of_a_recorded_day_matches_the_frozen_day_file(self):
        d = FX + "/replay_2026-12-11"
        prod_root = scratch("replay")
        os.makedirs(prod_root + "/news/sec", exist_ok=True)
        shutil.copyfile(d + "/company_tickers.json", prod_root + "/news/sec/company_tickers.json")
        rec, why = load_recorded(d)
        self.assertIsNotNone(rec, why)
        s = replay(rec, prod_root, source_names(), 300)
        self.assertEqual(s.responses, len(rec))
        self.assertEqual(s.failures, 2)
        days = 0
        for n in sorted(os.listdir(d + "/expected")):
            with open(d + "/expected/" + n, "rb") as a, open(prod_root + "/news/items/" + n, "rb") as b:
                self.assertEqual(a.read(), b.read(), n)
            days += 1
        self.assertGreaterEqual(days, 1)
        h = load_status(prod_root, "nasdaq_halts")
        self.assertEqual((h.failures_in_row, h.blocked), (0, {}))
        self.assertEqual(replay(rec, prod_root, [], 0).new_items, 0)


if __name__ == "__main__":
    unittest.main()

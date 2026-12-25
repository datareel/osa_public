# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news watch list (osa.data.news.watch, A111, A236), the SEC ticker table refresh (sec_tickers, A112), the
sub-minute supplements' repeat (A113), a free supplement down as a WARN (A114), the 90 day store (A115), the e-mail
items kept while the store fails, the bus events (events, A475) and the poll's A247 / A254 / A274 / A477 rules
(the engine's test_news_watch.cpp and test_news.cpp, synthetic tickers)."""
import io
import json
import os
import time
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.news import events as EV
from osa.data.news.email import store_email_items
from osa.data.news.item import When, et_day, iso_utc, make_item
from osa.data.news.sec_tickers import refresh_sec_tickers, sec_tickers_path, sec_tickers_rows
from osa.data.news.service import (check_staleness, load_watch, poll_source, poll_supplement, poll_supplement_repeat,
                                   repeat_budget_sec)
from osa.data.news.source import Fetcher, Response, load_status
from osa.data.news.sources import make_source
from osa.data.news.store import Store
from osa.data.news.watch import build_watch, watch_trading_days, write_watch_input
from tests.scen import scratch


def fri(hh, mm):
    return cal.from_et(cal.parse_date("2026-12-11"), hh * 60 + mm)


def tue(hh, mm):
    return cal.from_et(cal.parse_date("2026-12-22"), hh * 60 + mm)


def put(path, text, mtime=None):
    json_io.atomic_write(path, text)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def owner_osa(prod_root):
    json_io.atomic_write(prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}\n')


class Scripted(Fetcher):
    def __init__(self, answers=None):
        self.answers = answers or []
        self.next = 0
        self.asked = []
        self.clock = 0.0

    def get(self, r):
        self.asked.append(r)
        if self.next < len(self.answers):
            self.next += 1
            return self.answers[self.next - 1]
        return self.answers[-1] if self.answers else Response(0, "", "no script")

    def clock_sec(self):
        return self.clock


def alerts_of(prod_root, key):
    return [a for a in json_io.read_jsonl(prod_root + "/var/alerts.jsonl")[0] if a.get("key") == key]


def halts_rss(sym):
    return ('<?xml version="1.0" encoding="utf-8"?><rss version="2.0" xmlns:ndaq="http://www.nasdaqtrader.com/"><channel>'
            "<item><title>" + sym + "</title><ndaq:HaltDate>12/11/2026</ndaq:HaltDate><ndaq:HaltTime>10:01:02.123"
            "</ndaq:HaltTime><ndaq:IssueSymbol>" + sym + "</ndaq:IssueSymbol><ndaq:IssueName>" + sym +
            " Inc</ndaq:IssueName><ndaq:Market>NASDAQ</ndaq:Market><ndaq:ReasonCode>T1</ndaq:ReasonCode>"
            "<ndaq:ResumptionDate></ndaq:ResumptionDate><ndaq:ResumptionTradeTime></ndaq:ResumptionTradeTime>"
            "</item></channel></rss>")


def fixture(out, prod_root, now):
    sip = out + "/screeners/sip/reports/"
    put(sip + "sip_daytrade_top10_regular.csv", 'Ticker,Buy_Start\nQZL1,1.5\n"QZL2",2\nbad ticker,3\n')
    put(sip + "sip_daytrade_top10.csv", "Ticker,Buy_Start\nQZL1,1.5\nQZM1,4\n")
    put(sip + "sip_movers_regular.csv", "Ticker,Gain\n" + "".join("QM%d,0.1\n" % i for i in range(30)))
    put(sip + "sip_candidates.csv", "Symbol,Score\nQZC1,1\nQZL1,2\n")
    put(out + "/cores/public/screeners/sip/reports/sip_daytrade_top10.csv", "Ticker\nQZK1\n")
    put(out + "/trading/webull/paper/2026-12-11.jsonl",
        '{"time": "2026-12-11T09:31:00", "event": "placed", "intent": {"ticker": "QZP1", "side": "BUY"}}\n')
    put(out + "/cores/ai_trader/trading/webull/virtual/2026-12-11_short.jsonl",
        '{"time": "2026-12-11T09:40:00", "event": "status", "ticker": "QZSH", "status": "FILLED"}\n')
    put(out + "/trading/webull/paper/2026-12-10.jsonl",
        '{"time": "2026-12-10T09:31:00", "event": "placed", "intent": {"ticker": "QZYD"}}\n')
    put(out + "/news/hot/pm_triggers.jsonl",
        '{"symbol": "QZTR", "time": "%s", "last": 1.2, "trigger": true, "n": 1}\n'
        '{"symbol": "QZOT", "time": "%s", "last": 1.2, "trigger": true, "n": 1}\n' % (iso_utc(now - 600), iso_utc(now - 86400)))
    put(out + "/news/hot/runners.json", '{"runners": [{"Ticker": "QZR1", "Runner_Score": 3}]}')
    put(out + "/screeners/tam/reports/tam_summary.json", '{"top10": ["QZT1"]}')
    put(out + "/screeners/fam/reports/fam_plans.json", '{"active": {"QZF1": {}}}')
    put(out + "/profiles/owner/watchlists/long.txt", "# my list\nQZW1, qzw2  # comment\n")
    store = Store(prod_root, 3650)
    items = []
    for api, sym, t in (("sec", "QZN1", now - 7200), ("wires", "QZON", now - 30 * 3600), ("finviz", "QZCO", now - 600),
                        ("sec", "QZL1", now - 60)):
        it = make_item(api, sym + " files an 8-K", When.at(t), [sym], "", "", "Test", "filing", None, t)
        items.append(it)
    return store.add(items, now).new_items


class Watch(unittest.TestCase):
    def test_built_from_the_lists_ledgers_movers_plans_and_feeds(self):
        root = scratch("watch_build")
        out, prod_root = root + "/out", root + "/prod_root"
        now = fri(10, 0)
        self.assertEqual(fixture(out, prod_root, now), 4)
        w = build_watch(out, prod_root, now)
        s = w["symbols"]

        def tier(sym):
            return s[sym]["tier"] if sym in s else -1
        for sym, t in (("QZP1", 0), ("QZSH", 0), ("QZYD", -1), ("QZTR", 0), ("QZOT", -1), ("QZR1", 0), ("QZL1", 1),
                       ("QZL2", 1), ("QZK1", 1), ("QM0", 2), ("QM24", 2), ("QM25", -1), ("QZT1", 3), ("QZF1", 3),
                       ("QZW1", 3), ("QZW2", 3), ("QZC1", 4), ("QZN1", 5), ("QZON", -1), ("QZCO", -1)):
            self.assertEqual(tier(sym), t, sym)
        self.assertIn("1-min movers", s["QZTR"]["sources"])
        self.assertTrue({"SIP lists", "SIP candidates", "named by feeds"} <= set(s["QZL1"]["sources"]))
        json_io.atomic_write(root + "/w.json", json.dumps(w))
        order = load_watch(root + "/w.json")
        self.assertTrue(order and tier(order[0]) == 0 and order[-1] == "QZN1")

    def test_a236_trading_days_follow_the_calendar(self):
        d = cal.parse_date
        self.assertEqual(watch_trading_days(d("2026-12-22"), d("2026-12-22")), 0)
        self.assertEqual(watch_trading_days(d("2026-12-18"), d("2026-12-21")), 1)
        self.assertEqual(watch_trading_days(d("2026-12-17"), d("2026-12-22")), 3)
        self.assertEqual(watch_trading_days(d("2026-12-23"), d("2026-12-28")), 2)   # 12/25 is a holiday
        self.assertEqual(watch_trading_days(d("2026-12-22"), d("2026-12-18")), 0)

    def test_a236_a_stale_or_missing_source_is_skipped_and_alerted_once_a_day(self):
        root = scratch("a236_stale")
        out, prod_root = root + "/out", root + "/prod_root"
        now = tue(10, 0)
        sip = out + "/screeners/sip/reports/"
        fresh = now - 60
        for f, t in (("sip_daytrade_top10_pre.csv", "QZPR"), ("sip_daytrade_top10_regular.csv", "QZRG"),
                     ("sip_daytrade_top10.csv", "QZDY"), ("sip_movers_pre.csv", "QZMP"), ("sip_movers_regular.csv", "QZMR"),
                     ("sip_movers_post.csv", "QZMO")):
            put(sip + f, "Ticker\n" + t + "\n", fresh)
        put(sip + "sip_daytrade_top10_post.csv", "Ticker\nQZPO\n", cal.from_et(cal.parse_date("2026-12-17"), 20 * 60))
        put(out + "/screeners/tam/reports/tam_summary.json", '{"top10": ["QZTC"]}', fresh)
        put(out + "/screeners/tam/reports/tam_plans.json", '{"active": {"QZTH": {}}}', fresh)
        put(out + "/screeners/fam/reports/fam_summary.json", '{"top10": ["QZFC"]}', fresh)
        put(out + "/screeners/fam/reports/fam_plans.json", '{"active": {"QZFH": {}}}',
            cal.from_et(cal.parse_date("2026-10-16"), 14 * 60))
        w = build_watch(out, prod_root, now)
        self.assertNotIn("QZPO", w["symbols"])
        self.assertNotIn("QZFH", w["symbols"])
        self.assertIn("QZFC", w["symbols"])
        stale = [k for k in w["skipped"] if k["why"] == "stale"]
        self.assertEqual(sorted(k["source"] for k in stale),
                         ["screeners/fam/reports/fam_plans.json", "screeners/sip/reports/sip_daytrade_top10_post.csv"])
        post = [k for k in stale if k["source"].endswith("_post.csv")][0]
        self.assertEqual((post["modified"], post["trading_days"]), ("2026-12-17", 3))
        missing = [k["source"] for k in w["skipped"] if k["why"] == "missing"]
        self.assertEqual(missing, ["screeners/sip/reports/sip_candidates.csv"])   # runners.json is optional
        self.assertTrue(write_watch_input(out, prod_root, now)[0])
        self.assertTrue(write_watch_input(out, prod_root, now + 60)[0])   # the next minute: not alerted again
        a = alerts_of(prod_root, "watch_source_stale:screeners/sip/reports/sip_daytrade_top10_post.csv:2026-12-22")
        self.assertEqual(len(a), 1)
        self.assertEqual(a[0]["level"], "warn")
        self.assertIn("2026-12-17", a[0]["text"])
        self.assertEqual(len(alerts_of(prod_root, "watch_source_missing:screeners/sip/reports/sip_candidates.csv:2026-12-22")), 1)
        self.assertEqual(len(json_io.read_jsonl(prod_root + "/var/alerts.jsonl")[0]), 3)
        doc = json.loads(json_io.read_text(prod_root + "/news/watch_input.json"))
        self.assertEqual(doc["schema"], "news_watch_input/1")


class SecTickers(unittest.TestCase):
    def test_refresh_replaces_an_old_table_and_keeps_it_on_a_bad_answer(self):
        def table(n):
            return json.dumps({str(i): {"cik_str": 1000 + i, "ticker": "QZ%02d" % i, "title": "Co %d" % i}
                               for i in range(n)})
        prod_root = scratch("sec_tickers")
        path = sec_tickers_path(prod_root)
        put(path, table(3))
        wall = int(time.time())
        f = Scripted()
        r = refresh_sec_tickers(f, prod_root, wall, 20 * 3600, 3)
        self.assertTrue(r.fresh and not r.fetched and not f.asked)
        self.assertEqual(r.rows, 3)
        f.answers = [Response(200, table(5), "")]
        r = refresh_sec_tickers(f, prod_root, wall + 86400, 20 * 3600, 3)
        self.assertTrue(r.fetched and r.written and not r.error)
        self.assertEqual(f.asked[0].key_record, "news/sec")
        self.assertEqual(f.asked[0].headers[0], ("User-Agent", "{key:user_agent}"))
        self.assertEqual(sec_tickers_rows(json_io.read_text(path)), 5)
        for bad in (Response(429, "slow down", ""), Response(200, table(2), ""), Response(200, "<html>", "")):
            r = refresh_sec_tickers(Scripted([bad]), prod_root, wall + 3 * 86400, 20 * 3600, 3)
            self.assertTrue(r.fetched and not r.written and r.error)
            self.assertEqual(sec_tickers_rows(json_io.read_text(path)), 5)
        r = refresh_sec_tickers(Scripted([Response(200, table(6), "")]), prod_root, wall, 20 * 3600, 3, True)
        self.assertTrue(r.written)
        os.remove(path)
        r = refresh_sec_tickers(Scripted([Response(200, table(4), "")]), prod_root, wall, 20 * 3600, 3)
        self.assertTrue(r.written and os.path.exists(path))


class Polls(unittest.TestCase):
    def test_sub_minute_supplements_poll_again_within_one_run(self):
        self.assertEqual([make_source(n).settings.poll_sec for n in ("nasdaq_halts", "sec", "wires")], [20, 30, 30])
        self.assertEqual(repeat_budget_sec(make_source("nasdaq_halts")), 40)
        self.assertEqual(repeat_budget_sec(make_source("finnhub")), 0)
        prod_root = scratch("repeat_halts")
        owner_osa(prod_root)
        store = Store(prod_root, 3650)
        src = make_source("nasdaq_halts")
        f = Scripted([Response(200, halts_rss("QZHA"), "")])
        clock = [fri(10, 0)]
        start = clock[0]
        slept = []

        def sleep(s):
            slept.append(s)
            clock[0] += s
        r = poll_supplement_repeat(src, f, store, prod_root, [], 40, lambda: clock[0], sleep)
        self.assertEqual((len(f.asked), slept, clock[0] - start, len(r.polls)), (3, [20, 20], 40, 3))
        clock[0] = start + 120
        poll_supplement_repeat(src, f, store, prod_root, [], 0, lambda: clock[0], sleep)
        self.assertEqual(len(f.asked), 4)
        prod_root_b = scratch("repeat_halts_403")
        owner_osa(prod_root_b)
        g = Scripted([Response(403, "Forbidden", "")])
        clock[0] = start
        slept.clear()
        poll_supplement_repeat(src, g, Store(prod_root_b, 3650), prod_root_b, [], 40, lambda: clock[0], sleep)
        self.assertEqual((len(g.asked), slept), (1, []))

    def test_free_supplement_down_is_a_warn_and_the_halts_feed_a_fail(self):
        for name in ("google", "wires", "sec", "finnhub"):
            prod_root = scratch("down_" + name)
            owner_osa(prod_root)
            src = make_source(name)
            src.set_data_root(prod_root)
            r = poll_supplement(src, Scripted([Response(429, "Too Many Requests", "")]), Store(prod_root, 3650), prod_root, ["QZAA"],
                                fri(10, 0))
            self.assertEqual(r.cycle.event, "down")
            a = alerts_of(prod_root, "provider_down:news_" + name)
            self.assertEqual(len(a), 1)
            self.assertEqual(a[0]["level"], "warn")
            self.assertIn("(WARN)", a[0]["text"])
        prod_root = scratch("down_halts")
        owner_osa(prod_root)
        poll_supplement(make_source("nasdaq_halts"), Scripted([Response(429, "x", "")]), Store(prod_root, 3650), prod_root, [],
                        fri(10, 0))
        a = alerts_of(prod_root, "provider_down:news_nasdaq_halts")
        self.assertTrue(len(a) == 1 and a[0]["level"] == "error")

    def test_a247_budget_auth_rest_and_rotation(self):
        prod_root = scratch("a247")
        store = Store(prod_root, 3650)
        src = make_source("benzinga")   # batches of 50, an 8 s budget, a refused key rests 30 minutes
        watch = ["QZ%03d" % i for i in range(150)]
        f = Scripted([Response(200, "[]", "")])

        def get(r, f=f):
            f.clock += 4.0   # each request takes 4 s
            return Scripted.get(f, r)
        f.get = get
        rep = poll_source(src, f, store, prod_root, watch, fri(10, 0))
        self.assertEqual(rep.requests, 2)   # the third would start at 8 s
        self.assertEqual(rep.cut, "budget 8 s: asked 2 of 3 requests")
        self.assertEqual(load_status(prod_root, "benzinga").symbol_offset, 100)   # the next poll starts at the first not asked
        prod_root_b = scratch("a247_auth")
        rep = poll_source(src, Scripted([Response(401, "", "")]), Store(prod_root_b, 3650), prod_root_b, watch[:10], fri(10, 0))
        self.assertIn("key refused, resting 1800 s", rep.error)
        st = load_status(prod_root_b, "benzinga")
        self.assertEqual(st.label_fails, {"benzinga_news": 1})   # A274
        self.assertEqual(st.blocked["benzinga_news"].until, fri(10, 0) + 1800)

    def test_a254_alpaca_reads_the_next_page(self):
        al = make_source("alpaca")
        self.assertEqual((al.settings.pages, al.settings.lookback_hours, al.settings.poll_budget_sec), (2, 72, 15))
        prod_root = scratch("a254")
        f = Scripted([Response(200, '{"news": [], "next_page_token": "tok1"}', ""),
                      Response(200, '{"news": [], "next_page_token": "tok2"}', "")])
        rep = poll_source(al, f, Store(prod_root, 3650), prod_root, ["QZAA"], fri(10, 0))
        self.assertEqual(rep.requests, 2)   # 2 pages at most
        self.assertIn(("page_token", "tok1"), f.asked[1].params)
        self.assertIsNone(al.next_page(f.asked[0], '{"news": []}'))
        self.assertIsNone(make_source("finviz").next_page(f.asked[0], '{"next_page_token": "x"}'))

    def test_a477_daily_budget_and_slow_polls(self):
        # 12/24: Marketaux's free plan is 25 a day: the budget is 24, one request every 30 minutes 04:00-15:00 US
        # Eastern (22 a day), nothing outside those hours
        prod_root = scratch("a477")
        mx = make_source("marketaux")
        st = load_status(prod_root, "marketaux")
        st.source, st.day, st.requests_today = "marketaux", et_day(fri(10, 0)), 24
        from osa.data.news.source import save_status
        save_status(prod_root, st)
        rep = poll_source(mx, Scripted([Response(200, '{"data": []}', "")]), Store(prod_root, 3650), prod_root, ["QZAA"], fri(10, 0))
        self.assertEqual(rep.skipped, "the day's 24 requests are used")
        prod_root_b = scratch("a477_night")
        f = Scripted([Response(200, '{"data": []}', "")])
        rep = poll_source(mx, f, Store(prod_root_b, 3650), prod_root_b, ["QZAA"], fri(22, 0))   # outside 04:00-15:00: not asked
        s = load_status(prod_root_b, "marketaux")
        sat4 = cal.from_et(cal.parse_date("2026-12-12"), 4 * 60)
        self.assertEqual((s.next_try, s.requests_today, len(f.asked)), (sat4, 0, 0))
        self.assertIn("(polled 04:00-15:00 only)", rep.skipped)
        prod_root_c = scratch("a477_day")
        f = Scripted([Response(200, '{"data": []}', "")])
        store = Store(prod_root_c, 3650)
        for t in range(fri(0, 0), fri(0, 0) + 86400, 60):
            poll_source(mx, f, store, prod_root_c, ["QZ%02d" % i for i in range(40)], t)
        self.assertEqual(len(f.asked), 22)   # 04:00, 04:30 ... 14:30
        self.assertEqual(load_status(prod_root_c, "marketaux").requests_today, 22)
        for q in f.asked:
            e = cal.to_et(q.since + mx.settings.lookback_hours * 3600)
            self.assertTrue(240 <= e.minute < 900)
            self.assertLessEqual(len(q.symbols), 20)

    def test_marketaux_402_is_used_up_until_the_next_day(self):
        # 12/24: a 402 spends the day: one request, one WARN (news_quota_marketaux), the job exits 0, no request until
        # 04:00 the next day, no stale / failing alerts that day; the next day it polls again
        from osa.data.news.alert import alerts_today
        prod_root = scratch("marketaux_402")
        mx = make_source("marketaux")
        self.assertEqual((mx.settings.max_requests_per_day, mx.settings.quota_status), (24, 402))
        body = '{"data": []}'
        f = Scripted([Response(200, body, ""),
                      Response(402, '{"error": {"code": "usage_limit_reached", "message": "limit"}}', ""),
                      Response(200, body, "")])
        store = Store(prod_root, 3650)
        watch = ["QZ%02d" % i for i in range(40)]
        self.assertEqual(poll_source(mx, f, store, prod_root, watch, fri(4, 0)).ok, 1)
        q = poll_source(mx, f, store, prod_root, watch, fri(4, 30))
        self.assertTrue(q.ran and q.quota)
        self.assertEqual((q.ok, len(f.asked)), (0, 2))
        self.assertTrue(q.error.startswith("HTTP 402 from marketaux_news: the plan's daily quota is used up"))
        st = load_status(prod_root, "marketaux")
        self.assertEqual((st.failures_in_row, st.requests_today, st.quota_day), (0, 24, "2026-12-11"))
        self.assertEqual(st.next_try, cal.from_et(cal.parse_date("2026-12-12"), 4 * 60))
        n = len(f.asked)
        for t in range(fri(4, 31), fri(23, 59), 60):
            poll_source(mx, f, store, prod_root, watch, t)
            if t % 600 == 0:
                check_staleness(prod_root, ["marketaux"], t)
        self.assertEqual(len(f.asked), n)   # no retry that day
        self.assertEqual(alerts_today(prod_root, fri(12, 0), "news_quota_marketaux"), 1)
        self.assertEqual(alerts_today(prod_root, fri(12, 0), "news_stale_marketaux"), 0)
        self.assertEqual(alerts_today(prod_root, fri(12, 0), "news_failing_marketaux"), 0)
        self.assertIn("marketaux", check_staleness(prod_root, ["marketaux"], fri(12, 0)).problems)   # still listed
        owner_osa(prod_root)
        self.assertTrue(poll_supplement(mx, f, store, prod_root, watch, fri(12, 0)).cycle.ok)   # an answer, not down
        mon = poll_source(mx, f, store, prod_root, watch, cal.from_et(cal.parse_date("2026-12-14"), 4 * 60))
        self.assertEqual(mon.ok, 1)
        self.assertEqual(load_status(prod_root, "marketaux").requests_today, 1)

    def test_a_key_refused_for_days_rests_longer_and_is_told_once_a_day(self):
        # 12/24: each 401 in a row doubles the rest up to 6 h; the staleness check tells it once a day
        # (news_key_refused_benzinga), not news_stale / news_failing / news_feed_failing at every check
        from osa.data.news.alert import alerts_today
        src = make_source("benzinga")
        src.settings.backoff_cap_sec = 300   # as poll_chain sets it
        self.assertEqual(src.settings.auth_rest_cap_sec, 6 * 3600)
        prod_root = scratch("benzinga_401_days")
        store = Store(prod_root, 3650)
        f = Scripted([Response(401, '{"message": "unauthorized"}', "")])
        watch = ["QZ%03d" % i for i in range(100)]
        t0 = cal.from_et(cal.parse_date("2026-12-14"), 0)
        rests = []
        for now in range(t0, t0 + 2 * 86400, 60):
            n = len(f.asked)
            poll_source(src, f, store, prod_root, watch, now)
            if len(f.asked) > n:
                rests.append(load_status(prod_root, "benzinga").blocked["benzinga_news"].until - now)
            if now % 300 == 0:
                check_staleness(prod_root, ["benzinga"], now)
        self.assertEqual(rests[:6], [1800, 3600, 7200, 14400, 21600, 21600])
        self.assertLessEqual(len(rests), 12)   # a few tries a day, not 48
        day1 = cal.from_et(cal.parse_date("2026-12-14"), 12 * 60)
        day2 = cal.from_et(cal.parse_date("2026-12-15"), 12 * 60)
        for d in (day1, day2):
            self.assertEqual(alerts_today(prod_root, d, "news_key_refused_benzinga"), 1)
            for k in ("news_stale_benzinga", "news_failing_benzinga", "news_feed_failing_benzinga:benzinga_news"):
                self.assertEqual(alerts_today(prod_root, d, k), 0, k)
        self.assertIn("benzinga", check_staleness(prod_root, ["benzinga"], day2).problems)

    def test_a275_staleness_counts_before_the_open(self):
        prod_root = scratch("a275")
        r = check_staleness(prod_root, ["nasdaq_halts"], fri(5, 0))
        self.assertTrue(r.stale)
        self.assertIn("news_stale_nasdaq_halts", json_io.read_text(prod_root + "/var/alerts.jsonl") or "")
        self.assertIn("(pre-market)", json_io.read_text(prod_root + "/var/alerts.jsonl"))


class StoreAndEmail(unittest.TestCase):
    def test_news_items_keep_90_days(self):
        prod_root = scratch("items_prune")
        d = prod_root + "/news/items/"
        for day in ("2026-09-11", "2026-09-12", "2026-09-13", "2026-12-11"):
            put(d + day + ".jsonl", "x\n")
            put(d + day + ".sid", "x\n")
        put(d + "notes.txt", "kept\n")
        self.assertEqual(Store.prune(prod_root, fri(10, 0)), 1)
        self.assertFalse(os.path.exists(d + "2026-09-11.jsonl") or os.path.exists(d + "2026-09-11.sid"))
        self.assertTrue(os.path.exists(d + "2026-09-12.jsonl") and os.path.exists(d + "notes.txt"))
        self.assertEqual(Store.prune(prod_root, fri(10, 0)), 0)
        self.assertEqual(Store.prune(prod_root + "/missing", fri(10, 0)), 0)

    def test_email_items_are_kept_when_the_store_write_fails(self):
        prod_root = scratch("email_pending")
        now = fri(10, 0)
        it = make_item("email", "QZAA +1: a headline", When.at(now - 60), ["QZAA"], "", "", "Mail", "news", None, now)
        put(prod_root + "/news/items", "not a folder")
        email = prod_root + "/news/email"
        self.assertFalse(store_email_items(Store(prod_root, 3650), email, [it], now).ok)
        self.assertTrue(os.path.exists(email + "/pending.jsonl"))
        os.remove(prod_root + "/news/items")
        a = store_email_items(Store(prod_root, 3650), email, [], now + 120)
        self.assertTrue(a.ok and a.new_items == 1)
        self.assertFalse(os.path.exists(email + "/pending.jsonl"))
        day = Store(prod_root, 3650).day_items(et_day(now))
        self.assertTrue(len(day) == 1 and day[0].title == "QZAA +1: a headline")


class Events(unittest.TestCase):
    def test_a475_owner_and_macro_events(self):
        from osa.calendar.macro import MacroEvent
        prod_root = scratch("events")
        root = scratch("events_root")
        now = fri(10, 0)
        e = EV.BusEvent(kind="manual", symbols=["QZAA"], title="Qzaa halted for news")
        id_, why = EV.send_event(root, e, now)
        self.assertTrue(id_.endswith("-e0") or "-e" in id_, why)
        ev = json_io.read_jsonl(root + "/news/bus/events.jsonl")[0]
        self.assertEqual((ev[0]["kind"], ev[0]["symbols"], ev[0]["by"]), ("manual", ["QZAA"], "owner"))
        self.assertEqual(json.loads(json_io.read_text(root + "/news/bus/wake"))["id"], id_)
        m = MacroEvent(date="2026-12-11", time="08:30", name="CPI", major=True, at=fri(8, 30))
        self.assertEqual(EV.macro_due(root, [m], fri(8, 29)), [])
        self.assertEqual(EV.macro_due(root, [m], fri(8, 31)), ["CPI released 08:30 ET"])
        self.assertEqual(EV.macro_due(root, [m], fri(8, 32)), [])   # once
        self.assertEqual(EV.macro_due(root, [m], fri(8, 45)), [])   # past the window
        self.assertIn("2026-12-11 CPI", json.loads(json_io.read_text(root + "/news/bus/macro_sent.json")))
        out = io.StringIO()
        self.assertEqual(EV._list_events(root, "2026-12-11", out), 0)
        self.assertIn("08:31  macro  -", out.getvalue())
        self.assertIn("10:00  manual  QZAA", out.getvalue())
        from unittest import mock
        with mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": prod_root}):
            self.assertEqual(EV.event_main(["--kind"], io.StringIO(), io.StringIO(), now), 64)
            self.assertEqual(EV.event_main(["--text", "x", "--symbols", "bad ticker!"], io.StringIO(), io.StringIO(),
                                           now), 64)
            out = io.StringIO()
            self.assertEqual(EV.event_main(["--text", "QZBB wins a contract", "--symbols", "qzbb"], out, io.StringIO(),
                                           now), 0)
            self.assertIn("picked for the day: QZBB", out.getvalue())
        with mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": ""}):
            self.assertEqual(EV.event_main(["--text", "x"], io.StringIO(), io.StringIO(), now), 2)


if __name__ == "__main__":
    unittest.main()

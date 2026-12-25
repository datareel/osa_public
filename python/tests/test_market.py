# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The market data layer's pieces (the reference engine's test_market): the Python text form, the ticker guard,
periods, aggregations, the cache merge, the config loader, the feeds-owner guard, the requests (no key in a URL, no
host), the chain and a failed request's cost, the feed's symbols, the trader's caches, the Yahoo chart reader and the
replay command line. Every ticker is invented (QZ..)."""
import io
import json
import os
import time
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.market import cli, sources
from osa.data.market.bars import (DAILY, MINUTE, aggregate, api_symbol, day_iso, iso_utc, keep_valid, list_words,
                                   period_first_day, to_bars, valid_symbol, yahoo_hours)
from osa.data.market.config import MarketConfig, load_config, parse_config
from osa.data.market.feed import cache_prune, cache_put, feed_symbols, minute_groups, read_hold_symbols, state_text
from osa.data.market.fetch import BarsQuery, YahooGate, fetch_bars, live_allowed, parse_chart
from osa.data.market.history import HoldHistory
from osa.data.market.pyjson import py_dumps, py_repr
from osa.data.market.sip_cache import htf_path, mtf_path, prior_weekdays, sip_cache_poll
from osa.data.news.source import DisabledFetcher, Fetcher, Response, full_url

from .scen import REPO, scratch


def D(y, m, d):
    return cal.Date(y, m, d)


class Text(unittest.TestCase):
    def test_py_repr_matches_python(self):
        for x, s in ((13.0, "13.0"), (656.44, "656.44"), (1e-05, "1e-05"), (1e16, "1e+16"), (-0.0, "-0.0"),
                     (0.1 + 0.2, "0.30000000000000004"), (151876908.0, "151876908.0")):
            self.assertEqual(py_repr(x), s)

    def test_py_dumps_matches_json_dumps(self):
        x = {"k": "m", "ts": 1796720400, "o": 656.44, "n": None, "a": [1, 2.5, "é"]}
        self.assertEqual(py_dumps(x), '{"k": "m", "ts": 1796720400, "o": 656.44, "n": null, "a": [1, 2.5, "\\u00e9"]}')
        self.assertEqual(state_text({"B": "2026-12-14", "A": "2026-12-11"}),
                         '{\n "backfilled": {\n  "A": "2026-12-11",\n  "B": "2026-12-14"\n }\n}\n')
        self.assertEqual(py_dumps({}), "{}")


class Guard(unittest.TestCase):
    def test_ticker_guard(self):
        self.assertTrue(valid_symbol("QZB.B"))
        self.assertTrue(valid_symbol("QZF-B"))
        self.assertFalse(valid_symbol("(BARS,"))
        self.assertFalse(valid_symbol("ABCDEFGHIJK"))
        self.assertFalse(valid_symbol("qzaa"))
        w = list_words("QZAA, qzbb  # a watch list: (bars, ignore)\n# comment line\nQZCC\n")
        self.assertEqual(w, ["QZAA", "QZBB", "QZCC"])
        dropped = []
        self.assertEqual(keep_valid(["QZAA", "(BARS,", "QZAA", "(BARS,"], dropped), ["QZAA", "QZAA"])
        self.assertEqual(len(dropped), 1)
        self.assertEqual(api_symbol("QZF-B"), "QZF.B")
        self.assertEqual(api_symbol("^QZV"), "")
        self.assertEqual(api_symbol("QZS.TO"), "")

    def test_periods(self):
        now = cal.from_et(D(2026, 12, 14), 600)   # Monday
        self.assertEqual(day_iso(period_first_day("5d", now)), "2026-12-08")
        self.assertEqual(day_iso(period_first_day("1y", now)), "2025-12-13")
        self.assertEqual(day_iso(period_first_day("ytd", now)), "2026-01-01")
        self.assertEqual(period_first_day("bad", now), -1)


class Bars(unittest.TestCase):
    def test_aggregations(self):
        t0 = cal.from_et(D(2026, 12, 14), 570)
        recs = [{"t": iso_utc(t0 + i * 60), "o": 10.0 + i, "h": 11.0 + i, "l": 9.0 + i, "c": 10.5 + i, "v": 100}
                for i in range(7)]
        five = aggregate(to_bars(recs, MINUTE, 240, 1200), 300)
        self.assertEqual(len(five), 2)
        self.assertEqual((five[0].o, five[0].h, five[0].l, five[0].c, five[0].v), (10.0, 15.0, 9.0, 14.5, 500.0))
        m30 = [{"t": iso_utc(t0 + i * 1800), "o": 1.0, "h": 2.0 + i, "l": 0.5, "c": 1.5, "v": 10} for i in range(4)]
        h = yahoo_hours(to_bars(m30, MINUTE, 570, 960, False), 60)
        self.assertEqual([b.t for b in h], [t0, t0 + 3600])
        self.assertEqual(h[1].h, 5.0)
        recs.append({"t": iso_utc(t0 + 60), "o": 99.0, "h": 99.0, "l": 99.0, "c": 99.0, "v": 1})
        recs.append({"t": iso_utc(cal.from_et(D(2026, 12, 14), 1210)), "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1})
        m1b = to_bars(recs, MINUTE, 240, 1200)
        self.assertEqual(len(m1b), 7)
        self.assertEqual(m1b[1].o, 99.0)
        daily = to_bars([{"t": "2026-12-14T05:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}], DAILY)
        self.assertEqual(day_iso(daily[0].day), "2026-12-14")

    def test_hold_history_text(self):
        t0 = cal.from_et(D(2026, 12, 14), 570)
        b = to_bars([{"t": "2026-12-14T05:00:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 7}], DAILY, volume_int=False)
        m = to_bars([{"t": iso_utc(t0), "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 7}], MINUTE, 570, 960, False)
        h = HoldHistory()
        h.add("1d", {"QZAA": b})
        h.add("60m", {"QZAA": m})
        self.assertEqual(h.text(), '{"1d": {"QZAA": [["2026-12-14", 1.0, 2.0, 0.5, 1.5, 7.0]]}, '
                                   '"60m": {"QZAA": [[%d, 1.0, 2.0, 0.5, 1.5, 7.0]]}}' % t0)


class Cache(unittest.TestCase):
    def test_cache_merge_newer_minute_wins(self):
        out = scratch("market_cache")
        a = json.loads('{"c": 1.5, "h": 2, "l": 1, "n": 3, "o": 1, "t": "2026-12-14T14:31:00Z", "v": 10, "vw": 1.2}')
        b = json.loads('{"c": 1.6, "h": 2, "l": 1, "n": 4, "o": 1, "t": "2026-12-14T14:31:00Z", "v": 12, "vw": 1.3}')
        c = json.loads('{"c": 1.7, "h": 2, "l": 1, "o": 1, "t": "2026-12-14T14:30:00Z", "v": 5}')
        self.assertEqual(cache_put(out, "2026-12-14", "qzc", [a]), 1)
        self.assertEqual(cache_put(out, "2026-12-14", "QZC", [b, c]), 2)
        self.assertEqual(json_io.read_text(out + "/var/osa_sip/cache/bars1m/2026-12-14/QZC.json"),
                         '[{"t": "2026-12-14T14:30:00Z", "o": 1, "h": 2, "l": 1, "c": 1.7, "v": 5, "vw": null}, '
                         '{"t": "2026-12-14T14:31:00Z", "o": 1, "h": 2, "l": 1, "c": 1.6, "v": 12, "vw": 1.3}]')
        for d in ("2026-12-10", "2026-12-11", "2026-12-12"):
            os.makedirs(out + "/var/osa_sip/cache/bars1m/" + d)
        self.assertEqual(cache_prune(out, 3), ["2026-12-10"])

    def test_unchanged_file_keeps_its_mtime(self):
        out = scratch("market_cache_mtime")
        a = {"c": 1.5, "h": 2, "l": 1, "o": 1, "t": "2026-12-14T14:31:00Z", "v": 10, "vw": 1.2}
        b = {"c": 1.7, "h": 2, "l": 1, "o": 1, "t": "2026-12-14T14:32:00Z", "v": 5, "vw": 1.1}
        p = out + "/var/osa_sip/cache/bars1m/2026-12-14/QZC.json"
        self.assertEqual(cache_put(out, "2026-12-14", "QZC", [a]), 1)
        old = time.time() - 7200
        os.utime(p, (old, old))
        before = json_io.read_text(p)
        self.assertEqual(cache_put(out, "2026-12-14", "QZC", [a]), 1)
        self.assertEqual(os.stat(p).st_mtime, old)
        self.assertEqual(json_io.read_text(p), before)
        self.assertEqual(cache_put(out, "2026-12-14", "QZC", [b]), 2)
        self.assertGreater(os.stat(p).st_mtime, old)


class Config(unittest.TestCase):
    def test_config_typed_and_refused(self):
        c = MarketConfig()
        ok, why = parse_config({"feed": {"every_sec": 30, "bars_chain": ["alpaca_sip", "alpaca_iex"]},
                                "quotes": {"keep_days": 20}}, c)
        self.assertTrue(ok, why)
        self.assertEqual((c.feed.every_sec, len(c.feed.bars_chain), c.quotes.keep_days), (30, 2, 20))
        d = MarketConfig()
        ok, why = parse_config({"feed": {"every_secs": 30}}, d)
        self.assertFalse(ok)
        self.assertIn("unknown setting", why)
        for bad in ({"feed": {"every_sec": 1}}, {"feed": {"bars_chain": ["yahoo"]}}, {"feed": {"index_symbols": ["(BARS,"]}},
                    {"feed": {"sip_cache_symbols": "all"}}, {"feed": {"every_sec": True}}, {"other": {}},
                    {"quotes": {"band_pad": 2}}):
            self.assertFalse(parse_config(bad, d)[0], bad)
        ok, why = parse_config({"feed": {"api_key": "x"}}, d)
        self.assertFalse(ok)
        self.assertIn("key store", why)
        self.assertEqual(d.feed.every_sec, 60)
        self.assertEqual(d.feed.sip_cache_symbols, "candidates")
        self.assertTrue(parse_config({"feed": {"sip_cache_symbols": "listed"}}, c)[0])
        self.assertEqual(c.feed.sip_cache_symbols, "listed")
        repo, w2 = load_config("/nonexistent", REPO)
        self.assertEqual(w2, "")
        self.assertEqual(repo.feed.sip_cache_symbols, "candidates")

    def test_feeds_owner_guard_refuses_by_default(self):
        prod_root = scratch("market_guard")
        jobs = prod_root + "/etc/jobs.json"
        json_io.atomic_write(jobs, '{"jobs": [{"name": "market_feed", "enabled": true}, '
                                   '{"name": "market_quotes", "enabled": false}]}')
        self.assertFalse(live_allowed(prod_root, jobs, "market_feed", False)[0])
        self.assertFalse(live_allowed(prod_root, jobs, "market_quotes", True)[0])
        ok, why = live_allowed(prod_root, jobs, "market_feed", True)
        self.assertFalse(ok)
        self.assertIn("old_osa owns", why)
        json_io.atomic_write(prod_root + "/etc/feeds_owner.json", '{"owner": "old_osa"}')
        self.assertFalse(live_allowed(prod_root, jobs, "market_feed", True)[0])
        json_io.atomic_write(prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}')
        self.assertTrue(live_allowed(prod_root, jobs, "market_feed", True)[0])
        with open(os.path.join(REPO, "etc/jobs.json")) as f:
            j = json.load(f)
        market = [x for x in j["jobs"] if len(x["command"]) > 2 and x["command"][1] == "market"
                  and x["command"][2] not in ("feeds_check", "hour-marks")]   # hour-marks: no request
        # the engine's 19: market_tech_bars is not in the twin's etc/jobs.json yet (18 until it is)
        self.assertIn(len(market), (18, 19))
        for x in market:
            self.assertIs(x["enabled"], False)
            self.assertEqual(x["command"][3], "--live")


class Requests(unittest.TestCase):
    def test_requests_hold_no_key_and_no_host(self):
        r = sources.bars_request("alpaca_sip", ["QZAA", "QZB.B"], "1Min", cal.from_et(D(2026, 12, 14), 240))
        url = full_url(r)
        self.assertIn("symbols=QZAA%2CQZB.B&timeframe=1Min&start=2026-12-14T09%3A00%3A00Z&limit=10000&feed=sip"
                      "&adjustment=all&sort=asc", url)
        self.assertTrue(url.startswith("alpaca_data:/v2/stocks/bars?"))
        self.assertEqual(r.headers[0][1], "{key:key_id}")
        self.assertEqual(r.key_record, "market/alpaca")
        t = sources.table_request(111, "exch_nasd,sh_avgvol_o2000,geo_usa")
        self.assertIn("v=111&f=exch_nasd%2Csh_avgvol_o2000%2Cgeo_usa&auth={key:auth_token}", full_url(t))
        with self.assertRaises(ValueError):
            sources.bars_request("yahoo", ["QZAA"], "1Min", 0)
        every = [r, t, sources.assets_request(), sources.snapshots_request("alpaca_iex", ["QZAA"]),
                 sources.corporate_actions_request("QZAA", "2026-01-01", "2026-12-01"), sources.info_table_request(),
                 sources.profile_request(), sources.ticker_export_request("QZAA"), sources.nasdaq_screener_request(),
                 sources.nasdaq_split_calendar_request(), sources.sec_company_tickers_request(),
                 sources.sec_companyfacts_request(1234), sources.yahoo_cookie_request(), sources.yahoo_crumb_request(),
                 sources.yahoo_chart_request("QZAA", "1d", 1, 2, False), sources.yahoo_quote_request(["QZAA"]),
                 sources.yahoo_summary_request("QZAA", "price"), sources.yahoo_options_request("QZAA", 5),
                 sources.yahoo_screen_request("day_gainers", 25)]
        for x in every:
            self.assertNotIn("//", x.url)
            self.assertNotIn("http", x.url)
        self.assertEqual(sources.sec_companyfacts_request(1234).url, "sec_data:/api/xbrl/companyfacts/CIK0000001234.json")
        self.assertEqual(sources.corporate_actions_request("QZS.TO", "a", "b").url, "")
        self.assertTrue(sources.table_head_ok("﻿\"Ticker\",\"No.\"\n"))
        self.assertFalse(sources.table_head_ok("<html>"))

    def test_chain_and_failed_request_cost(self):
        class F(Fetcher):
            def get(self, r):
                syms = dict(r.params).get("symbols", "")
                if r.source == "alpaca_sip":
                    return Response(403, "forbidden", "")
                if "QZBAD" in syms:
                    return Response(400, '{"message":"invalid symbol: QZBAD"}', "")
                return Response(200, '{"bars": {"QZAA": [{"t": "2026-12-14T14:30:00Z", "o": 1, "h": 2, "l": 0.5, '
                                     '"c": 1.5, "v": 7}]}, "next_page_token": null}', "")
        q = BarsQuery(symbols=["QZAA", "QZBAD", "^QZV"])
        r = fetch_bars(F(), ["alpaca_sip", "alpaca_iex"], q)
        self.assertEqual(list(r.bars), ["QZAA"])
        self.assertEqual(r.invalid, ["QZBAD"])
        self.assertEqual(r.by_source, {"alpaca_iex": 1})
        self.assertEqual(r.failed, 0)
        self.assertEqual(sorted(r.missing), ["QZBAD", "^QZV"])
        r2 = fetch_bars(DisabledFetcher(), ["alpaca_sip"], q)
        self.assertEqual(r2.failed, 1)
        self.assertFalse(r2.bars)
        self.assertIn("disabled", r2.error)

    def test_yahoo_chart_and_gate(self):
        d0 = cal.from_et(D(2026, 12, 14), 570)
        body = json.dumps({"chart": {"result": [{"timestamp": [d0, d0 + 86400, d0 + 2 * 86400], "indicators": {
            "quote": [{"open": [10, 11, None], "high": [12, 12, 1], "low": [9, 10, 1], "close": [11, 11.5, 1],
                       "volume": [1000.6, None, 3]}],
            "adjclose": [{"adjclose": [5.5, 11.5, 1]}]}}], "error": None}})
        ok, recs, why = parse_chart(body, "all", True)
        self.assertTrue(ok, why)
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[0], {"t": "2026-12-14T05:00:00Z", "o": 5.0, "h": 6.0, "l": 4.5, "c": 5.5, "v": 1001})
        self.assertEqual(recs[1]["v"], 0)
        self.assertFalse(parse_chart('{"chart": {"error": {"description": "no data"}}}', "all", True)[0])
        self.assertTrue(parse_chart('{"chart": {"result": [{}]}}', "all", True)[0])

        class Y(Fetcher):
            def __init__(self):
                self.asked = []

            def get(self, r):
                self.asked.append(full_url(r))
                if r.url.endswith("getcrumb"):
                    return Response(200, "QZcrumb1\n")
                return Response(429 if len(self.asked) > 3 else 200, "{}")
        y = Y()
        g = YahooGate(y, max_requests=10)
        self.assertEqual(g.get(sources.yahoo_quote_request(["QZAA"])).status, 200)
        self.assertIn("crumb=QZcrumb1", y.asked[2])
        self.assertEqual(g.get(sources.yahoo_quote_request(["QZAA"])).status, 429)
        self.assertIn("429", g.get(sources.yahoo_quote_request(["QZAA"])).error)
        g.reset()
        self.assertEqual(g.get(sources.yahoo_quote_request(["QZAA"])).status, 429)
        self.assertEqual(g.get(sources.bars_request("alpaca_sip", ["QZAA"], "1Min", 0)).status, 429)   # not paced


class FeedParts(unittest.TestCase):
    def test_feed_symbols_from_lists(self):
        inp = scratch("market_syms")
        json_io.atomic_write(inp + "/screeners/sip/reports/sip_candidates.csv", "﻿Ticker,X\n qzaa ,1\n,2\nQZMM,3\n")
        json_io.atomic_write(inp + "/screeners/sip/reports/sip_movers_regular.csv", "Ticker\nQZTT\nQZAA\n")
        json_io.atomic_write(inp + "/market/inputs/extra_symbols.txt", "# underlyings (bars, options)\nQZNN QZIX\n")
        s = feed_symbols(inp, ["qzdd"], ["QZIX", "QZIY"])
        self.assertEqual(s.symbols, ["QZAA", "NAN", "QZMM", "QZTT", "QZNN", "QZIX", "QZDD", "QZIY"])
        self.assertEqual(s.index_only, {"QZIY"})
        self.assertEqual(s.dropped, [])
        self.assertEqual(s.candidates, {"QZAA", "NAN", "QZMM"})
        json_io.atomic_write(inp + "/hold_symbols.json",
                             '{"schema": "hold_symbols/1", "symbols": ["QZLL", "qzmm", "bad sym"], "cores": {}}')
        hold = read_hold_symbols(inp + "/hold_symbols.json")
        self.assertEqual(len(hold), 3)
        h = feed_symbols(inp, [], ["QZIX", "QZIY"], hold)
        self.assertEqual(h.symbols, ["QZAA", "NAN", "QZMM", "QZTT", "QZNN", "QZIX", "QZLL", "QZIY"])
        self.assertEqual(len(h.dropped), 1)
        self.assertNotIn("QZLL", h.candidates)
        # A123: the SIP manager's day_symbols/1 is read the same way; A479: the news hot list's news_symbols/1
        json_io.atomic_write(inp + "/day_symbols.json",
                             '{"schema": "day_symbols/1", "symbols": ["QZOR"], "cores": {"public": ["QZOR"]}}')
        self.assertEqual(read_hold_symbols(inp + "/day_symbols.json"), ["QZOR"])
        json_io.atomic_write(inp + "/news.json", '{"schema": "news_symbols/1", "symbols": ["QZGR"]}')
        self.assertEqual(read_hold_symbols(inp + "/news.json"), ["QZGR"])
        json_io.atomic_write(inp + "/other.json", '{"schema": "other/1", "symbols": ["QZLL"]}')
        self.assertEqual(read_hold_symbols(inp + "/other.json"), [])
        self.assertEqual(read_hold_symbols(inp + "/missing.json"), [])
        self.assertEqual(read_hold_symbols(""), [])

    def test_a276_half_day_scan_phase_and_regular_window(self):
        from osa.data.market.gainers import scan_phase
        eve, mon = D(2026, 12, 24), D(2026, 12, 21)
        for d, m, want in ((eve, 600, "regular"), (eve, 779, "regular"), (eve, 780, "post"), (eve, 900, "post"),
                           (eve, 1019, "post"), (eve, 1020, "closed"), (mon, 900, "regular"), (mon, 960, "post"),
                           (mon, 1199, "post")):
            self.assertEqual(scan_phase(cal.from_et(d, m)), want, (d, m))
        t0 = cal.from_et(eve, 570)
        m30 = [{"t": iso_utc(t0 + i * 1800), "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.0 + i, "v": 10} for i in range(14)]
        reg = to_bars(m30, MINUTE, 570, 960, False)
        self.assertEqual((len(reg), reg[-1].c), (7, 7.0))   # 9:30 .. 12:30
        al = to_bars(m30, MINUTE, 240, 1200, False)
        self.assertEqual(len(al), 14)
        h = yahoo_hours(al, 60)
        self.assertEqual(len(h), 8)
        self.assertEqual((h[3].t, h[3].c), (cal.from_et(eve, 750), 7.0))
        self.assertEqual((h[4].t, h[4].c), (cal.from_et(eve, 780), 9.0))

    def test_a478_minute_bars_are_asked_by_how_old_the_last_one_is(self):
        now, open4 = cal.from_et(D(2026, 12, 23), 14 * 60), cal.from_et(D(2026, 12, 23), 240)
        g = minute_groups([("QZNW", open4), ("QZAA", now - 60), ("QZBB", now - 180), ("QZSL", now - 3600)], now)
        self.assertEqual([(x.symbols, x.start) for x in g],
                         [(["QZAA", "QZBB"], now - 180), (["QZSL"], now - 3600), (["QZNW"], open4)])
        self.assertEqual(len(minute_groups([("QZAA", now - 60)], now)), 1)
        self.assertEqual(minute_groups([], now), [])

    def test_sip_cache_prior_days_and_failure(self):
        d = lambda y, m, dd: cal.days_from_civil(D(y, m, dd))   # noqa: E731
        self.assertEqual(prior_weekdays(d(2026, 12, 14)), [d(2026, 12, 9), d(2026, 12, 10), d(2026, 12, 11)])
        self.assertEqual(prior_weekdays(d(2026, 12, 28)), [d(2026, 12, 23), d(2026, 12, 24), d(2026, 12, 25)])
        out = scratch("market_sip_cache_fail")
        now = cal.from_et(D(2026, 12, 14), 600)
        r = sip_cache_poll(DisabledFetcher(), ["alpaca_sip"], out, ["QZAA"], now, 1800)
        self.assertEqual(r.mtf + r.htf, 0)
        self.assertGreater(r.failed, 0)
        self.assertFalse(os.path.exists(mtf_path(out, d(2026, 12, 14), "QZAA")))
        self.assertFalse(os.path.exists(htf_path(out, d(2026, 12, 14), "QZAA")))


class Cli(unittest.TestCase):
    def setUp(self):
        self.prod_root = scratch("market_cli")
        self.env = os.environ.get("OSA_PUBLIC_DATA")
        os.environ["OSA_PUBLIC_DATA"] = self.prod_root

    def tearDown(self):
        if self.env is None:
            os.environ.pop("OSA_PUBLIC_DATA", None)
        else:
            os.environ["OSA_PUBLIC_DATA"] = self.env

    def run_cli(self, *argv):
        o, e = io.StringIO(), io.StringIO()
        return cli.main(list(argv), o, e), o.getvalue(), e.getvalue()

    def test_live_refused_and_keys_status(self):
        rc, _, err = self.run_cli("feed", "--live")
        self.assertEqual(rc, 2)
        self.assertIn("gate 1 (feeds owner)", err)   # the twin's own feed needs feeds_owner osa_public
        json_io.atomic_write(self.prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}')
        json_io.atomic_write(self.prod_root + "/etc/jobs.json", '{"jobs": [{"name": "market_feed", "enabled": true}]}')
        rc, _, err = self.run_cli("feed", "--live")
        self.assertEqual(rc, 2)
        self.assertIn("names osa, not osa_public", err)   # osa_prod is the engine: never the twin's own feed
        rc, out, _ = self.run_cli("keys")
        self.assertEqual(rc, 0)
        self.assertIn("market/alpaca: key_id, secret_key", out)
        rc, out, _ = self.run_cli("status")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["feeds_owner"], "osa")
        self.assertEqual(self.run_cli("replay", "feed", "--now", "1")[0], 64)   # no --recorded
        self.assertEqual(self.run_cli("replay", "gainers", "--recorded", self.prod_root, "--now", "1")[0], 64)


    def test_snapshots_skip_follows_each_feeds_session(self):
        # A98: sip 04:00-20:00 ET as before; boats only in the overnight session before a trading day
        from osa.data.market.snapshots import snapshots_skip

        def t(y, m, d, h):
            return cal.from_et(D(y, m, d), h * 60)
        self.assertEqual(snapshots_skip("sip", t(2026, 12, 18, 10)), "")
        self.assertTrue(snapshots_skip("sip", t(2026, 12, 18, 21)).startswith("outside the sip session"))
        self.assertTrue(snapshots_skip("boats", t(2026, 12, 18, 10)).startswith("no overnight session now"))
        self.assertTrue(snapshots_skip("boats", t(2026, 12, 18, 21)).startswith(
            "no overnight session: 2026-12-19 is not a trading day"))
        self.assertTrue(snapshots_skip("boats", t(2026, 12, 19, 1)).startswith("no overnight session: 2026-12-19"))
        self.assertEqual(snapshots_skip("boats", t(2026, 12, 20, 21)), "")   # Sunday night before Monday
        self.assertEqual(snapshots_skip("boats", t(2026, 12, 21, 2)), "")
        self.assertEqual(snapshots_skip("boats", t(2026, 12, 21, 21)), "")
        self.assertIn("2026-12-25 is not a trading day", snapshots_skip("boats", t(2026, 12, 24, 21)))

    def test_overnight_session_cli(self):
        """The engine's test_overnight_session_cli.sh (A98): `market replay snapshots --feed boats` and `news hot boats`
        on a scratch root, a recorded fetcher with no answers and recorded snapshots only. A night with no session is
        a skip with exit 0; a night before a trading day is not."""
        from osa.data.news.hot import hot_main
        rec = scratch("overnight_cli_rec")
        json_io.atomic_write(rec + "/index.tsv", "")

        def et(day, hh, mm=0):
            y, m, d = (int(x) for x in day.split("-"))
            return str(cal.from_et(D(y, m, d), hh * 60 + mm))

        def snap(feed, now):
            rc, out, err = self.run_cli("replay", "snapshots", "--feed", feed, "--recorded", rec, "--now", now)
            return rc, (json.loads(out.splitlines()[0]) if out.strip() else {}), err

        for day, hh, mm in (("2026-12-18", 21, 0), ("2026-12-19", 1, 0), ("2026-12-19", 22, 0), ("2026-12-20", 2, 0),
                            ("2026-12-24", 21, 0)):
            rc, j, err = snap("boats", et(day, hh, mm))
            self.assertEqual(rc, 0, err)
            self.assertEqual(j["feed"], "boats")
            self.assertTrue(j["skipped"].startswith("no overnight session"), j)
        rc, j, _ = snap("boats", et("2026-12-18", 12))
        self.assertEqual(rc, 0)
        self.assertTrue(j["skipped"].startswith("no overnight session now"))
        for day, hh in (("2026-12-20", 21), ("2026-12-21", 2), ("2026-12-21", 21)):
            rc, j, err = snap("boats", et(day, hh))
            self.assertNotIn("skipped", j)
            self.assertEqual(j.get("feed"), "boats", err)
        rc, j, _ = snap("sip", et("2026-12-18", 21))
        self.assertEqual(rc, 0)
        self.assertTrue(j["skipped"].startswith("outside the sip session"))
        self.assertNotIn("skipped", snap("sip", et("2026-12-18", 10))[1])
        st = self.prod_root + "/market/status"
        self.assertFalse(os.path.isdir(st) and os.listdir(st))   # a replay writes no status file

        # news hot boats (recorded snapshots: Thursday night's, as the 12/19 feed test found them)
        hot, out_root = scratch("overnight_cli_hot"), scratch("overnight_cli_out")
        json_io.atomic_write(out_root + "/news/hot/ah_watch/closes_2026-12-20.json", '{"AAA": 4.0}\n')
        json_io.atomic_write(hot + "/snapshots/boats/%s.json" % et("2026-12-17", 21, 45),
                             '{"AAA": {"latestTrade": {"p": 4.0}}}\n')
        os.makedirs(hot + "/bars", exist_ok=True)
        os.makedirs(hot + "/items", exist_ok=True)
        json_io.atomic_write(hot + "/assets.json", "{}\n")
        json_io.atomic_write(hot + "/facts.json", "{}\n")

        def run_hot(now):
            o, e = io.StringIO(), io.StringIO()
            rc = hot_main(self.prod_root, {"--recorded": hot, "--at": now, "--out": out_root}, ["boats"], out=o, err=e)
            return rc, json.loads(o.getvalue().splitlines()[0]), e.getvalue()

        for day, hh, mm in (("2026-12-18", 21, 0), ("2026-12-19", 0, 55), ("2026-12-19", 1, 25), ("2026-12-20", 3, 0),
                            ("2026-12-24", 21, 0)):
            rc, j, err = run_hot(et(day, hh, mm))
            self.assertEqual(rc, 0, err)
            self.assertTrue(j["note"].startswith("skipped: no overnight session") and not j["error"], j)
        self.assertFalse([n for n in os.listdir(out_root + "/news/hot/ah_watch") if n.startswith("overnight_")])
        # Sunday 21:00, the night before Monday: the pass runs (recorded snapshots, no max age) and writes the file
        rc, j, err = run_hot(et("2026-12-20", 21))
        self.assertEqual(j["note"], "", err)
        self.assertTrue(os.path.isfile(out_root + "/news/hot/ah_watch/overnight_2026-12-20.json"), (rc, j, err))


if __name__ == "__main__":
    unittest.main()

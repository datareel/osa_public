# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM report (osa.data.tamreport): the watch list and extra file tickers, the ticker rule and the catalyst
headline tags, the frame pieces, and byte parity of `replay tam-report` with the reference engine on the synthetic
inputs of tests/fixtures/tam_report_synth. Tickers and headlines are invented.
Also (test_tam_report.cpp): A430 the analysts' grades and ex-dividend rows; A231 the Alpaca option contracts (open
interest) and snapshots on canned answers (no network): pages, hosts, 429 backoff, timeouts, the deadline, the symbol
cap, the merge by OCC symbol, the options file and the public summary copy (A224) with no raw open interest; A234 OSA's
own implied volatility; A437 the website's TAM date; A215 OOA's data root; the new settings."""
import copy
import io
import json
import math
import os
import re
import shutil
import unittest

from osa.calendar import market as cal
from osa.data import provider_chain as pc
from osa.data.market import cli
from osa.data.market import sources as msrc
from osa.data.market.config import MarketConfig, TamOptionsConfig, parse_config
from osa.data.news.source import Fetcher, Response
from osa.data.tamreport import analysis as ta
from osa.data.tamreport import frame as tf
from osa.data.tamreport import inputs as ti
from osa.data.tamreport import options_alpaca as oa
from osa.data.tamreport.inputs import extra_tickers, tag_headline, ticker_ok, watchlist_tickers

from .scen import REPO, scratch

FIX = os.path.join(REPO, "tests/fixtures/tam_report_synth")


def read(path):
    with open(path, "rb") as f:
        return f.read()


def files_under(d):
    out = []
    for dp, _dn, fn in os.walk(d):
        for n in fn:
            if not n.startswith("."):
                out.append(os.path.relpath(os.path.join(dp, n), d))
    return sorted(out)


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class Inputs(unittest.TestCase):
    def test_watchlists_and_extra_tickers(self):
        root = scratch("tam_lists")
        put(root + "/profiles/a/watchlists/long.txt", "# NAME: Long\nqzaa, QZMM # comment\n\nbad!ticker\nQZAA\n")
        put(root + "/profiles/a/watchlists/skip.txt", "# PROC:NO\nQZZZ\n")
        put(root + "/profiles/a/watchlists/archive/old.txt", "QZOLD\n")
        put(root + "/profiles/a/watchlists/empty.txt", "# nothing\n")
        put(root + "/profiles/b/watchlists/sub/swing.txt", "qzb.b QZES=F ^QZV\r\n")
        log = []
        self.assertEqual(watchlist_tickers(root + "/profiles", log), ["QZAA", "QZMM", "QZB.B", "QZES=F"])
        self.assertTrue(any("PROC:NO" in l for l in log))
        self.assertTrue(any("invalid ticker 'bad!ticker'" in l for l in log))
        self.assertTrue(any(l.endswith("empty.txt: no tickers") for l in log))
        put(root + "/tam_top10.csv", "Ticker,Name\nQZIB,Invented\n\"QZNV\",x\n")
        put(root + "/more.txt", "qzxx qzib\n")
        x = extra_tickers([root + "/tam_top10.csv", root + "/missing.csv", root + "/more.txt"], log)
        self.assertEqual(x, ["QZIB", "QZNV", "QZXX"])
        self.assertTrue(any("missing.csv not found" in l for l in log))
        self.assertEqual(watchlist_tickers(root + "/nope", log), [])

    def test_ticker_rule_and_tags(self):
        self.assertTrue(ticker_ok("QZB.B"))
        self.assertTrue(ticker_ok("^QZV"[1:]))
        self.assertFalse(ticker_ok("^QZV"))
        self.assertFalse(ticker_ok("qzaa"))
        self.assertFalse(ticker_ok("Q" * 21))
        self.assertEqual(tag_headline("Invented Co lifts outlook after Q3 results"), "Earnings, Guidance")
        self.assertEqual(tag_headline("Invented Co names new CEO"), "Management")
        self.assertEqual(tag_headline("Short sellers circle an invented maker"), "Short squeeze")
        self.assertEqual(tag_headline("A quiet day"), "General")
        self.assertEqual(tag_headline("Invented Co seconds the plan"), "General")   # "sec" needs a word end


class Frames(unittest.TestCase):
    def test_read_csv_types(self):
        f = tf.read_csv("A,B,C,D,E\n1,1.5,x,True,\n2,,y,False,\n", {"C"})
        self.assertEqual(f.kind, [tf.INT, tf.FLT, tf.OBJ, tf.BOOL, tf.FLT])
        self.assertEqual(f.rows[1]["B"] != f.rows[1]["B"], True)
        self.assertEqual(tf.to_csv(f), "A,B,C,D,E\n1,1.5,x,True,\n2,,y,False,\n")

    def test_frame_of_and_concat(self):
        a = tf.frame_of([{"T": "QZA", "S": 1}, {"T": "QZB"}])
        self.assertEqual(a.kind, [tf.OBJ, tf.FLT])
        b = tf.frame_of([{"T": "QZC", "S": 2, "F": True}])
        c = tf.concat(a, b)
        self.assertEqual(c.cols, ["T", "S", "F"])
        self.assertEqual(c.kind, [tf.OBJ, tf.FLT, tf.OBJ])
        self.assertEqual(tf.to_csv(c), "T,S,F\nQZA,1.0,\nQZB,,\nQZC,2.0,True\n")
        self.assertEqual(tf.to_csv(tf.Frame(["X"], [tf.OBJ], [{"X": ""}])), "X\n\"\"\n")

    def test_round_and_prune(self):
        self.assertEqual(tf.np_round(0.12345, 4), 0.1234)
        self.assertEqual(tf.py_round(2.675, 2), 2.67)
        d = scratch("tam_prune")
        for st in ("20261201_100000", "20261202_100000", "20261203_100000"):
            open(os.path.join(d, "QZA_bars_" + st + ".csv"), "w").close()
        self.assertEqual(tf.prune_runs(d, 2), 1)
        self.assertEqual(os.listdir(os.path.join(d, "archive")), ["QZA_bars_20261201_100000.csv"])


# the charts (A218): the engine draws <SYM>_<trend|gamma|gamma_public>_<stamp>.png, the twin the same names as .svg;
# the pages and the report name them, so the engine's names are read as .svg there
CHART = re.compile(r"_(trend|gamma|gamma_public)_\d{8}_\d{6}\.png$")
_CHART_B = re.compile(rb"(_(?:trend|gamma|gamma_public)_\d{8}_\d{6})\.png")


def svg_name(rel):
    return rel[:-4] + ".svg" if CHART.search(rel) else rel


def svg_names(b):
    return _CHART_B.sub(rb"\1.svg", b)


class TamParity(unittest.TestCase):
    """runs.json: --symbols (the paid profile table asked and saved, two pages of bars, a ticker with too few bars, an
    option chain refused, a word that is no ticker), the watch lists with --extra half an hour later (the saved
    profile table read, the merged summary), and the free quoteSummary reader (an unknown ticker). Every file of each
    output root byte-equal, none missing or extra; each run's printed report and exit status."""
    maxDiff = 4000

    def setUp(self):
        self.tmp = scratch("tam_report_parity")
        for d in ("prod_root", "prod_root_yfund"):
            shutil.copytree(os.path.join(FIX, d), os.path.join(self.tmp, d))
        self.env = {k: os.environ.get(k) for k in ("OSA_PUBLIC_DATA", "OSA_PUBLIC_OOA_DATA")}
        os.environ.pop("OSA_PUBLIC_OOA_DATA", None)

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_runs_byte_equal(self):
        with open(os.path.join(FIX, "runs.json")) as f:
            runs = json.load(f)
        fin = os.path.join(FIX, "in")
        for i, run in enumerate(runs):
            os.environ["OSA_PUBLIC_DATA"] = os.path.join(self.tmp, run["prod_root"])
            out = os.path.join(self.tmp, run.get("out", "out"))
            o, e = io.StringIO(), io.StringIO()
            argv = [a.replace("{in}", fin) for a in run["argv"]]
            rc = cli.main(argv + ["--recorded", os.path.join(FIX, "recorded"), "--out", out, "--in", fin], o, e)
            want = os.path.join(FIX, "expected", "stdout", "%02d" % i)
            self.assertEqual(str(rc), read(want + ".rc").decode().strip(), "run %02d rc; stderr: %s" % (i, e.getvalue()))
            self.assertEqual(o.getvalue().replace(out, "{out}").replace(fin, "{in}"), svg_names(read(want + ".txt")).decode(),
                             "run %02d report" % i)
        for d in sorted({run.get("out", "out") for run in runs}):
            got, want = os.path.join(self.tmp, d), os.path.join(FIX, "expected", d)
            self.assertEqual(files_under(got), sorted(svg_name(r) for r in files_under(want)))
            for rel in files_under(want):
                if CHART.search(rel):   # the engine's PNG, the twin's SVG: the geometry is test_tam_charts.py's
                    continue
                self.assertTrue(read(os.path.join(got, rel)) == svg_names(read(os.path.join(want, rel))),
                                "differs: " + d + "/" + rel)


# ---- canned answers (the engine test's FakeFetcher and AlpacaScript)
NOW = cal.from_et(cal.Date(2026, 12, 14), 20 * 60 + 30)


def param_of(r, k):
    for a, b in r.params:
        if a == k:
            return b
    return ""


class FakeFetcher(Fetcher):
    """the bars from Alpaca and the options from Yahoo; anything else no answer"""

    def __init__(self):
        self.asked = []

    def get(self, r):
        self.asked.append(r.source + " " + r.url)
        if r.source == "alpaca_sip":
            bars = []
            for i in range(120):
                p = 100 + i * 0.5
                dd = cal.civil_from_days(cal.days_from_civil(cal.Date(2026, 6, 1)) + i)
                bars.append({"t": "%04d-%02d-%02dT04:00:00Z" % (dd.y, dd.m, dd.d), "o": p, "h": p + 1, "l": p - 1,
                             "c": p + 0.25, "v": 1000000 + i})
            return Response(200, json.dumps({"bars": {(r.symbols or ["TST"])[0]: bars}, "next_page_token": None}), "")
        if r.source == "yfinance_options":
            c = {"contractSymbol": "TST261218C00160000", "strike": 160.0, "currency": "USD", "lastPrice": 2.0,
                 "change": 0.0, "percentChange": 0.0, "volume": 900, "openInterest": 100, "bid": 1.9, "ask": 2.1,
                 "contractSize": "REGULAR", "lastTradeDate": 1797282000, "impliedVolatility": 0.4, "inTheMoney": False}
            doc = {"optionChain": {"result": [{"expirationDates": [1797552000],
                                               "options": [{"calls": [c], "puts": []}]}], "error": None}}
            return Response(200, json.dumps(doc), "")
        return Response(0, "", "no answer")


def contract_of(occ, typ, exp, strike, oi):
    return {"symbol": occ, "type": typ, "expiration_date": exp, "strike_price": strike, "open_interest": oi,
            "open_interest_date": "2026-12-11", "status": "active", "style": "american"}


def canned_contracts(page):
    if page == 0:
        return {"option_contracts": [contract_of("TST261218C00160000", "call", "2026-12-18", "160", "1200"),
                                     contract_of("TST261218P00150000", "put", "2026-12-18", "150", "800")],
                "next_page_token": "p2"}
    return {"option_contracts": [contract_of("TST270115C00170000", "call", "2027-01-15", "170", "300"),
                                 contract_of("TST261218C00017500", "call", "2026-12-18", "17.5", "0"),
                                 contract_of("TST270319C00200000", "call", "2027-03-19", "200", "5")],
            "next_page_token": None}


def canned_snapshots(page):
    if page == 0:
        return {"snapshots": {"TST261218C00160000": {
            "latestQuote": {"bp": 2.1, "ap": 2.3}, "latestTrade": {"p": 2.2, "t": "2026-12-14T20:59:00.000123Z"},
            "dailyBar": {"t": "2026-12-14T05:00:00Z", "v": 1500, "c": 2.2}, "prevDailyBar": {"c": 2.0},
            "impliedVolatility": 0.45}}, "next_page_token": "s2"}
    return {"snapshots": {
        "TST261218P00150000": {"latestQuote": {"bp": 0.9, "ap": 1.1}, "dailyBar": {"t": "2026-12-11T05:00:00Z", "v": 99},
                               "impliedVolatility": 0.5},
        "TST261218C00017500": {"latestQuote": {"bp": 13.5, "ap": 18.5}}}, "next_page_token": None}


class AlpacaFetcher(FakeFetcher):
    """the canned Alpaca: contracts and snapshots in two pages each; override(r) -> a Response answers instead"""

    def __init__(self, clock=None, override=None):
        super().__init__()
        self.alp, self.at, self.clock, self.override, self.yahoo = [], [], clock, override, 0

    def get(self, r):
        if r.source == "alpaca_contracts":
            self.alp.append(r)
            self.at.append(self.clock[0] if self.clock else 0)
            x = self.override(r) if self.override else None
            if x is not None:
                return x
            tok = param_of(r, "page_token")
            if r.label.startswith("alpaca_contracts"):
                return Response(200, json.dumps(canned_contracts(1 if tok else 0)), "")
            if r.label == "alpaca_option_snapshots":
                return Response(200, json.dumps(canned_snapshots(1 if tok else 0)), "")
            return Response(0, "", "unknown request")
        if r.source == "yfinance_options":
            self.yahoo += 1
        return super().get(r)


def resp(status, body="", retry_after=""):
    x = Response(status, body, "")
    x.retry_after = retry_after
    return x


def alpaca(f, clk, cfg=None, deadline=0.0):
    def sleep(sec):
        clk[0] += sec
    return oa.AlpacaOptions(f, cfg or TamOptionsConfig(), deadline, lambda: clk[0], sleep)


class Catalysts(unittest.TestCase):
    def test_analyst_and_dividend_catalysts(self):   # A430
        now, noon = NOW, cal.from_et(cal.Date(2026, 12, 11), 12 * 60)

        def epoch(m, d):
            return cal.days_from_civil(cal.Date(2026, m, d)) * 86400
        grades = [{"epochGradeDate": noon, "firm": "Firm A", "action": "up", "fromGrade": "Hold", "toGrade": "Buy"},
                  {"epochGradeDate": noon - 3600, "firm": "Firm B", "action": "init", "fromGrade": "",
                   "toGrade": "Neutral"},
                  {"epochGradeDate": now - 40 * 86400, "firm": "Firm C", "action": "down", "fromGrade": "Buy",
                   "toGrade": "Hold"}]
        cal_ev = {"exDividendDate": epoch(12, 20), "earnings": {"earningsDate": [epoch(9, 1), epoch(12, 30), epoch(12, 28)]}}
        doc = {"quoteSummary": {"result": [{"upgradeDowngradeHistory": {"history": grades}, "calendarEvents": cal_ev}]}}
        ok, ev, _ = ti.parse_events(json.dumps(doc), "2026-12-14")
        self.assertTrue(ok)
        self.assertEqual(ev.ex_dividend, "2026-12-20")
        self.assertEqual(ev.earnings, "2026-12-28")
        f = ti.catalysts_of([], "QZTA", ev.earnings, now, 7, ev, 30)
        self.assertEqual(len(f.rows), 4)   # Firm C is too old
        self.assertEqual(f.rows[0]["Detail"], "Firm B: init -> Neutral")
        self.assertEqual(f.rows[1]["Detail"], "Firm A: up Hold -> Buy")
        self.assertEqual(f.rows[1]["Timestamp"], "2026-12-11 12:00:00")
        self.assertEqual(f.rows[2]["Type"], "Ex-dividend")
        self.assertEqual([r["Number"] for r in f.rows], [1, 2, 3, 4])
        self.assertEqual(len(ta.public_catalysts(f).rows), 2)
        ev.ex_dividend = "2026-10-01"   # more than 30 days ago
        self.assertEqual(len(ti.catalysts_of([], "QZTA", "", now, 7, ev, 30).rows), 2)
        ok, ev, _ = ti.parse_events('{"quoteSummary":{"result":[{}],"error":null}}', "2026-12-14")
        self.assertTrue(ok and not ev.grades and not ev.ex_dividend)
        self.assertFalse(ti.parse_events("no", "2026-12-14")[0])
        self.assertFalse(ti.parse_events('{"quoteSummary":{"result":null}}', "2026-12-14")[0])


class AlpacaContracts(unittest.TestCase):
    def test_contract_row_merges_by_occ(self):
        snaps = dict(canned_snapshots(0)["snapshots"], **canned_snapshots(1)["snapshots"])
        self.assertEqual(oa.snapshot_session(snaps), "2026-12-14")
        c1 = oa.alpaca_contract_row(contract_of("TST261218C00160000", "call", "2026-12-18", "160", "1200"),
                                    snaps["TST261218C00160000"], "2026-12-14", 159.75)
        self.assertEqual(c1["contractSymbol"], "TST261218C00160000")
        self.assertEqual(c1["openInterest"], 1200)   # the contract list's open interest (a string there)
        self.assertIsInstance(c1["openInterest"], int)
        self.assertEqual(c1["strike"], 160.0)
        self.assertEqual(c1["bid"], 2.1)
        self.assertEqual(c1["volume"], 1500.0)
        self.assertAlmostEqual(c1["change"], 0.2, places=9)
        self.assertAlmostEqual(c1["percentChange"], 10.0, places=9)
        self.assertEqual(c1["impliedVolatility"], 0.45)
        self.assertEqual(c1["lastTradeDate"], cal.days_from_civil(cal.Date(2026, 12, 14)) * 86400 + 20 * 3600 + 59 * 60)
        self.assertFalse(c1["inTheMoney"])   # a 160 call, the stock at 159.75
        p1 = oa.alpaca_contract_row(contract_of("TST261218P00150000", "put", "2026-12-18", "150", "800"),
                                    snaps["TST261218P00150000"], "2026-12-14", 159.75)
        self.assertIsNone(p1["volume"])      # a stale daily bar
        self.assertFalse(p1["inTheMoney"])
        c2 = oa.alpaca_contract_row(contract_of("TST270115C00170000", "call", "2027-01-15", "170", "300"), {},
                                    "2026-12-14", float("nan"))
        self.assertEqual(c2["openInterest"], 300)
        self.assertTrue(c2["bid"] is None and c2["impliedVolatility"] is None and c2["lastTradeDate"] is None)
        self.assertEqual(c2["lastPrice"], 0.0)
        r = ti.yahoo_contracts([c1, c2])   # the same frames as Yahoo's: 14 columns, openInterest int64
        self.assertEqual(len(r.cols), 14)
        self.assertEqual(r.dtypes[r.ci("openInterest")], "int64")
        self.assertEqual(r.dtypes[r.ci("volume")], "float64")
        self.assertEqual(r.rows[0][1], "2026-12-14 20:59:00+00:00")

    def test_pages_hosts_feeds_and_timeouts(self):
        clk = [1000.0]

        def paper(r):   # a paper key: the live API 403, the paper one the list; no paid options feed: 403
            if r.label == "alpaca_contracts" or (r.label == "alpaca_option_snapshots" and param_of(r, "feed") == "opra"):
                return resp(403, '{"message": "forbidden"}')
            return None
        f = AlpacaFetcher(clk, paper)
        a = alpaca(f, clk)
        c = a.fetch("TST", "2026-12-14", 45, 6, 159.75)
        self.assertEqual(c.outcome, oa.OK)
        self.assertEqual(c.warning, "")
        self.assertEqual(c.expirations, ["2026-12-18", "2027-01-15"])   # 03/19 is past 45 days
        self.assertEqual((c.contracts, c.quoted, c.oi_date), (4, 3, "2026-12-11"))
        self.assertEqual(len(c.chains), 2)
        self.assertEqual(len(c.chains[0][0].rows), 2)   # 12/18 calls: 17.5, 160 (by strike)
        self.assertEqual(c.chains[0][0].rows[0][0], "TST261218C00017500")
        self.assertEqual(len(c.chains[0][1].rows), 1)
        self.assertEqual(len(c.chains[1][0].rows), 1)
        q = f.alp   # contracts: live 403, paper page 1, page 2; snapshots: paid 403, indicative page 1, page 2
        self.assertEqual(len(q), 6)
        self.assertEqual(a.requests(), 6)
        self.assertEqual(q[0].label, "alpaca_contracts")
        self.assertEqual(q[1].label, "alpaca_contracts_paper")
        self.assertEqual([param_of(q[1], k) for k in ("limit", "underlying_symbols", "status", "expiration_date_gte",
                                                      "expiration_date_lte", "page_token")],
                         ["10000", "TST", "active", "2026-12-14", "2027-01-28", ""])
        self.assertEqual(param_of(q[2], "page_token"), "p2")
        self.assertEqual(param_of(q[3], "feed"), "opra")
        self.assertEqual(param_of(q[4], "feed"), "indicative")
        self.assertEqual([param_of(q[4], k) for k in ("limit", "expiration_date_gte", "expiration_date_lte")],
                         ["1000", "2026-12-18", "2027-01-15"])
        self.assertEqual(param_of(q[5], "page_token"), "s2")
        for r in q:
            self.assertEqual((r.timeout_sec, r.connect_timeout_sec, r.key_record), (30, 10, "market/alpaca"))
            for h in r.headers:   # no key in the request
                self.assertTrue(h[1].startswith("{key:") or h[0] == "Accept")
        for i in range(1, len(f.at)):   # the pacing: 150 a minute, 0.4 s between two requests
            self.assertGreaterEqual(f.at[i] - f.at[i - 1], 0.4 - 1e-9)
        one = alpaca(AlpacaFetcher(), clk).fetch("TST", "2026-12-14", 45, 1, 159.75)   # the nearest expiration only
        self.assertEqual((one.expirations, one.contracts), (["2026-12-18"], 3))
        capped = TamOptionsConfig()
        capped.max_pages = 1
        part = alpaca(AlpacaFetcher(), clk, capped).fetch("TST", "2026-12-14", 45, 6, 159.75)
        self.assertEqual((part.outcome, part.contracts), (oa.OK, 2))
        self.assertIn("more than 1 pages of contracts", part.warning)

    def test_429_waits_retry_after_then_backoff(self):
        clk, n = [1000.0], {"c": 0, "s": 0}

        def first_429(r):
            if r.label == "alpaca_contracts":
                n["c"] += 1
                if n["c"] == 1:
                    return resp(429, "{}", "7")
            if r.label == "alpaca_option_snapshots":
                n["s"] += 1
                if n["s"] == 1:
                    return resp(429, "{}")   # no Retry-After: backoff_base_sec
            return None
        f = AlpacaFetcher(clk, first_429)
        a = alpaca(f, clk)
        c = a.fetch("TST", "2026-12-14", 45, 6, 159.75)
        self.assertEqual((c.outcome, c.quoted, a.retries(), a.requests()), (oa.OK, 3, 2, 6))
        self.assertGreaterEqual(a.waited(), 7 + 5 - 1e-9)
        self.assertGreaterEqual(f.at[1] - f.at[0], 7 - 1e-9)   # the contract list waited Retry-After
        self.assertGreaterEqual(f.at[4] - f.at[3], 5 - 1e-9)   # the snapshots waited the backoff
        # a Retry-After past backoff_cap_sec: no wait, Alpaca stopped for the run
        g = AlpacaFetcher(override=lambda r: resp(429, "{}", "600"))
        before = clk[0]
        b = alpaca(g, clk)
        d = b.fetch("TST", "2026-12-14", 45, 6, 159.75)
        self.assertEqual(d.outcome, oa.FAILED)
        self.assertTrue(b.down())
        self.assertIn("HTTP 429", d.error)
        self.assertEqual(len(g.alp), 1)
        self.assertLess(clk[0] - before, 1)
        k = AlpacaFetcher(override=lambda r: resp(429, "{}"))   # 429 after every retry
        e = alpaca(k, clk)
        self.assertEqual(e.fetch("TST", "2026-12-14", 45, 6, 159.75).outcome, oa.FAILED)
        self.assertEqual(len(k.alp), 1 + TamOptionsConfig().max_retries)
        self.assertGreaterEqual(e.waited(), 5 + 10 + 20 - 1e-9)

    def test_timeout_deadline_and_symbols_not_served(self):
        clk = [1000.0]
        f = AlpacaFetcher(override=lambda r: Response(0, "", "no answer from alpaca_contracts: Timeout was reached"))
        a = alpaca(f, clk)
        c = a.fetch("TST", "2026-12-14", 45, 6, 159.75)
        self.assertEqual(c.outcome, oa.FAILED)
        self.assertIn("Timeout", c.error)
        self.assertTrue(a.down())
        self.assertEqual(len(f.alp), 1 + TamOptionsConfig().max_retries)
        self.assertEqual(a.fetch("TSU", "2026-12-14", 45, 6, 10).outcome, oa.FAILED)   # the next ticker asks nothing
        self.assertEqual(len(f.alp), 1 + TamOptionsConfig().max_retries)
        g = AlpacaFetcher()   # past the job's deadline: no request is started
        d = alpaca(g, clk, deadline=clk[0] - 1).fetch("TST", "2026-12-14", 45, 6, 159.75)
        self.assertEqual(d.outcome, oa.FAILED)
        self.assertIn("deadline", d.error)
        self.assertEqual(g.alp, [])
        h = AlpacaFetcher(override=lambda r: resp(503))   # a backoff that would pass the deadline is not waited
        self.assertEqual(alpaca(h, clk, deadline=clk[0] + 2).fetch("TST", "2026-12-14", 45, 6, 159.75).outcome, oa.FAILED)
        self.assertEqual(len(h.alp), 1)
        k = AlpacaFetcher(override=lambda r: resp(422, '{"message": "invalid underlying"}')
                          if param_of(r, "underlying_symbols") == "ODD" else None)
        n = alpaca(k, clk)
        self.assertEqual(n.fetch("ODD", "2026-12-14", 45, 6, 1).outcome, oa.NOT_SERVED)
        self.assertEqual(n.fetch("^VIX", "2026-12-14", 45, 6, 1).outcome, oa.NOT_SERVED)
        self.assertFalse(n.down())
        self.assertEqual(len(k.alp), 1)
        self.assertEqual(n.fetch("BRK-B", "2026-12-14", 45, 6, 1).outcome, oa.OK)
        self.assertEqual(param_of(k.alp[1], "underlying_symbols"), "BRK.B")
        m = AlpacaFetcher(override=lambda r: resp(200, '{"option_contracts": [], "next_page_token": null}')
                          if r.label == "alpaca_contracts" else None)
        none = alpaca(m, clk).fetch("TST", "2026-12-14", 45, 6, 1)   # answered, no chain, no snapshot asked
        self.assertEqual((none.outcome, none.expirations), (oa.OK, []))
        self.assertIn("no listed option contracts", none.warning)
        self.assertEqual(len(m.alp), 1)

    def test_class_share_symbol(self):
        self.assertEqual([msrc.alpaca_underlying(x) for x in ("BRK-B", "brk-b", "BRK.B", "BF-A", "AAPL")],
                         ["BRK.B", "BRK.B", "BRK.B", "BF.A", "AAPL"])
        for x in ("SHOP.TO", "^VIX", "ES=F", "A-B-C"):
            self.assertEqual(msrc.alpaca_underlying(x), "")
        q = msrc.option_contracts_request(0, msrc.alpaca_underlying("BRK-B"), "2026-12-22", "2027-02-05", 10000, "")
        self.assertEqual(param_of(q, "underlying_symbols"), "BRK.B")
        s = msrc.option_snapshots_request(msrc.alpaca_underlying("BRK-B"), "paid", "2026-12-24", "2027-01-29", 1000, "")
        self.assertTrue(s.url.endswith("/BRK.B"))

    def test_settings_are_typed(self):
        mc = MarketConfig()
        with open(os.path.join(REPO, "etc/market.json")) as fh:
            ok, _ = parse_config(json.load(fh), mc)
        self.assertTrue(ok)
        self.assertEqual((mc.tam_options.max_symbols, mc.tam_options.rate_per_min, mc.tam_options.snapshot_feed),
                         (200, 150, "paid"))
        for bad in ('{"tam_options": {"max_symbols": 0}}', '{"tam_options": {"rate_per_min": 500}}',
                    '{"tam_options": {"snapshot_feed": "sip"}}', '{"tam_options": {"api_key": "x"}}',
                    '{"tam_options": {"backoff_base_sec": 60, "backoff_cap_sec": 30}}', '{"tam_options": {"unknown": 1}}'):
            ok, why = parse_config(json.loads(bad), MarketConfig())
            self.assertFalse(ok)
            self.assertTrue(why)

    def test_report_settings_defaults(self):
        s = ta.Settings()
        self.assertEqual((s.plot_bars, s.charts, s.analyst_days), (300, True, 30))
        c = ti.TamRunConfig()
        self.assertEqual((c.deadline, c.analyst_events, c.alpaca.max_symbols), (0.0, True, 200))
        self.assertEqual(ta.gamma_concentration(0.6), "Call heavy")
        self.assertEqual(ta.gamma_concentration(0.4), "Put heavy")
        self.assertEqual(ta.gamma_concentration(0.5), "Balanced")


class ImpliedVol(unittest.TestCase):   # A234
    def test_black_scholes_round_trip(self):
        self.assertLess(abs(ta.bs_price(100, 100, 1, 0.2, 0.05, True) - 10.4506), 1e-4)
        self.assertLess(abs(ta.bs_price(100, 100, 1, 0.2, 0.05, False) - 5.5735), 1e-4)
        solved = 0
        for call in (True, False):
            for k in (60.0, 80.0, 95.0, 100.0, 105.0, 120.0, 150.0):
                for days in (1.0, 2.0, 7.0, 30.0, 180.0):
                    for vol in (0.05, 0.2, 0.6, 1.5, 4.0):
                        t = days / 365
                        price = ta.bs_price(100, k, t, vol, 0.04, call)
                        if call:   # put-call parity of the pricer itself
                            self.assertLess(abs(price - ta.bs_price(100, k, t, vol, 0.04, False)
                                                - (100 - k * math.exp(-0.04 * t))), 1e-9)
                        iv = ta.implied_vol(price, 100, k, t, 0.04, call)
                        vega = (ta.bs_price(100, k, t, vol + 1e-4, 0.04, call)
                                - ta.bs_price(100, k, t, vol - 1e-4, 0.04, call)) / 2e-4
                        if vega < 1e-3 or price < 1e-6:
                            continue
                        self.assertTrue(math.isfinite(iv))
                        self.assertLess(abs(iv - vol), 1e-5)
                        self.assertLess(abs(ta.bs_price(100, k, t, iv, 0.04, call) - price), 1e-6)
                        solved += 1
        self.assertGreater(solved, 100)
        self.assertLess(abs(ta.implied_vol(ta.bs_price(0.6, 0.5, 1.0 / 365, 2.5, 0.04, True), 0.6, 0.5, 1.0 / 365, 0.04,
                                           True) - 2.5), 1e-5)
        nan = float("nan")
        for args in ((15, 100, 80, 30.0 / 365, 0.04, True), (3, 100, 120, 30.0 / 365, 0.04, False),
                     (101, 100, 100, 30.0 / 365, 0.04, True), (0, 100, 100, 30.0 / 365, 0.04, True),
                     (2, nan, 100, 30.0 / 365, 0.04, True), (2, 100, 0, 30.0 / 365, 0.04, True),
                     (1e-9, 100, 100, 30.0 / 365, 0.04, True)):
            self.assertTrue(math.isnan(ta.implied_vol(*args)), args)
        self.assertEqual(ta.option_years("2026-12-22", "2026-12-24"), 2.0 / 365)
        self.assertEqual(ta.option_years("2026-12-22", "2026-12-22"), 1.0 / 365)
        self.assertEqual(ta.option_years("2026-12-22", "2026-12-18"), 1.0 / 365)
        self.assertEqual(ta.option_years("2026-12-22", "2027-01-15"), 24.0 / 365)
        self.assertEqual((ta.IV_MIN, ta.IV_MAX), (0.01, 5.0))

    def test_osa_fill_of_a_contract_row(self):
        def row_of(snap, occ, typ, strike):
            c = contract_of(occ, typ, "2027-01-15", strike, "100")
            return c, oa.alpaca_contract_row(c, snap, "2026-12-22", 584.17)
        c, r = row_of({"latestQuote": {"bp": 9.4, "ap": 10.2}}, "QZBB270115C00590000", "call", "590")
        self.assertIsNone(r["impliedVolatility"])
        self.assertTrue(oa.osa_implied_vol(r, c, "2026-12-22", 584.17, 0.04))   # the mid's IV
        iv = r["impliedVolatility"]
        self.assertTrue(0.1 < iv < 0.5)
        self.assertEqual(iv, round(iv * 10000) / 10000)   # 4 places
        self.assertLess(abs(ta.bs_price(584.17, 590, 24.0 / 365, iv, 0.04, True) - 9.8), 0.01)
        c, r = row_of({"latestQuote": {"bp": 0.0, "ap": 12.0}, "latestTrade": {"p": 6.5, "t": "2026-12-22T15:00:00Z"},
                       "impliedVolatility": 0}, "QZBB270115P00580000", "put", "580")   # an IV of 0 is none; the trade
        self.assertTrue(oa.osa_implied_vol(r, c, "2026-12-22", 584.17, 0.04))
        self.assertLess(abs(ta.bs_price(584.17, 580, 24.0 / 365, r["impliedVolatility"], 0.04, False) - 6.5), 0.01)
        c, r = row_of({"latestQuote": {"bp": 9.4, "ap": 10.2}, "impliedVolatility": 0.33}, "QZBB270115C00590000",
                      "call", "590")
        self.assertFalse(oa.osa_implied_vol(r, c, "2026-12-22", 584.17, 0.04))   # Alpaca's own kept
        self.assertEqual(r["impliedVolatility"], 0.33)
        c, r = row_of({"latestQuote": {"bp": 0.0, "ap": 0.05}}, "QZBB270115C00700000", "call", "700")   # no price
        self.assertFalse(oa.osa_implied_vol(r, c, "2026-12-22", 584.17, 0.04))
        self.assertIsNone(r["impliedVolatility"])
        c, r = row_of({"latestQuote": {"bp": 280.0, "ap": 282.0}}, "QZBB270115C00290000", "call", "290")   # < intrinsic
        self.assertFalse(oa.osa_implied_vol(r, c, "2026-12-22", 584.17, 0.04))
        self.assertIsNone(r["impliedVolatility"])
        c, r = row_of({"latestQuote": {"bp": 9.4, "ap": 10.2}}, "QZBB270115C00590000", "call", "590")
        self.assertFalse(oa.osa_implied_vol(r, c, "2026-12-22", float("nan"), 0.04))   # no spot
        c, r = row_of({"latestQuote": {"bp": 0.04, "ap": 0.05}}, "QZBL1270115C00005000", "call", "5")   # adjusted
        self.assertFalse(oa.osa_implied_vol(r, c, "2026-12-22", 5.44, 0.04))
        c, r = row_of({"latestQuote": {"bp": 0.8, "ap": 1.0}}, "TST270115C00005000", "call", "5")
        c["size"] = "10"
        self.assertFalse(oa.osa_implied_vol(r, c, "2026-12-22", 5.44, 0.04))
        c["size"] = "100"
        self.assertTrue(oa.osa_implied_vol(r, c, "2026-12-22", 5.44, 0.04))


def text_of(p):
    try:
        with open(p) as fh:
            return fh.read()
    except OSError:
        return ""


def rows_of(p):
    import csv
    with open(p, newline="") as fh:
        return list(csv.reader(fh))


class AlpacaRuns(unittest.TestCase):
    """runs through the repo's etc/providers.json chains (alpaca_contracts first) on the canned Alpaca"""

    def setUp(self):
        self.pcfg, errs = pc.load_providers_file(os.path.join(REPO, "etc/providers.json"))
        self.assertIsNotNone(self.pcfg, errs)

    def chains(self, prod_root):
        def chain(kind, svc):
            c = copy.copy(self.pcfg.services[kind])
            c.service = svc
            return pc.ProviderChain(c, prod_root)
        return chain("quotes", "quotes_tam_report"), chain("options", "options_tam_report"), \
            chain("fundamentals", "fundamentals_tam_report")

    def owner_osa(self, prod_root, out):
        put(prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}')
        put(out + "/var/stock_market_data/finvizelite_profile_stock_table_20261214_200001_%d.csv" % (NOW - 1800),
            "Ticker,Company,Sector,Industry,Market Cap,Shares Float,Short Float,Short Ratio,Earnings Date\n"
            "TST,Test Co,Technology,Software,1000000000.0,50000000.0,20.00%,6.1,1/20/2027 8:00:00 AM\n")

    def run_with(self, f, tickers, cfg=None, name="tam_alp"):
        prod_root, out = scratch(name + "_prod_root"), scratch(name + "_out")
        self.owner_osa(prod_root, out)
        clk = [1000.0]
        cfg = cfg or ti.TamRunConfig()
        cfg.clock = lambda: clk[0]

        def sleep(sec):
            clk[0] += sec
        cfg.sleep = sleep
        q, o, fu = self.chains(prod_root)
        return ti.tam_report_run(q, o, fu, f, cfg, out, prod_root, tickers, NOW, None), prod_root, out

    def test_run_writes_the_options_file(self):
        self.assertEqual(self.pcfg.services["options"].chain[0].name, "alpaca_contracts")   # the paid primary
        self.assertEqual(self.pcfg.services["options"].chain[-1].name, "yfinance_options")  # the free backup
        f = AlpacaFetcher()
        r, _prod_root, out = self.run_with(f, ["TST"])
        self.assertEqual(r.written, 1)
        self.assertEqual(r.chains["options"].provider, "alpaca_contracts")
        self.assertEqual(r.chains["options"].level, pc.PASS)
        self.assertTrue(r.ok())
        self.assertEqual(f.yahoo, 0)   # the backup not asked
        d = out + "/all_stocks/TST"
        path = d + "/TST_options_20261214_203000.csv"
        rows = rows_of(path)
        self.assertEqual(text_of(path).split("\n")[0],
                         "Type,Expiration,contractSymbol,lastTradeDate,strike,lastPrice,bid,ask,change,percentChange,"
                         "volume,openInterest,impliedVolatility,inTheMoney,contractSize,currency,Unusual,Gamma,GEX")
        self.assertEqual(rows[0].index("openInterest"), 11)
        self.assertEqual(len(rows), 5)   # the four contracts within 45 days
        by = {x[2]: x for x in rows[1:]}
        self.assertEqual(by["TST261218C00160000"][10:13], ["1500.0", "1200", "0.45"])
        self.assertEqual(by["TST261218P00150000"][11], "800")
        self.assertEqual(by["TST270115C00170000"][11], "300")
        line = [l for l in text_of(path).split("\n") if l.startswith("Call,2026-12-18,TST261218C00017500,")]
        self.assertEqual(line, ["Call,2026-12-18,TST261218C00017500,,17.5,0.0,13.5,18.5,0.0,0.0,0.0,0,0.0,True,REGULAR,"
                                "USD,False,,0.0"])
        self.assertFalse([n for n in os.listdir(d) if n.startswith(".")])   # the atomic write left no temp file
        s = rows_of(d + "/TST_summary_20261214_203000.csv")
        self.assertEqual(len(s), 2)
        self.assertNotEqual(s[1][s[0].index("Call_Open_Interest")], "0")
        pub = text_of(out + "/all_stocks/summary_reports/all_stocks_summary_public.csv")
        self.assertTrue(pub)
        for bad in ("Open_Interest", "OI_Ratio", "openInterest", "Short_Percent_Of_Float", "Float_Shares"):
            self.assertNotIn(bad, pub)
        self.assertTrue(any(l.startswith("alpaca_contracts: 1 of 1 tickers answered (cap 200)") for l in r.log))

    def test_symbol_cap_and_fallback_to_yfinance(self):
        for rnd in (0, 1):
            cfg = ti.TamRunConfig()
            if rnd == 0:
                cfg.alpaca = TamOptionsConfig()
                cfg.alpaca.max_symbols = 1   # the cap: TST on Alpaca, TSU on the next provider
                f = AlpacaFetcher()
            else:
                f = AlpacaFetcher(override=lambda r: resp(500))   # Alpaca down: 500 after every retry
            r, prod_root, _out = self.run_with(f, ["TST", "TSU"], cfg, "tam_cap%d" % rnd)
            self.assertEqual(r.written, 2)
            if rnd == 0:
                self.assertEqual(r.chains["options"].provider, "alpaca_contracts")   # the cap is no failure
                self.assertEqual(r.chains["options"].level, pc.PASS)
                self.assertEqual(f.yahoo, 1)   # TSU only
                for a in f.alp:
                    self.assertEqual(param_of(a, "underlying_symbols") or "TST", "TST")
                self.assertIn("WARNING: alpaca_contracts symbol cap 1 reached: 1 tickers left to the next provider", r.log)
            else:
                self.assertEqual(r.chains["options"].provider, "yfinance_options")
                self.assertEqual(r.chains["options"].level, pc.FAIL)   # a paid provider fell back: FAIL
                self.assertFalse(r.ok())
                self.assertEqual(f.yahoo, 2)
                self.assertEqual(len(f.alp), 1 + cfg.alpaca.max_retries)   # stopped after TST
                self.assertTrue(any(l.startswith("WARNING: alpaca_contracts stopped for this run: alpaca_contracts TST: "
                                                 "HTTP 500") for l in r.log))
                with open(prod_root + "/services/options_tam_report/status.json") as fh:
                    st = json.load(fh)
                self.assertEqual(st.get("primary"), "alpaca_contracts")
                self.assertTrue(st.get("paid_fallback"))

    def test_quotes_without_iv_get_gamma(self):
        cs, sn = [], {}
        for exp in ("2026-12-18", "2027-01-15"):
            for k in range(150, 171, 5):
                for typ in ("call", "put"):
                    e = exp[2:].replace("-", "")
                    occ = "QZBB%s%s%08d" % (e, "C" if typ == "call" else "P", k * 1000)
                    cs.append(contract_of(occ, typ, exp, str(k), str(100 + k)))
                    mid = ta.bs_price(159.75, k, ta.option_years("2026-12-14", exp), 0.3, 0.04, typ == "call")
                    sn[occ] = {"latestQuote": {"bp": mid * 0.98, "ap": mid * 1.02}}   # priced at 30 %

        def brk(r):
            if r.label.startswith("alpaca_contracts"):
                if param_of(r, "underlying_symbols") != "QZB.B":
                    return None
                return resp(200, json.dumps({"option_contracts": cs, "next_page_token": None}))
            if r.label == "alpaca_option_snapshots" and r.url.endswith("/snapshots/QZB.B"):
                return resp(200, json.dumps({"snapshots": sn, "next_page_token": None}))
            return None
        r, _prod_root, out = self.run_with(AlpacaFetcher(override=brk), ["QZB-B"], name="tam_iv")
        self.assertEqual(r.written, 1)
        self.assertEqual(r.chains["options"].provider, "alpaca_contracts")
        d = out + "/all_stocks/QZB-B"
        rows = rows_of(d + "/QZB-B_options_20261214_203000.csv")
        self.assertEqual(len(rows), 21)
        ivc, gc, xc = (rows[0].index(x) for x in ("impliedVolatility", "Gamma", "GEX"))
        self.assertEqual(ivc, 12)
        with_gex = 0
        for x in rows[1:]:
            self.assertLess(abs(float(x[ivc]) - 0.3), 1e-3)
            self.assertGreater(float(x[gc]), 0)
            with_gex += abs(float(x[xc])) > 0
        self.assertEqual(with_gex, 20)
        g = [rows_of(os.path.join(d, n)) for n in os.listdir(d) if n.startswith("QZB-B_gamma_by_strike_")][0]
        self.assertTrue(any(v and float(v) != 0 for x in g[1:] for v in x[1:]))
        self.assertIn("INFO QZB-B: alpaca_contracts: 20 contracts (20 quoted), open interest of 2026-12-11, IV computed by "
                      "OSA for 20 contracts (none from Alpaca)", r.log)
        self.assertTrue(any(l.startswith("alpaca_contracts: 1 of 1 tickers answered") and
                            "IV computed by OSA for 20 contracts" in l for l in r.log))
        pub = text_of(out + "/all_stocks/summary_reports/all_stocks_summary_public.csv")
        self.assertTrue(pub)
        for bad in ("Open_Interest", "OI_Ratio", "openInterest", "impliedVolatility"):
            self.assertNotIn(bad, pub)


class PublicSummary(unittest.TestCase):   # A224
    def test_public_frame_drops_the_vendor_values(self):
        f = tf.frame_of([{"Ticker": "QZTA", "Float_Shares": 5.0, "Call_Open_Interest": 7.0, "Bullish_Score": 50.0,
                          "Gamma_Checks_Passed": "Calls dominate; Open interest at the wall; Price moving up",
                          "Short_Checks_Passed": "Short float >= 20%; Days to cover >= 5",
                          "Latest_Catalyst": "Next earnings report 2026-12-15"},
                         {"Ticker": "QZTB", "Gamma_Checks_Passed": "", "Short_Checks_Passed": "Rising short interest",
                          "Latest_Catalyst": "Firm A: up Hold -> Buy"}])
        p = ta.summary_public_frame(f)
        self.assertEqual(p.cols, ["Ticker", "Bullish_Score", "Gamma_Checks_Passed", "Short_Checks_Passed",
                                  "Latest_Catalyst"])
        self.assertEqual(p.rows[0]["Gamma_Checks_Passed"], "Calls dominate; Price moving up")
        self.assertEqual(p.rows[0]["Short_Checks_Passed"], "")
        self.assertEqual(p.rows[0]["Latest_Catalyst"], "Next earnings report 2026-12-15")
        self.assertEqual(p.rows[1]["Short_Checks_Passed"], "Rising short interest")
        self.assertEqual(p.rows[1]["Latest_Catalyst"], "")
        for c in ta.summary_vendor_columns():
            self.assertNotIn(c, p.cols)
        self.assertEqual(len(ta.summary_vendor_columns()), 9)


class RunPieces(unittest.TestCase):
    def test_tam_date_moves_with_a_whole_run(self):   # A437
        d = scratch("a437")
        put(d + "/all_stocks/osa_tam_last_update.txt", "1797646390\n")
        r = ti.TamRunReport()
        r.tickers = 10
        self.assertEqual(ti.stamp_tam_update(d, r, True, 1798013102), "")   # nothing written: the old date stands
        r.written = 9
        self.assertEqual(ti.stamp_tam_update(d, r, False, 1798013102), "")   # --symbols
        self.assertEqual(text_of(d + "/all_stocks/osa_tam_last_update.txt"), "1797646390\n")
        self.assertEqual(ti.stamp_tam_update(d, r, True, 1798013102), "all_stocks/osa_tam_last_update.txt")
        self.assertEqual(text_of(d + "/all_stocks/osa_tam_last_update.txt"), "1798013102\n")
        r.written = 4
        self.assertEqual(ti.stamp_tam_update(d, r, True, 1798013200), "")   # under half of the tickers

    def test_ooa_data_root_default(self):   # A215
        self.assertEqual(ti.ooa_data_root("/given", "/env", "/h"), "/given")
        self.assertEqual(ti.ooa_data_root("", "/env", "/h"), "/env")
        self.assertEqual(ti.ooa_data_root("", "", "/h"), "/h/ooa_data")
        self.assertEqual(ti.ooa_data_root("", "", ""), "")

    def test_report_tickers_add_the_cards(self):   # A218
        root = scratch("tam_cards")
        put(root + "/profiles/a/watchlists/l.txt", "QZAA\n")
        put(root + "/screeners/tam/reports/tam_plans.json", json.dumps({"active": {"QZCC": {}, "QZAA": {}}}))
        log = []
        t = ti.report_tickers(root, "", "", [root + "/none.csv"], log)
        self.assertEqual(t[0], "QZAA")
        self.assertIn("tam cards: %d more tickers" % (len(t) - 1), log)
        self.assertIn("fam cards: 0 more tickers", log)


if __name__ == "__main__":
    unittest.main()

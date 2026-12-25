# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The twin's own data feed (python/osa/data/feeds, docs/own_data_feed.md). No real network, ever: every live run here goes
through a fake sender installed with feeds.transport.install(), which answers from the synthetic fixtures' recorded
answers (the market, news and calendar fixtures) by the real URL the live transport built.

  - each gate's refusal, by name, in the gate module and in every command that takes --live (nothing is sent);
  - a key never appears in a log line, a printed report, an error or a written file;
  - the pacing floor per host and the 429 rest (probe_sec * 2^(n-1), at most probe_cap_sec, or a longer Retry-After);
  - no broker host and no path outside the table (the asset list of the trading host is refused by name);
  - live output equals replay output byte for byte on the same answers: market quotes, bars, screener and
    fundamentals, news (a supplement and the chain) and the calendar."""
import contextlib
import io
import json
import os
import shutil
import stat
import unittest
import urllib.parse
from unittest import mock

from osa.core import json_io
from osa.data import provider_chain as pc
from osa.data.feeds import endpoints as ep
from osa.data.feeds import gates
from osa.data.feeds import keys as K
from osa.data.feeds import transport as T
from osa.data.market import cli as market_cli
from osa.data.market import sources as msrc
from osa.data.market.fetch import RecordedFetcher
from osa.data.news import cli as news_cli
from osa.data.news import service as S
from osa.data.news.source import Fetcher, Request, Response, url_encode
from osa.data.news.sources import make_source
from osa.data.news.store import Store
from osa.data.newscal.cli import answer_key, calendar_main
from tests.scen import REPO, scratch

SYN = os.path.join(REPO, "tests", "fixtures", "market_synth")
CHAIN = os.path.join(REPO, "tests", "fixtures", "market_chain_synth")
NEWS = os.path.join(REPO, "tests", "fixtures", "news", "replay_2026-12-11")
CAL = os.path.join(REPO, "tests", "fixtures", "news_calendar_2026-11")

# invented test values, each one also a marker that must never show up in a log, an output or an error
FAKE = {("market/alpaca", "key_id"): "fk-mkt-id-0001", ("market/alpaca", "secret_key"): "fk-mkt-sec-0002",
        ("market/finviz", "auth_token"): "fk-tbl-tok-0003", ("market/sec_edgar", "user_agent"): "fk-ua-0004 test",
        ("news/alpaca", "id"): "fk-news-id-0005", ("news/alpaca", "secret"): "fk-news-sec-0006",
        ("news/finnhub", "token"): "fk-fh-tok-0007", ("news/finviz", "token"): "fk-nf-tok-0008",
        ("news/sec", "user_agent"): "fk-ua-0009 test", ("news/fred", "api_key"): "fk-fred-0010",
        ("lists/alpaca", "key_id"): "fk-lst-id-0011", ("lists/alpaca", "secret"): "fk-lst-sec-0012"}
KEY_ENV = {K.env_name(r, f): v for (r, f), v in FAKE.items()}


def owner(prod_root, who):
    json_io.atomic_write(prod_root + "/etc/feeds_owner.json", json.dumps({"schema": "feeds_owner/1", "owner": who}) + "\n")


def tree(root, skip=()):
    out = {}
    for base, dirs, names in os.walk(root):
        dirs.sort()
        for n in sorted(names):
            p = os.path.join(base, n)
            rel = os.path.relpath(p, root)
            if any(rel.startswith(s) for s in skip) or n.endswith(".lock"):
                continue
            with open(p, "rb") as fh:
                out[rel] = fh.read()
    return out


def remask(url):
    """a real URL back to the twin's form: each fake key value -> its {key:<field>} placeholder"""
    for (_r, f), v in FAKE.items():
        url = url.replace("=" + url_encode(v), "={key:" + f + "}")
    return url


class Fake:
    """the fake sender: answer(url, headers) -> (status, body bytes, headers); every call is kept"""

    def __init__(self, answer=None):
        self.answer = answer or (lambda url, h: (200, b"{}", {}))
        self.sent = []

    def send(self, url, headers, timeout):
        self.sent.append((url, list(headers)))
        return self.answer(url, headers)


class Clock:
    def __init__(self, t=1796742000.0):
        self.t = t
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def clocked(*t):
    """one fake clock and its own sleep: a sleep must move the clock the waits read (the shared rate limiter waits
    until its slot by that clock)"""
    c = Clock(*t)
    return c, c.sleep


def market_answers(recorded_dir):
    """the fake sender of a market fixture: the real URL mapped back to the recorded index (tag:path?query)"""
    rec = RecordedFetcher()
    ok, why = rec.load(recorded_dir)
    assert ok, why
    by_base = {e.base: e.name for e in ep.TABLE.values()}

    def answer(url, headers):
        u = urllib.parse.urlsplit(url)
        name = by_base.get(u.scheme + "://" + u.netloc)
        key = remask(name + ":" + u.path + ("?" + u.query if u.query else ""))
        a = rec.answers.get(key)
        if a is None:
            raise T.TransportError("no recorded answer")
        return a[0], a[1].encode("utf-8", "surrogateescape"), {}
    return answer


class BySymbols(Fetcher):
    """the replay side of the news check: a recorded answer by its source and symbols (the fixture's records carry no
    label), the same records the live side's fake sender serves"""

    def __init__(self, recs):
        self.recs = recs

    def get(self, r):
        for x in self.recs:
            if x.source == r.source and x.symbols == list(r.symbols):
                return Response(x.status, x.body, x.error)
        return Response(0, "", "no recorded answer")


class Env(unittest.TestCase):
    """a scratch data folder, the reference roots and home elsewhere, the fake keys in the environment"""
    keys = True

    def setUp(self):
        self.w = scratch("feeds_" + self.id().split(".")[-1])
        self.prod_root = self.w + "/prod_root"
        os.makedirs(self.prod_root + "/etc")
        os.makedirs(self.w + "/osa_data")
        os.makedirs(self.w + "/hm")
        env = {"OSA_PUBLIC_DATA": self.prod_root, "OSA_PUBLIC_OSA_DATA": self.w + "/osa_data", "HOME": self.w + "/hm"}
        if self.keys:
            env.update(KEY_ENV)
        self.patch = mock.patch.dict(os.environ, env)
        self.patch.start()
        for k in list(os.environ):
            if k == K.FILE_ENV or (k.startswith(K.ENV_PREFIX) and k not in env):
                del os.environ[k]

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.w, ignore_errors=True)

    def assertNoKey(self, *texts):
        for t in texts:
            if isinstance(t, bytes):
                t = t.decode("utf-8", "replace")
            for v in FAKE.values():
                self.assertNotIn(v, t)
                self.assertNotIn(url_encode(v), t)

    def assertNoKeyInTree(self, root):
        for rel, body in tree(root).items():
            for v in FAKE.values():
                self.assertNotIn(v.encode(), body, rel)
                self.assertNotIn(url_encode(v).encode(), body, rel)


# ---------------------------------------------------------------- the gates
class Gates(Env):
    def test_gate_1_feeds_owner(self):
        c = gates.check(self.prod_root, True)
        self.assertEqual((c.ok, c.gate), (False, 1))
        self.assertIn("gate 1 (feeds owner)", c.message())
        for who in ("old_osa", "osa"):    # the engine's values: never the twin
            owner(self.prod_root, who)
            c = gates.check(self.prod_root, True)
            self.assertEqual(c.gate, 1, who)
            self.assertIn("names " + who, c.why)
        json_io.atomic_write(self.prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "OSA_PUBLIC"}')
        self.assertEqual(gates.check(self.prod_root, True).gate, 1)
        owner(self.prod_root, "osa_public")
        self.assertTrue(gates.check(self.prod_root, True).ok)
        o = pc.read_feeds_owner(self.prod_root)
        self.assertTrue(o.twin() and o.osa())

    def test_gate_2_live_flag(self):
        owner(self.prod_root, "osa_public")
        c = gates.check(self.prod_root, False)
        self.assertEqual(c.gate, 2)
        self.assertIn("gate 2 (--live)", c.message())

    def test_gate_3_keys(self):
        owner(self.prod_root, "osa_public")
        kf = self.w + "/hm/keys.json"
        with open(kf, "w") as fh:
            json.dump({"news/fred": {"api_key": "fk-file-0013"}}, fh)
        os.environ[K.FILE_ENV] = kf
        os.chmod(kf, 0o644)
        c = gates.check(self.prod_root, True)
        self.assertEqual(c.gate, 3)
        self.assertIn("mode 644", c.why)
        self.assertIn("gate 3 (keys)", c.message())
        os.chmod(kf, 0o600)
        c = gates.check(self.prod_root, True)
        self.assertTrue(c.ok, c.message())
        self.assertEqual(c.keys.get("news/fred", "api_key"), FAKE[("news/fred", "api_key")])   # the variable wins
        self.assertEqual(c.keys.get("news/none", "x"), "")
        self.assertNoKey(repr(c.keys), str(c.keys))
        del os.environ[K.env_name("news/fred", "api_key")]
        self.assertEqual(gates.check(self.prod_root, True).keys.get("news/fred", "api_key"), "fk-file-0013")
        for bad, why in ((self.prod_root + "/keys.json", "data folder"), (REPO + "/keys.json", "source tree"),
                         ("keys.json", "absolute"), (self.w + "/hm/none.json", "cannot read")):
            os.environ[K.FILE_ENV] = bad
            c = gates.check(self.prod_root, True)
            self.assertEqual(c.gate, 3, bad)
            self.assertIn(why, c.why)
        with open(kf, "w") as fh:
            fh.write('{"news/fred": {"api_key": "two\\nlines"}}')
        os.environ[K.FILE_ENV] = kf
        self.assertEqual(gates.check(self.prod_root, True).gate, 3)
        self.assertNoKey(gates.check(self.prod_root, True).why)
        del os.environ[K.FILE_ENV]
        os.environ[K.ENV_PREFIX + "X_Y"] = "a\rb"
        self.assertEqual(gates.check(self.prod_root, True).gate, 3)

    def test_gate_4_data_folder(self):
        owner(self.prod_root, "osa_public")
        c = gates.check(self.prod_root, True, [self.w + "/elsewhere"])
        self.assertEqual(c.gate, 4)
        self.assertIn("gate 4 (data folder)", c.message())
        self.assertTrue(gates.check(self.prod_root, True, [self.prod_root + "/staging/osa_data"]).ok)
        ref = self.w + "/osa_data/prod_root"
        os.makedirs(ref + "/etc")
        owner(ref, "osa_public")
        self.assertEqual(gates.check(ref, True).gate, 4)
        self.assertEqual(gates.check("", True).gate, 1)

    def test_every_live_command_refuses_by_gate_and_sends_nothing(self):
        fake = Fake()
        cmds = [
            ("market", lambda e: market_cli.main(["quotes", "--live", "--now", "1796742030"], io.StringIO(), e)),
            ("news poll", lambda e: news_cli.poll_main(["--source", "google", "--live", "--now", "1796742030"], REPO,
                                                       io.StringIO(), e)),
            ("news chain", lambda e: news_cli.poll_main(["--chain", "--live", "--now", "1796742030"], REPO,
                                                        io.StringIO(), e)),
            ("calendar", lambda e: calendar_main(["fetch", "--live", "--now", "2026-11-12T20:00:00Z"], io.StringIO(), e)),
            ("lists", lambda e: __import__("osa.data.lists.cli", fromlist=["x"]).lists_main(
                ["build", "etf", "--live", "--now", "1796742030"], REPO, io.StringIO(), e)),
        ]
        with T.install(fake, *clocked()):
            for who, want in (("", 1), ("old_osa", 1), ("osa", 1), ("osa_public", 2)):
                if who:
                    owner(self.prod_root, who)
                for name, run in cmds:
                    if want == 2:
                        continue    # these commands always pass --live; gate 2 is checked through the module above
                    e = io.StringIO()
                    with contextlib.redirect_stderr(io.StringIO()):
                        rc = run(e)
                    self.assertEqual(rc, 2, name + ": " + e.getvalue())
                    self.assertIn("gate 1 (feeds owner)", e.getvalue(), name)
            owner(self.prod_root, "osa_public")
            rc = market_cli.main(["quotes", "--now", "1796742030"], io.StringIO(), io.StringIO())
            self.assertEqual(rc, 2)
            e = io.StringIO()
            self.assertEqual(news_cli.poll_main(["--source", "google", "--now", "1796742030"], REPO, io.StringIO(), e), 2)
            self.assertIn("gate 2 (--live)", e.getvalue())
            e = io.StringIO()
            self.assertEqual(market_cli.main(["quotes", "--live", "--out", self.w + "/out"], io.StringIO(), e), 2)
            self.assertIn("gate 4 (data folder)", e.getvalue())
            e = io.StringIO()
            self.assertEqual(calendar_main(["fetch", "--live", "--out", self.w + "/cal"], io.StringIO(), e), 2)
            self.assertFalse(os.path.exists(self.w + "/cal"))
        self.assertEqual(fake.sent, [])

    def test_usage(self):
        self.assertEqual(news_cli.poll_main(["--source", "email", "--live"], REPO, io.StringIO(), io.StringIO()), 64)
        self.assertEqual(news_cli.poll_main(["--source", "nosuch", "--live"], REPO, io.StringIO(), io.StringIO()), 64)
        self.assertEqual(news_cli.poll_main(["--live"], REPO, io.StringIO(), io.StringIO()), 64)
        self.assertEqual(news_cli.poll_main(["--chain", "--source", "google", "--live"], REPO, io.StringIO(),
                                            io.StringIO()), 64)
        self.assertEqual(market_cli.main(["quotes", "--live", "--recorded", SYN], io.StringIO(), io.StringIO()), 64)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(calendar_main(["fetch", "--live", "--replay", CAL], io.StringIO(), io.StringIO()), 64)


# ---------------------------------------------------------------- the table
class Table(Env):
    def test_no_broker_and_only_listed_paths(self):
        with self.assertRaises(ep.Refused) as c:
            ep.fetcher_request(msrc.assets_request())
        self.assertIn("broker", str(c.exception))
        for url in ("alpaca_data:/v2/orders", "alpaca_data:/v2/stocks/bars/../../orders", "alpaca_data:/v2/positions",
                    "nosuch:/x", "yahoo_q2:/v8/finance/chart/A/B", "finviz_elite://evil/export", "bars"):
            with self.assertRaises(ep.Refused, msg=url):
                ep.market(Request(url=url))
        from osa.data.lists.sources import Request as LReq
        with self.assertRaises(ep.Refused):
            ep.lists(LReq("alpaca_assets", "alpaca_assets", "/v2/assets"))
        with self.assertRaises(ep.Refused):
            ep.calendar("api/v2/orders", [], [], "")
        owner(self.prod_root, "osa_public")
        fake = Fake()
        with T.install(fake, *clocked()):
            lv, why = gates.open_live(self.prod_root, True)
            r = T.LiveFetcher(lv).get(msrc.assets_request())
        self.assertEqual((r.status, fake.sent), (0, []))
        self.assertIn("broker", r.error)

    def test_requests_map_onto_the_engine_forms(self):
        p = ep.fetcher_request(msrc.bars_request("alpaca_sip", ["QZAA"], "1Day", 1796742000))
        self.assertTrue(ep.url_of(p).startswith(ep.TABLE["alpaca_data"].base + "/v2/stocks/bars?symbols=QZAA"))
        self.assertIn((ep.KEY_HEADER_NAMES["api-key-id"], "{key:key_id}"), p.headers)
        news = {s: make_source(s).requests(["QZAA"], 1796700000, 1796742000)[0] for s in
                ("alpaca", "finnhub", "finviz", "google", "nasdaq", "nasdaq_halts", "sec", "wires")}
        self.assertIn("&limit=50&sort=desc&include_content=false", ep.url_of(ep.news(news["alpaca"])))
        self.assertTrue(ep.url_of(ep.news(news["finnhub"])).endswith("&token={key:token}"))
        self.assertIn("?v=3&t=QZAA&auth={key:token}", ep.url_of(ep.news(news["finviz"])))
        self.assertIn("&hl=en-US&gl=US&ceid=US%3Aen", ep.url_of(ep.news(news["google"])))
        self.assertIn(("Origin", "https://www.nasdaq.com"), ep.news(news["nasdaq"]).headers)   # public-endpoint: Nasdaq (test)
        self.assertIn("?action=getcurrent&type=8-K&company=&dateb=&owner=include&start=0&count=100&output=atom",
                      ep.url_of(ep.news(news["sec"])))
        self.assertIn(("User-Agent", "{key:user_agent}"), ep.news(news["sec"]).headers)
        p = ep.calendar("api/v1/calendar/earnings", [], [("from", "2026-11-12")], "news/finnhub")
        self.assertIn(("X-Finnhub-Token", "{key:token}"), p.headers)


# ---------------------------------------------------------------- keys never shown
class NoKeyShown(Env):
    def test_a_key_is_never_logged_printed_written_or_in_an_error(self):
        owner(self.prod_root, "osa_public")
        echo = []

        def answer(url, headers):   # a provider that echoes the request (key and all) in its error and body
            echo.append(url)
            raise T.TransportError("refused " + url + " " + json.dumps(headers))
        log = []
        with T.install(Fake(answer), *clocked()):
            lv, _ = gates.open_live(self.prod_root, True, log=log.append)
            r = T.LiveFetcher(lv).get(msrc.table_request(111, "exch_nasd"))
            self.assertEqual(r.status, 0)
            self.assertNoKey(r.error, "\n".join(log))
            self.assertIn("<key>", r.error)
            self.assertTrue(any(FAKE[("market/finviz", "auth_token")] in u for u in echo))   # it was sent, only sent
        o, e = io.StringIO(), io.StringIO()
        with T.install(Fake(lambda u, h: (401, ("bad token " + u).encode(), {})), *clocked()):
            rc = market_cli.main(["info-table", "--live", "--now", "1796742030", "--out", self.prod_root + "/out"], o, e)
        self.assertIn(rc, (0, 1, 2))
        self.assertIn("feeds: GET", e.getvalue())
        self.assertNoKey(o.getvalue(), e.getvalue())
        self.assertNoKeyInTree(self.prod_root)

    def test_a_missing_key_sends_nothing_and_names_the_variable(self):
        owner(self.prod_root, "osa_public")
        del os.environ[K.env_name("market/finviz", "auth_token")]
        fake = Fake()
        with T.install(fake, *clocked()):
            lv, _ = gates.open_live(self.prod_root, True)
            r = T.LiveFetcher(lv).get(msrc.table_request(111, "exch_nasd"))
        self.assertEqual((r.status, fake.sent), (0, []))
        self.assertIn(K.env_name("market/finviz", "auth_token"), r.error)


# ---------------------------------------------------------------- pacing and the 429 rest
class Pacing(Env):
    """the feed's own per-host floor and 429 rest, for a provider with no shared rate limit: the data folder's
    etc/rate_limits.json (which wins over the repo's) lists none here, so the table exports keep the endpoint's gap"""
    def no_shared_limits(self):
        json_io.atomic_write(self.prod_root + "/etc/rate_limits.json", '{"schema": "rate_limits/1", "providers": {}}\n')

    def test_floor_between_two_requests_to_a_host(self):
        owner(self.prod_root, "osa_public")
        self.no_shared_limits()
        clock = Clock()
        with T.install(Fake(), clock, clock.sleep):
            lv, _ = gates.open_live(self.prod_root, True)
            f = T.LiveFetcher(lv)
            f.get(msrc.table_request(111, "exch_nasd"))
            f.get(msrc.table_request(111, "exch_nyse"))
            f.get(msrc.nasdaq_screener_request())        # another host: no wait
        self.assertEqual(clock.slept, [ep.TABLE["finviz_elite"].gap_sec])

    def test_429_rests_the_host_with_the_chain_backoff(self):
        owner(self.prod_root, "osa_public")
        self.no_shared_limits()
        json_io.atomic_write(self.prod_root + "/etc/providers.json",
                             json_io.read_text(REPO + "/etc/providers.json").replace('"probe_sec": 300,\n   "probe_cap_sec": 900',
                                                                                     '"probe_sec": 100,\n   "probe_cap_sec": 350', 1))
        clock = Clock()
        answers = [(429, b"slow down", {}), (429, b"", {}), (429, b"", {"retry-after": "1000"}), (200, b"ok", {}),
                   (429, b"", {})]
        fake = Fake(lambda u, h: answers.pop(0))
        with T.install(fake, clock, clock.sleep):
            lv, _ = gates.open_live(self.prod_root, True)
            self.assertEqual(lv.probe["screener"], (100, 350))
            f = T.LiveFetcher(lv)
            ask = lambda: f.get(msrc.table_request(111, "exch_nasd"))
            self.assertEqual(ask().status, 429)                 # 1st 429: rest probe_sec
            self.assertEqual(len(fake.sent), 1)
            clock.t += 99
            r = ask()
            self.assertEqual((r.status, len(fake.sent)), (429, 1))   # resting: nothing sent
            self.assertIn("resting after HTTP 429", r.error)
            clock.t += 2
            self.assertEqual(ask().status, 429)                 # 2nd in a row: 200 s
            clock.t += 199
            self.assertEqual((ask().status, len(fake.sent)), (429, 2))
            clock.t += 2
            self.assertEqual(ask().status, 429)                 # 3rd: 350 (cap), but Retry-After asks 1000
            clock.t += 999
            self.assertEqual((ask().status, len(fake.sent)), (429, 3))
            clock.t += 2
            self.assertEqual(ask().status, 200)                 # answered: the count starts over
            clock.t += 2
            self.assertEqual(ask().status, 429)
            self.assertAlmostEqual(lv.rest["finviz_elite"].until - clock.t, 100, delta=1)
        self.assertEqual(len(fake.sent), 5)

    def test_yahoo_keeps_its_gap_and_cap(self):
        owner(self.prod_root, "osa_public")
        clock = Clock()
        from osa.data.market.fetch import YahooGate

        def answer(u, h):
            return (200, b"crumbQZ", {}) if "getcrumb" in u else (200, b"{}", {})
        with T.install(Fake(answer), clock, clock.sleep):
            lv, _ = gates.open_live(self.prod_root, True)
            g = YahooGate(T.LiveFetcher(lv), sleep=lv.sleep)
            g.get(msrc.yahoo_quote_request(["QZAA"]))
        self.assertEqual(clock.slept, [2.0, 2.0])   # cookie, crumb, quote: the engine's 2 s apart


# ---------------------------------------------------------------- live == replay, byte for byte
class LiveEqualsReplay(Env):
    maxDiff = 3000

    def market_pair(self, fixture, osa_name, argv, out_name="out"):
        """(replay (rc, stdout, files), live (rc, stdout, files)) of one market run in two fresh copies of osa_prod"""
        got = []
        for mode in ("replay", "live"):
            prod_root = os.path.join(self.w, mode, osa_name)
            if not os.path.exists(prod_root):
                shutil.copytree(os.path.join(fixture, osa_name), prod_root)
            owner(prod_root, "osa_public")
            out = os.path.join(prod_root, out_name)
            os.environ["OSA_PUBLIC_DATA"] = prod_root
            a = [x.replace("{out}", out) for x in argv] + ["--out", out, "--in", os.path.join(fixture, "in")]
            o, e = io.StringIO(), io.StringIO()
            if mode == "replay":
                with contextlib.redirect_stderr(e):   # the provider chain's own log lines
                    rc = market_cli.main(a + ["--recorded", os.path.join(fixture, "recorded")], o, e)
            else:
                a = [x for x in a if x != "replay"] + ["--live"]
                with T.install(Fake(market_answers(os.path.join(fixture, "recorded"))), *clocked()), \
                        contextlib.redirect_stderr(e):
                    rc = market_cli.main(a, o, e)
                self.assertNoKey(o.getvalue(), e.getvalue())
                self.assertNoKeyInTree(prod_root)
            files = tree(out)
            files.pop("market/feed/writer.json", None)   # the writer's pid and heartbeat
            got.append((rc, o.getvalue().replace(out, "{out}"), files, e.getvalue()))
        return got

    def assertSame(self, pair, what):
        (rc1, o1, f1, e1), (rc2, o2, f2, e2) = pair
        self.assertEqual(rc1, rc2, what + ": replay stderr " + e1 + "\nlive stderr " + e2)
        self.assertEqual(o1, o2, what)
        self.assertEqual(sorted(f1), sorted(f2), what)
        for k in f1:
            self.assertTrue(f1[k] == f2[k], what + ": differs " + k)
        self.assertTrue(f1, what + ": nothing written")

    def test_market_bars_and_history(self):
        for argv in (["replay", "feed", "--now", "1796742030"],
                     ["replay", "history", "--now", "1796742030", "--model", "tam", "--start-1d", "2026-09-01",
                      "--start-60m", "12", "--symbols", "QZM1,QZM2,QZE5,QZZ9", "--out-file", "{out}/hold_tam_bars.json"],
                     ["replay", "info-table", "--now", "1796742030"]):
            self.assertSame(self.market_pair(SYN, "prod_root", argv), " ".join(argv))

    def test_market_quotes_screener_fundamentals_and_yahoo(self):
        with open(os.path.join(CHAIN, "runs.json")) as fh:
            runs = json.load(fh)
        for i in (0, 4, 5, 6, 8, 9, 10, 11, 14):
            run = runs[i]
            self.assertSame(self.market_pair(CHAIN, run["prod_root"], run["argv"], run.get("out", "out")),
                            "chain run %02d %s" % (i, " ".join(run["argv"])))

    def test_market_asset_list_is_not_fetched_live(self):
        """snapshots sip filters by the asset list: live, the list is refused by name (a broker's host) and the chain
        falls back as it would on any failed provider; the replay reads the recorded list"""
        (_rc, o1, _f, _e), (rc, o2, f, e) = self.market_pair(CHAIN, "prod_root", ["replay", "snapshots", "--now", "1796742030",
                                                                          "--feed", "sip"])
        self.assertIn("broker", o2 + e + "".join(v.decode("utf-8", "replace") for v in f.values()))

    def news_pair(self, source, rec_filter, watch, now, chain=False):
        recs, _ = S.load_recorded(NEWS)
        bodies = [r for r in recs if rec_filter(r)]
        self.assertTrue(bodies)
        got = []
        for mode in ("replay", "live"):
            prod_root = os.path.join(self.w, mode)
            os.makedirs(prod_root + "/etc", exist_ok=True)
            owner(prod_root, "osa_public")
            os.environ["OSA_PUBLIC_DATA"] = prod_root
            if chain:   # the chain asks every paid source each cycle; this pair compares finviz's answer alone
                json_io.atomic_write(prod_root + "/etc/feeds.json", json.dumps({"schema": "feeds/1", "feeds": [
                    {"stack": "news", "name": n, "enabled": False, "reason": "not in this recording", "changed": "2026-12-15"}
                    for n in ("benzinga", "alpaca")]}) + "\n")
            if mode == "replay":
                f = BySymbols(bodies)
                if chain:
                    cfg, _ = pc.load_providers_file(pc.providers_path(prod_root, REPO))
                    S.poll_chain(pc.ProviderChain(cfg.services["news"], prod_root), f, Store(prod_root), prod_root, watch, now)
                else:
                    src = make_source(source)
                    src.set_data_root(prod_root)
                    S.poll_supplement(src, f, Store(prod_root), prod_root, watch, now)
                out = ""
            else:
                def answer(url, headers):
                    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=True))
                    syms = (q.get("symbols") or q.get("symbol") or q.get("t") or "").split(",")
                    for r in bodies:
                        if r.symbols == syms and url.startswith(ep.TABLE[{"finnhub": "finnhub", "finviz": "finviz_elite",
                                                                            "alpaca": "alpaca_data"}[r.source]].base):
                            return r.status, r.body.encode("utf-8", "surrogateescape"), {}
                    raise T.TransportError("no recorded answer")
                json_io.atomic_write(prod_root + "/news/watch_input.json",
                                     json.dumps({"symbols": {s: {"tier": i} for i, s in enumerate(watch)}}))
                o, e = io.StringIO(), io.StringIO()
                with T.install(Fake(answer), *clocked(now)):
                    rc = news_cli.poll_main((["--chain"] if chain else ["--source", source]) +
                                            ["--live", "--now", str(now)], REPO, o, e)
                self.assertIn(rc, (0,), e.getvalue())
                self.assertNoKey(o.getvalue(), e.getvalue())
                self.assertNoKeyInTree(prod_root)
                os.remove(prod_root + "/news/watch_input.json")
                out = o.getvalue()
            got.append((tree(prod_root, skip=("etc/", "var/rate_limits/")), out))   # the live limiter's own state: not output
        return got

    def assertSameTree(self, a, b, what):
        self.assertEqual(sorted(a), sorted(b), what)
        for k in a:
            self.assertTrue(a[k] == b[k], what + ": differs " + k)
        self.assertTrue(any(k.startswith("news/items") for k in a), what + ": no items written")

    def test_news_supplement_finnhub(self):
        recs, _ = S.load_recorded(NEWS)
        r0 = next(r for r in recs if r.source == "finnhub" and r.status == 200)
        (a, _), (b, out) = self.news_pair("finnhub", lambda r: r.source == "finnhub", list(r0.symbols), r0.t)
        self.assertSameTree(a, b, "finnhub")
        rep = json.loads(out)
        self.assertEqual((rep["source"], rep["ok"]), ("finnhub", 1))

    def test_news_chain(self):
        recs, _ = S.load_recorded(NEWS)
        r0 = next(r for r in recs if r.source == "finviz" and r.status == 200 and len(r.symbols) > 1)
        (a, _), (b, out) = self.news_pair("", lambda r: r.source in ("finviz", "alpaca"), list(r0.symbols), r0.t,
                                          chain=True)
        self.assertSameTree(a, b, "chain")
        self.assertEqual(json.loads(out)["provider"], "finviz")

    def test_calendar(self):
        def answer(url, headers):
            u = urllib.parse.urlsplit(url)
            params = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True)]
            base = os.path.join(CAL, "answers", answer_key(u.path.lstrip("/"), params))
            if os.path.exists(base + ".status"):
                return int(json_io.read_text(base + ".status").split()[0]), b"", {}
            if not os.path.exists(base + ".body"):
                raise T.TransportError("no recorded answer")
            with open(base + ".body", "rb") as fh:
                return 200, fh.read(), {}
        runs = []
        for mode in ("replay", "live"):
            prod_root = os.path.join(self.w, mode)
            os.makedirs(prod_root + "/etc", exist_ok=True)
            owner(prod_root, "osa_public")
            os.environ["OSA_PUBLIC_DATA"] = prod_root
            out, log = prod_root + "/cal", prod_root + "/requests.log"
            os.makedirs(out + "/inputs")
            for n in os.listdir(CAL + "/inputs"):
                shutil.copy(CAL + "/inputs/" + n, out + "/inputs/" + n)
            stdout, errs = [], []
            for now in ("2026-11-12T20:00:00Z", "2026-11-13T15:00:00Z", "2026-11-20T17:00:00Z"):
                for f in ("status.json", "chain.json"):
                    p = prod_root + "/services/calendar/" + f
                    if os.path.exists(p):
                        os.remove(p)
                a = ["fetch", "--out", out, "--now", now, "--request-log", log]
                o, e = io.StringIO(), io.StringIO()
                with contextlib.redirect_stderr(io.StringIO()):
                    if mode == "replay":
                        rc = calendar_main(a + ["--replay", CAL + "/answers"], out=o, err=e)
                    else:
                        clock = Clock()
                        with T.install(Fake(answer), clock, clock.sleep):
                            rc = calendar_main(a + ["--live"], out=o, err=e)
                        self.assertIn(1, clock.slept)   # the engine's second between two sources
                stdout.append("rc=%d %s" % (rc, o.getvalue()))
                errs.append(e.getvalue())
            if mode == "live":
                self.assertNoKey("".join(stdout), "".join(errs))
                self.assertNoKeyInTree(prod_root)
            runs.append(("".join(stdout), tree(out), json_io.read_text(log),
                         json_io.read_text(prod_root + "/etc/macro_calendar.json")))
        (o1, t1, l1, m1), (o2, t2, l2, m2) = runs
        self.assertEqual(o1, o2)
        self.assertEqual(l1, l2)      # the same requests, in the same order
        self.assertEqual(m1, m2)
        self.assertEqual(sorted(t1), sorted(t2))
        for k in t1:
            self.assertTrue(t1[k] == t2[k], "differs " + k)
        self.assertGreater(len([k for k in t1 if k.endswith("calendar.jsonl")]), 10)


if __name__ == "__main__":
    unittest.main()

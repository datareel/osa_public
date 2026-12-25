# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The shared rate limiter of the rate-limited providers (python/osa/data/rate_limit.py, the twin of the engine's
osa_prod/cpp/src/data/rate_limit.cpp; the cases of osa_prod/cpp/tests/test_rate_limit.cpp). No network: the twin's
live sender (osa.data.feeds.transport.Live, its RateGate) runs on a fake sender, clock and sleep.

  - the repo's limits load; bad files are refused (both units, an unknown key, a host for a name, cap < base, ...);
  - a request's host maps to one provider (its domain label);
  - Retry-After (seconds and an HTTP date) and a body's "try again in N" are read;
  - two forked processes share the spacing;
  - a 429 in one process blocks every caller of the provider; a host with no entry passes untouched;
  - no Retry-After: backoff_base_sec doubled up to backoff_cap_sec; the body's block length is used;
  - a wait past the job's deadline (or max_wait_sec) answers "rate limited" at once, nothing sent, no wait;
  - the job deadline comes from $OSA_JOB_DEADLINE;
  - every Finviz request goes to the Elite endpoint with the Elite token;
  - a burst of 40 Finviz news requests is spaced 2 s (the repo's limits);
  - etc/sip_gather.json's Finviz keys say what the gate does;
  - the live sender is the one way out, and it consults the limits before any send."""
import calendar as _cal
import json
import os
import re
import shutil
import time
import unittest
from unittest import mock

from osa.core import json_io
from osa.data import rate_limit as rl
from osa.data.feeds import endpoints as ep
from osa.data.feeds import keys as K
from osa.data.feeds import transport as T
from osa.data.market import sources as msrc
from osa.data.news.sources import make_source

from .scen import REPO, scratch

T0 = 1796742601.0   # 2026-12-08 10:10:01 ET
FV = "fin" + "viz"  # the provider's domain label (kept out of host form in this file)
FAKE_KEYS = {("news/finviz", "token"): "fk-rl-news-0001", ("market/finviz", "auth_token"): "fk-rl-tbl-0002"}


class FakeTime:
    """a fake clock: sleep moves it; every sleep is kept"""

    def __init__(self, t=T0):
        self.t = t
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s

    def total(self):
        return sum(self.slept)


class Stub:
    """the fake sender: answer(url, n) -> (status, body bytes, headers); every request kept with the fake time"""

    def __init__(self, answer, time_=None):
        self.answer, self.time, self.sent = answer, time_, []

    def send(self, url, headers, timeout):
        self.sent.append((url, self.time.t if self.time else 0))
        return self.answer(url, len(self.sent))


def limits_json(interval, base=60, cap=900, retries=0, max_wait=900):
    return {"schema": "rate_limits/1", "providers": {FV: {"min_interval_sec": interval, "backoff_base_sec": base,
                                                          "backoff_cap_sec": cap, "retries_after_block": retries,
                                                          "max_wait_sec": max_wait}}}


def limit(interval, base=60, cap=900, retries=0, max_wait=900):
    lim, errs = rl.parse_rate_limits(limits_json(interval, base, cap, retries, max_wait))
    assert not errs, errs
    return lim.find(FV)


def news_req():
    return make_source(FV).requests(["AAPL"], int(T0) - 3600, int(T0))[0]


def table_req():
    return msrc.table_request(111, "exch_nasd")


class Gate:
    """the twin's RateGate: a Live sender on a data folder whose etc/rate_limits.json is `lim` (None: the repo's)"""

    def __init__(self, prod_root, stub, clock, lim=None, deadline=None):
        os.makedirs(prod_root + "/etc", exist_ok=True)
        if lim is not None:
            json_io.atomic_write(prod_root + "/etc/rate_limits.json", json.dumps(lim) + "\n")
        env = {"OSA_JOB_DEADLINE": "%d" % deadline} if deadline else {}
        with mock.patch.dict(os.environ, env), T.install(stub, clock, clock.sleep):
            if not deadline:
                os.environ.pop("OSA_JOB_DEADLINE", None)
            self.live = T.Live(K.Keys(FAKE_KEYS, "test"), prod_root, REPO)
        self.fetch = T.LiveFetcher(self.live)

    def get(self, r):
        return self.fetch.get(r)


class Base(unittest.TestCase):
    def setUp(self):
        self.w = scratch("rate_limit_" + self.id().split(".")[-1])

    def tearDown(self):
        shutil.rmtree(self.w, ignore_errors=True)


class Limits(Base):
    def test_repo_limits_load_and_bad_files_are_refused(self):
        lim, errs = rl.load_rate_limits_file(REPO + "/etc/rate_limits.json")
        self.assertEqual(errs, [])
        fv = lim.find(FV)
        self.assertIsNotNone(fv)
        self.assertAlmostEqual(fv.min_interval_sec, 2.0)    # the old OSA: rate_per_min 30 / finviz_sleep 2 s
        self.assertEqual(fv.backoff_base_sec, 60)
        self.assertEqual(fv.retries_after_block, 3)
        fh = lim.find("finn" + "hub")
        self.assertIsNotNone(fh)
        self.assertAlmostEqual(fh.min_interval_sec, 1.2)    # the old OSA: rate_per_min 50

        def refused(j):
            _, e = rl.parse_rate_limits(j)
            return bool(e)
        self.assertTrue(refused({"schema": "rate_limits/1", "providers": {FV: {"min_interval_sec": 2, "rate_per_min": 30}}}))
        self.assertTrue(refused({"schema": "rate_limits/1", "providers": {FV: {"spacing": 2}}}))
        self.assertTrue(refused({"schema": "rate_limits/1", "providers": {"elite." + FV + ".invalid": {"rate_per_min": 30}}}))
        self.assertTrue(refused({"schema": "rate_limits/1", "providers": {FV: {"backoff_base_sec": 600, "backoff_cap_sec": 60}}}))
        self.assertTrue(refused({"schema": "rate_limits/1", "providers": {FV: {"retries_after_block": 99}}}))
        self.assertTrue(refused({"schema": "rate_limits/2", "providers": {}}))
        self.assertTrue(refused({"schema": "rate_limits/1", "providers": {}, "api_key": "x"}))

    def test_host_names_map_to_one_provider(self):
        self.assertEqual(rl.url_host("https://elite.example.invalid/export?v=111"), "elite.example.invalid")
        self.assertEqual(rl.url_host("https://Elite.Example.Invalid:443/x"), "elite.example.invalid")
        self.assertEqual(rl.domain_label("elite." + FV + ".com"), FV)
        self.assertEqual(rl.domain_label(FV + ".com"), FV)
        self.assertEqual(rl.domain_label("finn" + "hub.io"), "finn" + "hub")
        self.assertEqual(rl.domain_label("localhost"), "")
        # the live sender's endpoint for every Finviz request maps to the one provider entry
        self.assertEqual(rl.domain_label(ep.TABLE["finviz_elite"].host()), FV)

    def test_retry_after_and_body_blocks_are_parsed(self):
        now = T0
        self.assertEqual(rl.parse_retry_after("30", now), 30)
        self.assertEqual(rl.parse_retry_after(" 120 \r", now), 120)
        self.assertEqual(rl.parse_retry_after("", now), -1)
        self.assertEqual(rl.parse_retry_after("soon", now), -1)
        http_date = lambda t: time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(t))
        self.assertEqual(rl.parse_retry_after(http_date(int(now) + 90), now), 90)
        self.assertEqual(rl.parse_retry_after(http_date(int(now) - 90), now), 0)   # already past: no wait
        self.assertEqual(rl.parse_body_block("Too many requests: blocked 60 s"), 60)
        self.assertEqual(rl.parse_body_block("<html>Rate limit exceeded. Please try again in 2 minutes.</html>"), 120)
        self.assertEqual(rl.parse_body_block("Retry after 45 seconds"), 45)
        self.assertEqual(rl.parse_body_block("<html>Too Many Requests</html>"), -1)

    def test_the_job_deadline_comes_from_the_scheduler(self):
        self.assertAlmostEqual(rl.job_deadline(15, {"OSA_JOB_DEADLINE": "1796743201"}), 1796743186.0)
        self.assertEqual(rl.job_deadline(15, {"OSA_JOB_DEADLINE": "junk"}), 0.0)
        self.assertEqual(rl.job_deadline(15, {}), 0.0)


class Shared(Base):
    def test_two_processes_share_the_spacing(self):
        d, log = self.w + "/state", self.w + "/times.txt"
        gap, per_child = 0.3, 3
        kids = []
        for k in range(2):
            pid = os.fork()
            if pid == 0:   # the real clock and sleep
                code = 0
                try:
                    L = rl.HostLimiter(d, limit(gap))
                    for _ in range(per_child):
                        ok, _why, _w = L.acquire(0)
                        if not ok:
                            code = 3
                            break
                        with open(log, "a") as fh:
                            fh.write("%d %.6f\n" % (k, time.time()))
                except BaseException:
                    code = 4
                os._exit(code)
            kids.append(pid)
        for p in kids:
            _, st = os.waitpid(p, 0)
            self.assertTrue(os.WIFEXITED(st) and os.WEXITSTATUS(st) == 0)
        with open(log) as fh:
            rows = [line.split() for line in fh]
        times = sorted(float(t) for _k, t in rows)
        self.assertEqual(len(times), 2 * per_child)
        self.assertEqual({k for k, _t in rows}, {"0", "1"})
        for a, b in zip(times, times[1:]):
            self.assertGreaterEqual(b - a, gap - 0.02)   # over both processes
        self.assertGreaterEqual(times[-1] - times[0], gap * (len(times) - 1) - 0.05)

    def test_a_429_in_one_process_blocks_every_caller(self):
        prod_root = self.w + "/prod_root"
        lim = limits_json(2.0, 60, 900, 0)
        pid = os.fork()
        if pid == 0:   # the other job: its request answers 429 with Retry-After 45 s; no retry
            code = 5
            try:
                c = FakeTime(T0)
                s = Stub(lambda u, n: (429, b"Too Many Requests", {"retry-after": "45"}), c)
                g = Gate(prod_root, s, c, lim)
                r = g.get(news_req())
                if r.status == 429 and r.rate_limited and g.live.rate_limited == 1 and len(s.sent) == 1:
                    code = 0
            except BaseException:
                code = 6
            os._exit(code)
        _, st = os.waitpid(pid, 0)
        self.assertTrue(os.WIFEXITED(st) and os.WEXITSTATUS(st) == 0, st)
        clock = FakeTime(T0)
        probe = rl.HostLimiter(rl.rate_state_dir(prod_root), limit(2.0), clock, clock.sleep)
        s = probe.state()
        self.assertAlmostEqual(s.blocked_until, T0 + 45)
        self.assertEqual((s.strikes, s.last_http), (1, 429))
        # this process: a different endpoint of the same provider waits out the block, nothing is sent during it
        mine = Stub(lambda u, n: (200, b"Ticker,Price\n", {}), clock)
        g = Gate(prod_root, mine, clock, lim)
        r = g.get(table_req())
        self.assertEqual(r.status, 200)
        self.assertEqual(len(mine.sent), 1)
        self.assertGreaterEqual(mine.sent[0][1], T0 + 45 - 1e-6)
        self.assertAlmostEqual(clock.total(), 45)
        self.assertEqual(probe.state().strikes, 0)   # an answer clears the 429 count
        # a host with no entry passes untouched (no wait, no state file)
        other = Stub(lambda u, n: (200, b"{}", {}), clock)
        g2 = Gate(prod_root, other, clock, lim)
        before = len(clock.slept)
        self.assertEqual(g2.get(msrc.nasdaq_screener_request()).status, 200)
        self.assertEqual(len(clock.slept), before)
        self.assertEqual(sorted(n for n in os.listdir(rl.rate_state_dir(prod_root)) if n.endswith(".json")), [FV + ".json"])


class Backoff(Base):
    def test_no_retry_after_means_exponential_backoff(self):
        clock = FakeTime()
        L = rl.HostLimiter(self.w + "/state", limit(2.0, 60, 150), clock, clock.sleep)
        self.assertAlmostEqual(L.record(429), T0 + 60)
        self.assertAlmostEqual(L.record(429), T0 + 120)
        self.assertAlmostEqual(L.record(429), T0 + 150)   # capped
        self.assertEqual(L.state().strikes, 3)
        # the body's own block length is used when there is no Retry-After
        u = FakeTime()
        s = Stub(lambda url, n: (429, b"Too many requests, try again in 30 seconds", {}) if n == 1 else (200, b"ok", {}), u)
        g = Gate(self.w + "/prod_root", s, u, limits_json(2.0, 60, 900, 1))
        r = g.get(news_req())
        self.assertEqual(r.status, 200)
        self.assertEqual(len(s.sent), 2)
        self.assertAlmostEqual(s.sent[1][1], T0 + 30)   # sent again right at the block's end, not before

    def test_a_wait_past_the_deadline_answers_rate_limited(self):
        prod_root = self.w + "/prod_root"
        clock = FakeTime()
        L = rl.HostLimiter(rl.rate_state_dir(prod_root), limit(2.0), clock, clock.sleep)
        L.record(429, 300)   # another job's 429: blocked 5 minutes
        s = Stub(lambda u, n: (200, b"Ticker,Price\nAAA,1\n", {}), clock)
        notes = []
        g = Gate(prod_root, s, clock, limits_json(2.0), deadline=int(T0) + 120 + 15)   # job_deadline() takes 15 s off
        g.live.log = notes.append
        r = g.get(table_req())
        self.assertTrue(r.rate_limited)
        self.assertEqual(r.status, 0)
        self.assertTrue(r.error.startswith("rate limited: " + FV + " blocked until "), r.error)
        self.assertIn("deadline", r.error)
        self.assertEqual(s.sent, [])        # nothing sent
        self.assertEqual(clock.slept, [])   # and no wait started
        self.assertEqual(g.live.rate_limited, 1)
        self.assertEqual(len([n for n in notes if "rate limited" in n]), 1)
        # max_wait_sec bounds a wait when there is no deadline
        g2 = Gate(prod_root, s, clock, limits_json(2.0, 60, 900, 0, 60))
        r2 = g2.get(news_req())
        self.assertTrue(r2.rate_limited)
        self.assertIn("max_wait_sec", r2.error)
        self.assertEqual(s.sent, [])
        # a 429 whose block ends past the deadline: the 429 is returned at once, marked rate limited, no retry
        u = FakeTime()
        s2 = Stub(lambda url, n: (429, b"", {"retry-after": "600"}), u)
        g3 = Gate(self.w + "/prod_rootb", s2, u, limits_json(2.0, 60, 900, 3), deadline=int(T0) + 120 + 15)
        r3 = g3.get(news_req())
        self.assertEqual(r3.status, 429)
        self.assertTrue(r3.rate_limited)
        self.assertEqual(len(s2.sent), 1)
        self.assertEqual(u.slept, [])


class Finviz(Base):
    def test_every_finviz_request_is_elite(self):
        # Owner rule: Finviz Elite. Every Finviz request the twin builds goes to the Elite endpoint with the Elite token
        rs = [msrc.export_request(111, "exch_nasd"), msrc.table_request(111), msrc.info_table_request(),
              msrc.profile_request(), msrc.ticker_export_request("AAPL")]
        rs += make_source(FV).requests(["AAPL", "MSFT"], int(T0) - 3600, int(T0))
        self.assertGreaterEqual(len(rs), 6)
        for r in rs:
            p = ep.fetcher_request(r)
            self.assertEqual(p.endpoint.name, "finviz_elite")
            self.assertEqual(p.endpoint.host(), "elite." + FV + ".com")
            self.assertTrue(any(k == "auth" and v.startswith("{key:") for k, v in p.params), r.label)
        # and no file of the Python code base names a Finviz host that is not Elite
        free_host = re.compile(r"(^|[^a-z.])(www\.)?" + FV + r"\.com")
        bad = []
        for base, dirs, names in os.walk(os.path.join(REPO, "python", "osa")):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for n in names:
                if n.endswith(".py"):
                    with open(os.path.join(base, n), encoding="utf-8") as fh:
                        if free_host.search(fh.read()):
                            bad.append(os.path.join(base, n))
        self.assertEqual(bad, [])

    def test_a_burst_of_40_finviz_news_requests_is_spaced(self):
        # the engine's feed test 12/15: 40 back-to-back news requests got 429s; through the repo's limits
        # (etc/rate_limits.json: 30 a minute) the burst is spaced 2 s, the first request at once
        clock = FakeTime()
        s = Stub(lambda u, n: (200, b"Title,Source,Date,Url,Category,Ticker\n", {}), clock)
        g = Gate(self.w + "/prod_root", s, clock)   # no data folder copy: the repo's limits
        syms = ["S%d" % (1000 + i) for i in range(400)]
        rs = make_source(FV).requests(syms, int(clock.t) - 3600, int(clock.t))
        self.assertEqual(len(rs), 40)
        for r in rs:
            g.get(r)
        self.assertEqual(len(s.sent), 40)
        self.assertEqual(s.sent[0][1], T0)   # the first at once
        for (_a, ta), (_b, tb) in zip(s.sent, s.sent[1:]):
            self.assertGreaterEqual(tb - ta, 2.0 - 1e-6)
        self.assertGreaterEqual(s.sent[-1][1] - s.sent[0][1], 78.0 - 1e-6)   # 39 gaps of 2 s

    def test_sip_gather_finviz_keys_match_the_gate(self):
        lim, errs = rl.load_rate_limits_file(REPO + "/etc/rate_limits.json")
        self.assertEqual(errs, [])
        fv = lim.find(FV)
        with open(REPO + "/etc/sip_gather.json") as fh:
            sg = json.load(fh)
        self.assertAlmostEqual(sg.get("finviz_sleep", -1.0), fv.min_interval_sec)
        self.assertEqual(sg.get("finviz_retries", -1), fv.retries_after_block)
        self.assertAlmostEqual(sg.get("finviz_retry_wait", -1.0), fv.backoff_base_sec)


class OneWayOut(unittest.TestCase):
    def test_every_live_send_goes_through_the_gate(self):
        """the engine's check that every CurlFetcher is wrapped in the rate gate: in the twin the one live sender is
        transport.Live (the feeds package is the only network code, test_no_market_data_feeds), and Live.send
        consults the provider's limits before it sends anything"""
        feeds = os.path.join(REPO, "python", "osa", "data", "feeds")
        senders = []
        for base, dirs, names in os.walk(os.path.join(REPO, "python", "osa")):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for n in names:
                if not n.endswith(".py"):
                    continue
                p = os.path.join(base, n)
                with open(p, encoding="utf-8") as fh:
                    if re.search(r"\.transport\.send\(", fh.read()):
                        senders.append(os.path.relpath(p, feeds))
        self.assertEqual(senders, ["transport.py"])
        import inspect
        src = inspect.getsource(T.Live.send)
        self.assertLess(src.index("self.limit_of(e)"), src.index("self.transport.send("))
        self.assertIn("_send_limited", src)


if __name__ == "__main__":
    unittest.main()

# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The feeds registry (python/osa/data/feeds_registry.py, the twin of the engine's
osa_prod/cpp/src/data/feeds_registry.cpp; etc/feeds.json, docs/data_providers.md "The feeds registry"): the cases of
osa_prod/cpp/tests/test_feeds.cpp and test_feeds_cli.sh.

  - the catalog lists every provider of the market, news and broker stacks once; every key record and readiness feed
    names catalog entries; every fetching job maps to registry providers;
  - the loader refuses unknown keys and providers and bad entries;
  - a change is picked up by mtime without a restart; a bad file keeps the last good registry;
  - set_feed refuses an unknown or ambiguous name and a disable with no reason; the whole list is written atomically;
  - a disabled provider is skipped by its chain (no fallback, no FAIL); every provider disabled is DISABLED, nothing
    fetched; the last paid provider disabled is a FAIL alerted once a day; a feed test's leftover status is HELD;
  - the probe skips a disabled feed; a disabled feed's key record is not handed out;
  - `osa feeds list | enable | disable` and `osa_services providers show`.
Fake providers only: nothing here touches the network or a real key."""
import io
import json
import os
import shutil
import unittest
from unittest import mock

from osa.calendar import market as cal
from osa.cli import osa_cli
from osa.cli import osa_services
from osa.core import json_io
from osa.data import feeds_registry as fr
from osa.data import provider_chain as pc
from osa.data.feeds import keys as K
from osa.data.news import service as S
from osa.data.news.source import DisabledFetcher
from osa.data.news.sources import make_source, source_names
from osa.data.news.store import Store
from osa.settings.settings import BROKERS

from .scen import REPO, scratch

DAY = "2026-12-15"


def fri(hh, mm):
    return cal.from_et(cal.parse_date("2026-12-11"), hh * 60 + mm)


def mon(hh, mm):
    return cal.from_et(cal.parse_date("2026-12-14"), hh * 60 + mm)


def owner(prod_root, who):
    json_io.atomic_write(prod_root + "/etc/feeds_owner.json", json.dumps({"schema": "feeds_owner/1", "owner": who}) + "\n")


def repo_providers():
    cfg, errs = pc.load_providers_file(REPO + "/etc/providers.json")
    assert cfg is not None, errs
    return cfg


def read(p):
    j, _ = json_io.read_json(p)
    return j


class Fake:
    """a fake fetch: the providers in `up` answer; every one asked is kept"""

    def __init__(self, up=()):
        self.up, self.asked = set(up), []

    def __call__(self, p):
        self.asked.append(p.name)
        ok = p.name in self.up
        return pc.Attempt(ok, "" if ok else "HTTP 503 from " + p.name)


def alerts_with(prod_root, key):
    rows, _ = json_io.read_jsonl(prod_root + "/var/alerts.jsonl")
    return [a for a in rows if key in json.dumps(a)]


def status_of(prod_root, svc):
    return read(pc.service_status_path(prod_root, svc)) or {}


class Base(unittest.TestCase):
    def setUp(self):
        self.prod_root = scratch("feeds_registry_" + self.id().split(".")[-1])
        os.makedirs(self.prod_root + "/etc")
        owner(self.prod_root, "osa_public")   # the twin owns the feeds (the engine's tests use "osa": both run the chain)
        fr._cache.clear()

    def tearDown(self):
        fr._cache.clear()
        shutil.rmtree(self.prod_root, ignore_errors=True)

    def disable(self, name, why="not used"):
        ch, err = fr.set_feed(self.prod_root, REPO, name, False, why, DAY)
        self.assertIsNotNone(ch, "set_feed %s: %s" % (name, err))
        return ch


# ---------------------------------------------------------------- the catalog and the loader
class Catalog(Base):
    def test_repo_catalog_lists_every_provider_of_the_three_stacks_once(self):
        cat, errs = fr.load_feeds(read(REPO + "/etc/feeds.json"))
        self.assertEqual(errs, [])
        have = {e.id() for e in cat}
        self.assertTrue(all(e.enabled for e in cat))   # the catalog ships everything in use
        self.assertEqual(len(have), len(cat))
        want = set()
        for name, c in repo_providers().services.items():
            want |= {fr.feed_stack_of(name) + "/" + p.name for p in c.chain}
            want |= {fr.feed_stack_of(name) + "/" + s for s in c.supplements}
        want |= {"news/" + n for n in source_names()}
        want.add("news/email")           # the mailbox source (its own job, not in a chain)
        want.add("market/webull_l2")     # the engine's Level 2 shadow read (not a chain)
        want |= {"broker/" + b for b in BROKERS if b != "virtual"}
        self.assertEqual(sorted(want - have), [], "missing from etc/feeds.json")
        self.assertEqual(sorted(have - want), [], "not a provider of any stack")
        # every key record of etc/key_map.json names its feeds, and each is in the catalog
        for rec, r in read(REPO + "/etc/key_map.json")["records"].items():
            if rec.startswith("ai/"):   # an AI backend's key (ai/alt): not a data feed
                continue
            self.assertTrue(r.get("feeds"), "key record without feeds: " + rec)
            for f in r["feeds"]:
                self.assertIn(f, have, rec)
        self.assertEqual(set(K.record_feeds(REPO)), {k for k in read(REPO + "/etc/key_map.json")["records"]
                                                     if not k.startswith("ai/")})
        # every "feed" of etc/ready.json is in the catalog
        for p in read(REPO + "/etc/ready.json")["providers"]:
            if "feed" in p:
                self.assertIn(p["feed"], have)

    def test_every_feed_job_maps_to_a_registry_provider(self):
        uses = {
            "news_chain": ["type:news"], "news_source_": ["news/<suffix>"], "news_calendar": ["type:calendar"],
            "news_facts": ["market/finviz_elite"], "news_check": ["-"], "news_hot_": ["-"],
            "lists_": ["market/alpaca_sip"], "market_feed": ["type:quotes"], "sip_quote_poller": ["type:quotes"],
            "market_history_": ["type:quotes"], "market_info_table": ["market/finviz_elite"],
            "market_screener": ["type:screener"], "market_fundamentals": ["type:fundamentals"],
            "market_fam_fundamentals": ["type:fundamentals"], "market_gainers": ["type:quotes"],
            "market_snapshots_": ["type:quotes"], "market_tam_report": ["type:quotes", "type:options", "type:fundamentals"],
            "sip_gather": ["type:screener", "type:quotes"], "sip_fast_gainers": ["-"], "feed_probe": ["*"],
            "webull_depth_shadow": ["market/webull_l2", "broker/webull"],
            # as the engine's test (osa_prod/cpp/tests/test_feeds.cpp)
            "news_sec_tickers": ["news/sec"], "news_stream": ["news/alpaca"],
            "market_hourly_bars": ["market/alpaca_sip"], "market_hv_picks": ["market/alpaca_sip"],
            "market_tech_bars": ["market/alpaca_sip"], "market_splits": ["type:quotes"],
            "market_runners": ["type:quotes"], "webull_watchlist": ["broker/webull"],
        }

        def rule_of(job):
            if job in uses:
                return uses[job], ""
            best, suffix = None, ""
            for k, v in uses.items():
                if k.endswith("_") and job.startswith(k) and (best is None or len(k) > len(best)):
                    best, suffix = k, job[len(k):]
            return (uses[best], suffix) if best else (None, "")

        have = {e["stack"] + "/" + e["name"] for e in read(REPO + "/etc/feeds.json")["feeds"]}
        jobs = read(REPO + "/etc/jobs.json")["jobs"]
        prefixes = read(REPO + "/etc/ready.json")["fetcher_job_prefixes"]
        cfg = repo_providers()
        ft = {j["name"] for j in jobs if "--live" in j["command"]}   # every job that asks a live feed
        self.assertGreater(len(ft), 10)
        names = {j["name"] for j in jobs}
        checked = 0
        for n in sorted(names):
            if not (n in ("webull_depth_shadow", "webull_watchlist") or n in ft or any(n.startswith(p) for p in prefixes)):
                continue
            r, suffix = rule_of(n)
            self.assertIsNotNone(r, "feed job with no registry mapping (add it to this test): " + n)
            checked += 1
            for fid in r:
                if fid in ("-", "*"):
                    continue
                if fid.startswith("type:"):
                    dt = fid[5:]
                    self.assertIn(dt, cfg.services)
                    c = cfg.services[dt]
                    for p in c.chain:
                        self.assertIn(fr.feed_stack_of(dt) + "/" + p.name, have)
                    for s in c.supplements:
                        self.assertIn(fr.feed_stack_of(dt) + "/" + s, have)
                    continue
                fid = fid.replace("<suffix>", suffix)
                self.assertIn(fid, have, "job %s: %s is not in etc/feeds.json" % (n, fid))
        self.assertGreater(checked, 20)

    def test_loader_refuses_unknown_keys_providers_and_bad_entries(self):
        cat, errs = fr.load_feeds(read(REPO + "/etc/feeds.json"))
        self.assertEqual(errs, [])

        def entry(stack, name):
            return {"stack": stack, "name": name, "enabled": True, "reason": "", "changed": DAY}

        def file(feeds):
            return {"schema": "feeds/1", "feeds": feeds}

        def refused(f, want):
            got, e = fr.load_feeds(f, cat)
            self.assertIsNone(got, want)
            self.assertTrue(any(want in x for x in e), "expected a refusal naming %r: %s" % (want, e))

        ok = file([entry("news", "wires")])
        ok["feeds"][0].update(enabled=False, reason="the wire pages moved")
        got, errs = fr.load_feeds(ok, cat)
        self.assertEqual(errs, [])
        self.assertEqual(len(got), 1)
        self.assertFalse(got[0].enabled)
        cp = lambda: json.loads(json.dumps(ok))
        f = cp()
        f["extra"] = 1
        refused(f, "feeds.extra: unknown key")
        f = cp()
        f["feeds"][0]["paid"] = True   # not a field of the registry (the chains say what is paid)
        refused(f, "paid: unknown key")
        f = cp()
        f["feeds"][0]["api_key"] = "x"
        refused(f, "credential keys are refused")
        refused(file([entry("crypto", "wires")]), "stack: required, market, news or broker")
        refused(file([entry("news", "no_such_feed")]), "unknown provider")
        refused(file([entry("market", "wires")]), "unknown provider")   # a news source is not a market provider
        f = cp()
        f["feeds"][0]["reason"] = ""
        refused(f, "required when disabled")
        f = cp()
        f["feeds"][0]["changed"] = "12/15/2026"
        refused(f, "changed: required, a date")
        f = cp()
        f["feeds"][0]["reason"] = "moved to news.example.com"
        refused(f, "names a host")
        refused(file([entry("news", "sec"), entry("news", "sec")]), "listed twice")
        refused({"schema": "feeds/2", "feeds": []}, "schema")
        f = cp()
        f["feeds"][0]["enabled"] = "no"
        refused(f, "enabled: required")


# ---------------------------------------------------------------- hot reload and edits
class Reload(Base):
    def test_a_change_is_picked_up_by_mtime_without_a_restart_and_a_bad_file_keeps_the_last_good(self):
        reg = fr.FeedsRegistry(self.prod_root, REPO)
        self.assertTrue(reg.refresh())
        self.assertFalse(reg.refresh())   # nothing changed: not read again
        loads = reg.loads()
        self.assertTrue(reg.is_on("news", "wires"))
        self.assertEqual(reg.error(), "")
        self.disable("news/wires", "the wire pages moved")
        self.assertTrue(reg.refresh())
        self.assertEqual(reg.loads(), loads + 1)
        on, why = reg.enabled("news", "wires")
        self.assertFalse(on)
        self.assertIn("the wire pages moved", why)
        self.assertIn("since " + DAY, why)
        self.assertTrue(reg.is_on("news", "sec"))
        # a bad hand edit: refused, the last good registry kept, the reason reported
        json_io.atomic_write(self.prod_root + "/etc/feeds.json",
                             '{"schema": "feeds/1", "feeds": [{"stack": "news", "name": "nope"}]}\n')
        self.assertTrue(reg.refresh())
        self.assertFalse(reg.is_on("news", "wires"))
        self.assertIn("refused", reg.error())
        self.assertIn("last good", reg.error())
        # fixed: read again; the process-wide registry (every stack's) follows the file too
        json_io.atomic_write(self.prod_root + "/etc/feeds.json", '{"schema": "feeds/1", "feeds": []}\n')
        self.assertTrue(reg.refresh())
        self.assertTrue(reg.is_on("news", "wires"))
        self.assertEqual(reg.error(), "")
        self.assertTrue(fr.feed_enabled(self.prod_root, "news", "wires", REPO)[0])
        self.disable("news/wires")
        self.assertFalse(fr.feed_enabled(self.prod_root, "news", "wires", REPO)[0])
        ch, err = fr.set_feed(self.prod_root, REPO, "wires", True, "", DAY)
        self.assertTrue(ch.changed and ch.after.enabled and ch.after.reason == "", err)
        self.assertTrue(fr.feed_enabled(self.prod_root, "news", "wires", REPO)[0])
        # the same edit again: nothing written
        ch, err = fr.set_feed(self.prod_root, REPO, "wires", True, "", DAY)
        self.assertFalse(ch.changed)

    def test_set_feed_refuses_unknown_ambiguous_and_no_reason(self):
        ch, why = fr.set_feed(self.prod_root, REPO, "no_such_feed", False, "x", DAY)
        self.assertIsNone(ch)
        self.assertIn("unknown provider", why)
        ch, why = fr.set_feed(self.prod_root, REPO, "alpaca", False, "x", DAY)   # news/alpaca and broker/alpaca
        self.assertIsNone(ch)
        self.assertIn("more than one stack", why)
        self.assertIn("broker/alpaca", why)
        ch, why = fr.set_feed(self.prod_root, REPO, "news/wires", False, "  ", DAY)
        self.assertIsNone(ch)
        self.assertIn("--reason", why)
        self.assertFalse(os.path.exists(self.prod_root + "/etc/feeds.json"))   # nothing written by a refusal
        ch = self.disable("news/alpaca", "plan cancelled")
        self.assertTrue(ch.changed and ch.after.stack == "news" and not ch.after.enabled)
        # the whole list is written (every catalog entry), and it loads
        j = read(self.prod_root + "/etc/feeds.json")
        self.assertEqual(len(j["feeds"]), len(read(REPO + "/etc/feeds.json")["feeds"]))
        self.assertTrue(fr.feed_enabled(self.prod_root, "broker", "alpaca", REPO)[0])   # the other stack's alpaca untouched
        for n in os.listdir(self.prod_root + "/etc"):   # atomic: no temporary file left
            self.assertNotIn(".tmp", n)


# ---------------------------------------------------------------- the chain
class Chain(Base):
    def test_a_disabled_provider_is_skipped_and_is_not_a_fallback_or_a_fail(self):
        cfg = repo_providers()
        # the news chain (poll "all"): finviz (paid primary) disabled, benzinga and alpaca (paid) answer. Not a
        # fallback and not a per-source FAIL: benzinga is the primary now and both remaining paid sources are polled.
        self.disable("news/finviz", "plan cancelled")
        chain = pc.ProviderChain(cfg.services["news"], self.prod_root)
        f = Fake({"finviz", "benzinga", "alpaca"})
        r = chain.run(fri(10, 0), f)
        self.assertTrue(r.ok)
        self.assertEqual(r.provider, "benzinga")
        self.assertNotIn("finviz", f.asked)    # never asked
        self.assertIn("alpaca", f.asked)       # every enabled paid source polled
        self.assertNotIn("nasdaq", f.asked)    # the free backup not needed
        self.assertEqual(r.level, pc.PASS)
        self.assertFalse(r.paid_disabled)
        self.assertEqual(r.event, "")
        self.assertEqual(len(r.disabled), 1)
        st = status_of(self.prod_root, "news")
        self.assertEqual(st["primary"], "benzinga")
        self.assertEqual(st["failed"], [])   # poll "all": the disabled source is not named failing
        self.assertFalse(st["on_fallback"] or st["paid_fallback"])
        self.assertEqual(st["disabled"], ["finviz"])
        self.assertEqual(pc.level_of(st), pc.PASS)
        self.assertEqual(alerts_with(self.prod_root, "provider_") + alerts_with(self.prod_root, "feeds_paid"), [])
        # usable() leaves it out too (the services that fetch in parts)
        self.assertNotIn("finviz", [p.name for p in chain.usable(fri(10, 1))])
        # a free backup disabled while the paid primary is down: the next free one is the fallback (a FAIL as before:
        # a disabled provider never hides a paid primary that is down)
        self.disable("market/nasdaq_screener")
        sc = pc.ProviderChain(cfg.services["screener"], self.prod_root)
        g = Fake({"nasdaq_screener", "yfinance_screens"})
        r = sc.run(fri(10, 0), g)
        self.assertEqual(r.provider, "yfinance_screens")
        self.assertNotIn("nasdaq_screener", g.asked)
        self.assertEqual(r.level, pc.FAIL)   # the paid primary is down: that is the FAIL, not the disabled backup
        self.assertEqual(len(alerts_with(self.prod_root, "provider_fallback:screener")), 1)
        # the service status counts: a DISABLED level only when every provider of a chain is disabled
        row = [x for x in pc.read_service_rows(self.prod_root) if x.service == "news"][0]
        self.assertEqual(row.level, pc.PASS)
        self.assertIn("disabled: finviz", pc.row_text(row))

    def test_a_feed_test_status_is_held_while_osa_does_not_own_the_feeds(self):
        owner(self.prod_root, "osa")   # the engine's feed test owned the feeds when the status was written
        cfg = repo_providers()
        sc = pc.ProviderChain(cfg.services["screener"], self.prod_root)
        f = Fake()   # every provider down
        self.assertEqual(sc.run(fri(16, 5), f).level, pc.FAIL)

        def row_of():
            return [x for x in pc.read_service_rows(self.prod_root) if x.service == "screener"][0]
        self.assertEqual(row_of().level, pc.FAIL)   # it owns the feeds: a FAIL
        self.assertEqual(row_of().leftover, "")
        st = status_of(self.prod_root, "screener")
        self.assertEqual(pc.feed_test_leftover(self.prod_root, "screener", st, True), "")
        # the feed test's undo: the old OSA owns the feeds (the file says so, or there is none)
        owner(self.prod_root, "old_osa")
        row = row_of()
        self.assertEqual(row.level, pc.HELD)
        self.assertEqual(row.leftover, "from the feed test at " + st.get("updated", "") + ", not current")
        self.assertIn("from the feed test at", pc.row_text(row))
        self.assertIn("HTTP 503", pc.row_text(row))
        os.remove(self.prod_root + "/etc/feeds_owner.json")
        self.assertEqual(row_of().level, pc.HELD)
        self.assertEqual([x for x in pc.read_service_rows(self.prod_root) if x.level == pc.FAIL], [])
        # a status the chain wrote while held (the old OSA owns the feeds) is no leftover: HELD as it always was
        held = pc.ProviderChain(cfg.services["screener"], self.prod_root)
        held.run(fri(16, 10), f)
        self.assertEqual(pc.feed_test_leftover(self.prod_root, "screener", status_of(self.prod_root, "screener"), False), "")
        # the feeds owned again: a fresh failing status FAILs as normal
        owner(self.prod_root, "osa")
        again = pc.ProviderChain(cfg.services["screener"], self.prod_root)
        again.run(fri(16, 30), f)
        self.assertEqual(row_of().level, pc.FAIL)
        self.assertEqual(row_of().leftover, "")

    def test_every_provider_disabled_is_disabled_not_failed_and_nothing_is_fetched(self):
        cfg = repo_providers()
        self.disable("market/alpaca_contracts", "no options data used")   # A231: the options chain's paid primary
        self.disable("market/ooa_opra", "no options data used")
        self.disable("market/yfinance_options", "no options data used")
        chain = pc.ProviderChain(cfg.services["options"], self.prod_root)
        f = Fake({"ooa_opra"})
        r = chain.run(fri(10, 0), f)
        self.assertEqual(f.asked, [])
        self.assertFalse(r.ok)
        self.assertEqual(r.level, pc.DISABLED)
        self.assertEqual(r.event, "disabled")
        st = status_of(self.prod_root, "options")
        self.assertTrue(st["all_disabled"])
        self.assertEqual(pc.level_of(st), pc.DISABLED)
        self.assertEqual(alerts_with(self.prod_root, "provider_") + alerts_with(self.prod_root, "feeds_paid"), [])
        # a news supplement (a chain of one) disabled: DISABLED, its source not polled
        self.disable("news/wires")
        src = make_source("wires")
        self.assertIsNotNone(src)
        cp = S.poll_supplement(src, DisabledFetcher(), Store(self.prod_root), self.prod_root, {}, fri(10, 0))
        self.assertEqual(cp.polls, [])   # not even asked
        self.assertEqual(cp.cycle.level, pc.DISABLED)
        self.assertEqual(pc.level_of(status_of(self.prod_root, "news_wires")), pc.DISABLED)
        levels = [x.level for x in pc.read_service_rows(self.prod_root)]
        self.assertEqual(levels.count(pc.DISABLED), 2)
        self.assertEqual(levels.count(pc.FAIL), 0)
        # the news staleness check does not watch a disabled supplement
        jobs = self.prod_root + "/etc/jobs.json"
        jj = read(REPO + "/etc/jobs.json")
        for x in jj["jobs"]:
            if x.get("name") in ("news_source_wires", "news_source_sec"):
                x["enabled"] = True
        json_io.atomic_write(jobs, json.dumps(jj))
        w = S.watched_sources(jobs, cfg.services["news"], self.prod_root)
        self.assertIn("sec", w)
        self.assertNotIn("wires", w)

    def test_the_last_paid_provider_disabled_is_a_fail_alerted_once_a_day(self):
        cfg = repo_providers()
        chain = pc.ProviderChain(cfg.services["quotes"], self.prod_root)
        f = Fake({"alpaca_sip", "yfinance"})
        self.assertEqual(chain.run(fri(10, 0), f).level, pc.PASS)
        # hot: the same chain object (a running service) sees the change on its next cycle
        self.disable("market/alpaca_sip", "plan cancelled")
        r = chain.run(fri(10, 1), f)
        self.assertTrue(r.ok)
        self.assertEqual(r.provider, "yfinance")
        self.assertTrue(r.paid_disabled)
        self.assertEqual(r.level, pc.FAIL)
        self.assertEqual(r.event, "paid_disabled")
        st = status_of(self.prod_root, "quotes")
        self.assertTrue(st["paid_disabled"])
        self.assertEqual(pc.level_of(st), pc.FAIL)
        a = alerts_with(self.prod_root, "feeds_paid_disabled:quotes")
        self.assertEqual(len(a), 1)
        self.assertEqual(a[0].get("level"), "error")
        # the same day: no second alert; the next trading day: once more
        chain.run(fri(10, 2), f)
        chain.run(fri(15, 0), f)
        self.assertEqual(len(alerts_with(self.prod_root, "feeds_paid_disabled:quotes")), 1)
        chain.run(mon(9, 0), f)
        self.assertEqual(len(alerts_with(self.prod_root, "feeds_paid_disabled:quotes")), 2)
        # paid_gaps says the same (the CLI and the readiness check use it)
        g = fr.paid_gaps(cfg, fr.feeds_now(self.prod_root, REPO))
        self.assertEqual(len(g), 1)
        self.assertTrue(g[0].chain == "quotes" and g[0].free_left)
        # the news chain: some of its three paid providers disabled is no gap; all three are
        self.disable("news/finviz")
        self.disable("news/benzinga")
        self.assertEqual(len(fr.paid_gaps(cfg, fr.feeds_now(self.prod_root, REPO))), 1)
        self.disable("news/alpaca")
        self.assertEqual(len(fr.paid_gaps(cfg, fr.feeds_now(self.prod_root, REPO))), 2)
        # the brokers: the last account disabled
        for b in BROKERS:
            if b != "virtual":
                self.disable("broker/" + b, "no broker yet")
        self.assertTrue(any(x.stack == "broker" for x in fr.paid_gaps(cfg, fr.feeds_now(self.prod_root, REPO))))
        # enabled again: the chain is back on its paid primary, no FAIL
        ch, why = fr.set_feed(self.prod_root, REPO, "market/alpaca_sip", True, "", DAY)
        self.assertIsNotNone(ch, why)
        r = chain.run(mon(9, 1), f)
        self.assertEqual(r.provider, "alpaca_sip")
        self.assertEqual(r.level, pc.PASS)
        self.assertNotIn("paid_disabled", status_of(self.prod_root, "quotes"))

    def test_probe_skip_hook_names_the_disabled_feed(self):
        self.assertEqual(fr.probe_skip(self.prod_root, "news", "sec"), (False, ""))
        self.disable("news/sec", "the SEC feed moved")
        skip, why = fr.probe_skip(self.prod_root, "news", "sec")
        self.assertTrue(skip)
        self.assertTrue(why.startswith("disabled: the SEC feed moved"), why)
        self.assertFalse(fr.probe_skip(self.prod_root, "calendar", "fred")[0])
        self.disable("market/fred")
        self.assertTrue(fr.probe_skip(self.prod_root, "calendar", "fred")[0])   # the calendar is in the market stack


# ---------------------------------------------------------------- keys
class Keys(Base):
    def test_a_disabled_feeds_key_record_is_not_handed_out(self):
        env = {K.env_name("news/sec", "user_agent"): "fake-ua", K.env_name("news/finnhub", "token"): "fake-token",
               K.env_name("news/finviz", "token"): "fake-nf"}
        self.disable("news/sec", "not used")
        self.disable("news/finnhub", "news not used; the calendar still reads it")
        keys, why = K.load(env, REPO, self.prod_root)
        self.assertIsNotNone(keys, why)
        # the environment is not a way around it: the variable is set, the record still gives no key
        self.assertEqual(keys.get("news/sec", "user_agent"), "")
        off = keys.off_why("news/sec")
        self.assertIn("news/sec", off)
        self.assertIn("not used", off)
        self.assertNotIn("fake", off)   # names only
        # a record serving two feeds is handed out while one of them is in use (market/finnhub, the calendar)
        self.assertEqual(keys.get("news/finnhub", "token"), "fake-token")
        self.assertEqual(keys.get("news/finviz", "token"), "fake-nf")
        # every feed of that record disabled: not handed out either
        self.disable("market/finnhub")
        self.assertEqual(keys.get("news/finnhub", "token"), "")
        # enabled again: the same reader (the same process) hands it out
        ch, w = fr.set_feed(self.prod_root, REPO, "news/sec", True, "", DAY)
        self.assertIsNotNone(ch, w)
        self.assertEqual(keys.get("news/sec", "user_agent"), "fake-ua")


# ---------------------------------------------------------------- the command line
class Cli(Base):
    def setUp(self):
        Base.setUp(self)
        self.env = mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": self.prod_root})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        Base.tearDown(self)

    def run_cli(self, mod, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stderr", err):
            rc = mod.main(list(argv), out)
        return rc, out.getvalue(), err.getvalue()

    def osa(self, *argv):
        return self.run_cli(osa_cli, *argv)

    def audit_lines(self):
        d = self.prod_root + "/audit"
        out = []
        if os.path.isdir(d):
            for n in sorted(os.listdir(d)):
                if n.endswith(".jsonl"):
                    out += [x for x in json_io.read_jsonl(os.path.join(d, n))[0] if x.get("type") == "feed_change"]
        return out

    def test_feeds_list_enable_disable(self):
        n = len(read(REPO + "/etc/feeds.json")["feeds"])
        rc, out, _ = self.osa("feeds", "list")
        self.assertEqual(rc, 0, out)
        self.assertIn("%d providers, 0 disabled" % n, out)
        self.assertRegex(out, r"(?m)^  news/wires +enabled")
        rc, out, _ = self.osa("feeds", "list", "--json")
        j = json.loads(out)
        self.assertEqual((j["schema"], len(j["feeds"])), ("feeds_list/1", n))
        # refusals: nothing written
        self.assertEqual(self.osa("feeds", "disable", "news/wires")[0], osa_cli.USAGE_EXIT)
        self.assertEqual(self.osa("feeds", "disable", "news/wires", "--reason", "  ")[0], osa_cli.USAGE_EXIT)
        rc, _, err = self.osa("feeds", "disable", "no_such_feed", "--reason", "x")
        self.assertEqual(rc, 1)
        self.assertIn("unknown provider", err)
        rc, _, err = self.osa("feeds", "disable", "alpaca", "--reason", "x")
        self.assertEqual(rc, 1)
        self.assertIn("news/alpaca", err)
        self.assertIn("broker/alpaca", err)
        self.assertNotEqual(self.osa("feeds", "enable", "news/wires", "--reason", "x")[0], 0)   # enable takes none
        self.assertFalse(os.path.exists(self.prod_root + "/etc/feeds.json"))
        self.assertEqual(self.audit_lines(), [])
        # disable: written, audited
        rc, out, err = self.osa("feeds", "disable", "news/wires", "--reason", "the wire pages moved")
        self.assertEqual(rc, 0, err)
        self.assertIn("news/wires disabled: the wire pages moved", out)
        j = read(self.prod_root + "/etc/feeds.json")
        self.assertEqual(j["schema"], "feeds/1")
        e = [x for x in j["feeds"] if x["stack"] == "news" and x["name"] == "wires"][0]
        self.assertTrue(e["enabled"] is False and e["reason"] == "the wire pages moved" and len(e["changed"]) == 10)
        self.assertEqual(len(j["feeds"]), n)
        self.assertFalse(any("tmp" in x for x in os.listdir(self.prod_root + "/etc")))
        a = self.audit_lines()
        self.assertEqual(len(a), 1)
        line = json.dumps(a[0], separators=(",", ":"))
        self.assertIn('"provider":"wires"', line)
        self.assertIn('"reason":"the wire pages moved"', line)
        self.assertIn('"actor":"owner-manual"', line)
        rc, out, _ = self.osa("feeds", "list")
        self.assertRegex(out, r"(?m)^  news/wires +DISABLED  the wire pages moved")
        # the same again: nothing changed, no second audit line
        rc, out, _ = self.osa("feeds", "disable", "news/wires", "--reason", "the wire pages moved")
        self.assertIn("nothing changed", out)
        self.assertEqual(len(self.audit_lines()), 1)
        # the last paid provider of a chain: the CLI warns, the FAIL alert is raised, list exits 1
        rc, _, err = self.osa("feeds", "disable", "market/alpaca_sip", "--reason", "plan cancelled")
        self.assertEqual(rc, 0)
        self.assertIn("WARNING: quotes: every paid provider is disabled (alpaca_sip)", err)
        a = alerts_with(self.prod_root, "feeds_paid_disabled:quotes")
        self.assertEqual(len(a), 1)
        self.assertEqual(a[0]["level"], "error")
        rc, out, _ = self.osa("feeds", "list")
        self.assertEqual(rc, 1)
        self.assertRegex(out, r"(?m)^FAIL: quotes: every paid provider is disabled")
        # one of the paid news providers: no warning
        rc, _, err = self.osa("feeds", "disable", "news/finviz", "--reason", "plan cancelled")
        self.assertEqual((rc, err), (0, ""))
        # the data program shows it
        rc, out, _ = self.run_cli(osa_services, "providers", "show")
        self.assertEqual(rc, 0)
        self.assertIn("alpaca_sip(paid) DISABLED", out)
        self.assertIn("wires DISABLED", out)
        self.assertEqual(self.osa("feeds", "disable", "broker/schwab", "--reason", "no account")[0], 0)
        # enable: back, audited, the gap gone
        rc, out, _ = self.osa("feeds", "enable", "market/alpaca_sip")
        self.assertIn("market/alpaca_sip enabled", out)
        self.assertEqual(self.osa("feeds", "enable", "broker/schwab")[0], 0)
        self.assertEqual(self.osa("feeds", "list")[0], 0)
        self.assertEqual(len(self.audit_lines()), 6)
        rc, out, _ = self.osa("audit", "verify")
        self.assertTrue(out.startswith("OK"), out)
        # a hand-edited bad file: refused with the reason, nothing more written over it
        with open(self.prod_root + "/etc/feeds.json", "w") as fh:
            fh.write('{"schema": "feeds/1", "feeds": [{"stack": "news", "name": "nope"}]}\n')
        rc, out, _ = self.osa("feeds", "list")
        self.assertEqual(rc, 1)
        self.assertRegex(out, r"WARNING: .*refused")
        rc, _, err = self.osa("feeds", "disable", "news/sec", "--reason", "x")
        self.assertEqual(rc, 1)
        self.assertIn("fix it first", err)


if __name__ == "__main__":
    unittest.main()

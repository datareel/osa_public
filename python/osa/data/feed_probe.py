# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""feed_probe: the daily feed probe, `osa_services providers check --probe --answers DIR`; the twin of the engine's
osa_prod/cpp/src/data/probe/feed_probe.cpp (docs/data_providers.md "The feed probe", docs/readiness.md check 16).

The engine makes ONE small read-only live call per feed. The twin makes none: it reads SAVED ANSWERS, one file per
feed in DIR (<feed>.json: {"answered": true|false, "http": N, "latency_ms": N, "reason": "...", "requests": N,
"skip": false}), and judges them exactly as the engine judges its live answers. Without --answers the command
refuses (exit 64): the twin never asks a provider here.

The plan (plan_probes): one probe per feed, each feed once even when it is in several chains: every provider of
every chain in etc/providers.json and the supplements, every registered news source, the e-mail source and the
Level 2 depth read. A feed disabled in etc/feeds.json is SKIP "disabled: <reason>", never asked; a chain's service
line starts at its first enabled provider (all disabled: DISABLED; every paid one disabled: FAIL). A feed with no
probe (or no saved answer) is a WARN row, never silently left out.

Levels: PASS (answered), WARN (a free backup or supplement failed, a slow answer, no probe / no saved answer), FAIL
(a paid feed failed, or a chain's only provider failed), SKIP (not run, with the reason). Each chain also gets a
service line: a paid primary that failed is a FAIL even when a backup answered. Exit 1 on any FAIL.

Guard (one poller per provider): the run is judged only when the feeds owner is osa_prod (or the twin's own feed) and the
job feed_probe is enabled; otherwise every row is SKIP and the file says held. Files:
$OSA_PUBLIC_DATA/var/ready/feed_probe_<day>.json (schema feed_probe/1); a FAIL raises the alert feed_probe:<day>
(error) on the one alert path."""
import json
import os
import re

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import feeds_registry
from osa.data import provider_chain as pc
from osa.manager.alerts import AlertLog

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"
DEPTH_FEED = "level2_depth"
EMAIL_FEED = "email"
SLOW_MS = 15000
_FEED_NAME = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


def _market_kind(service, p_name, p_paid):
    from osa.data.market import sources as msrc
    if p_name == "yfinance":
        return "chart"
    if p_name in msrc.bar_source_names():
        return "bars"
    return {"finviz_elite": "table_export", "yfinance_screens": "screen", "yfinance_options": "option_chain",
            "nasdaq_screener": "screener", "sec_edgar": "ticker_table", "nasdaq_splits": "split_calendar"}.get(
        p_name, "shared_files" if service == "options" and p_paid else "none")


class ProbeRow:
    def __init__(self, feed, title, role, paid, sole, kind):
        self.feed, self.title, self.role, self.paid, self.sole, self.kind = feed, title, role, paid, sole, kind
        self.covers = []
        self.status = SKIP
        self.latency_ms = -1
        self.http = 0
        self.requests = 0
        self.answered = False
        self.reason = ""

    def to_json(self):
        return {"feed": self.feed, "title": self.title, "status": self.status, "latency_ms": self.latency_ms,
                "http": self.http, "reason": self.reason, "paid": self.paid, "role": self.role, "probe": self.kind,
                "requests": self.requests, "covers": list(self.covers)}


def plan_probes(cfg, news_sources, email=True, depth=True):
    rows, at = [], {}

    def add(feed, title, cover, role, paid, sole, kind):
        if feed in at:
            r = rows[at[feed]]
            if cover:
                r.covers.append(cover)
            r.paid = r.paid or paid
            r.sole = r.sole or sole
            return
        r = ProbeRow(feed, title, role, paid, sole, kind)
        if cover:
            r.covers.append(cover)
        at[feed] = len(rows)
        rows.append(r)

    news_set = set(news_sources)
    for svc in pc.service_names():
        c = cfg.services.get(svc)
        if c is None:
            continue
        for i, p in enumerate(c.chain):
            role = ("paid " if p.paid else "free ") + ("primary" if i == 0 else "backup")
            sole = len(c.chain) == 1
            if svc == "news":
                add(p.name, p.title, svc + ":" + p.name, role, p.paid, sole, "news" if p.name in news_set else "none")
            elif svc == "calendar":
                add("calendar_" + p.name, p.title, svc + ":" + p.name, role, p.paid, sole, "calendar")
            else:
                add(p.name, p.title, svc + ":" + p.name, role, p.paid, sole, _market_kind(svc, p.name, p.paid))
        for s in c.supplements:
            if svc == "news":
                add(s, s, svc + ":" + s, "supplement", False, False, "news" if s in news_set else "none")
            elif svc == "calendar":
                add("calendar_" + s, s, svc + ":" + s, "supplement", False, False, "calendar")
            else:
                add(s, s, svc + ":" + s, "supplement", False, False, _market_kind(svc, s, False))
    for s in news_sources:   # every other registered news source (one that is in no chain yet)
        add(s, s, "", "source", False, False, "news")
    if email:
        add(EMAIL_FEED, "E-mail alerts (IMAP)", "", "source", False, False, "imap")
    if depth:
        add(DEPTH_FEED, "Level 2 depth read (the broker's read-only market-data key)", "", "paid (broker)", True,
            False, "depth")
    return rows


def _registry_skip(r, prod_data):
    """(True, why) when the feed is disabled in etc/feeds.json (every entry it stands for)"""
    ids = [tuple(c.split(":", 1)) for c in r.covers if ":" in c]
    if not ids:
        if r.kind == "news":
            ids = [("news", r.feed)]
        elif r.kind == "imap":
            ids = [("news", "email")]
        elif r.kind == "depth":
            on, w = feeds_registry.feed_enabled(prod_data, "broker", "webull")   # no-feeds-ok: registry id, no host
            if not on:
                return True, "disabled: the broker account (" + w + ")"
            ids = [("market", "webull_l2")]   # no-feeds-ok: registry id (etc/feeds.json), no host
    if not ids:
        return False, ""
    first = ""
    for svc, name in ids:
        skip, w = feeds_registry.probe_skip(prod_data, svc, name)
        if not skip:
            return False, ""
        first = first or w
    return True, first


def _int(v, d):
    return v if isinstance(v, int) and not isinstance(v, bool) else d


def load_answer(answers_dir, feed):
    """the saved answer of one feed, or None (no file / not an object)"""
    if not _FEED_NAME.match(feed):
        return None
    j, _ = json_io.read_json(os.path.join(answers_dir, feed + ".json"))
    return j if isinstance(j, dict) else None


def run_probes(cfg, plan, prod_data, now, answers_dir, held="", symbol="SPY", slow_ms=SLOW_MS, run_label=""):
    """Judge the plan from the saved answers; the result (schema feed_probe/1). Writes nothing."""
    et = cal.to_et(now)
    day = cal.iso(et.date)
    run = run_label or "%02d%02d" % (et.minute // 60, et.minute % 60)
    for r in plan:
        if held:
            r.status, r.reason = SKIP, "held (no provider called; the reason is in held_reason)"
            continue
        skip, off = _registry_skip(r, prod_data)
        if skip:
            r.status, r.reason = SKIP, off
            continue
        a = load_answer(answers_dir, r.feed) if answers_dir else None
        if a is None:
            r.status, r.reason = WARN, "no saved answer for this feed (the twin asks no provider)"
            continue
        x_skip = a.get("skip") is True
        answered = a.get("answered") is True
        requests = _int(a.get("requests"), 1)
        r.latency_ms = -1 if (x_skip or requests == 0) and not answered else _int(a.get("latency_ms"), 0)
        r.http = _int(a.get("http"), 0)
        r.answered = answered
        r.requests = requests
        r.reason = str(a.get("reason", ""))[:300]
        if x_skip:
            r.status = SKIP
        elif r.kind == "none":
            r.status = WARN
        elif answered:
            r.status = WARN if r.latency_ms > slow_ms else PASS
        else:
            r.status = FAIL if (r.paid or r.sole) else WARN
        if answered and r.status == WARN:
            r.reason += "; slow (%d ms, over %d)" % (r.latency_ms, slow_ms)
        if not answered and not x_skip and r.kind != "none":
            r.reason = ("paid feed failed: " if r.paid else "the chain's only provider failed: " if r.sole
                        else "backup failed: ") + r.reason
    by_cover = {}
    for r in plan:
        for c in r.covers:
            by_cover[c] = r
    services, svc_fail = {}, 0
    for svc in pc.service_names():
        c = cfg.services.get(svc)
        if c is None or not c.chain:
            continue

        def ok(name):
            x = by_cover.get(svc + ":" + name)
            return x is not None and x.answered

        on, off_names = [], []
        any_paid = paid_on = False
        for p in c.chain:
            any_paid = any_paid or p.paid
            if feeds_registry.probe_skip(prod_data, svc, p.name)[0]:
                off_names.append(p.name)
            else:
                on.append(p)
                paid_on = paid_on or p.paid
        if not on:
            services[svc] = {"primary": "", "paid": False, "level": "DISABLED" if not held else "HELD",
                             "answered_by": "", "reason": held or "every provider is disabled in etc/feeds.json",
                             "disabled": off_names}
            continue
        pri = on[0]
        level = reason = by = ""
        if held:
            level, reason = "HELD", held
        elif any_paid and not paid_on:
            level = "FAIL"
            reason = ("every paid provider is disabled in etc/feeds.json; " +
                      ("answered only through the free " + pri.name if ok(pri.name)
                       else "the free " + pri.name + " failed"))
            if ok(pri.name):
                by = pri.name
        elif ok(pri.name):
            level, reason, by = "PASS", "the primary " + pri.name + " answered", pri.name
        else:
            by = next((p.name for p in on[1:] if ok(p.name)), "")
            if pri.paid:
                level = "FAIL"
                reason = ("the paid primary " + pri.name + " failed; " +
                          ("answered only through its backup " + by if by else "nothing answered"))
            else:
                level = "WARN" if by else "FAIL"
                reason = "the primary " + pri.name + " failed; " + ("answered through " + by if by else "nothing answered")
        if level == "FAIL":
            svc_fail += 1
        services[svc] = {"primary": pri.name, "paid": pri.paid, "level": level, "answered_by": by, "reason": reason}
        if off_names:
            services[svc]["disabled"] = off_names
    n = {PASS: 0, WARN: 0, FAIL: 0, SKIP: 0}
    for r in plan:
        n[r.status] += 1
    verdict = "HELD" if held else "FAIL" if (n[FAIL] or svc_fail) else "WARN" if n[WARN] else "PASS"
    return {"schema": "feed_probe/1", "day": day, "run": run, "time": cal.et_iso(now), "ts": now, "held": bool(held),
            "held_reason": held, "symbol": symbol, "verdict": verdict,
            "counts": {"pass": n[PASS], "warn": n[WARN], "fail": n[FAIL], "skip": n[SKIP], "service_fail": svc_fail},
            "services": services, "rows": [r.to_json() for r in plan], "answers": "saved (the twin asks no provider)"}


def render_probe_text(run):
    out = ["feed probe " + str(run.get("time", "")) +
           (" (held: " + str(run.get("held_reason", "")) + ")" if run.get("held") else "")]
    for r in run.get("rows", []):
        ms = r.get("latency_ms", -1)
        out.append("  %-4s %-22s %7s  %s" % (r.get("status", ""), r.get("feed", ""), "-" if ms < 0 else "%dms" % ms,
                                             r.get("reason", "")))
    sv = run.get("services", {})
    for k in sorted(sv):
        out.append("  chain %s: %s (%s)" % (k, sv[k].get("level", ""), sv[k].get("reason", "")))
    c = run.get("counts", {})
    out.append("probe: %d PASS, %d WARN, %d FAIL, %d SKIP; verdict %s" % (
        c.get("pass", 0), c.get("warn", 0), c.get("fail", 0), c.get("skip", 0), run.get("verdict", "")))
    return "\n".join(out) + "\n"


def probe_path(prod_data, day):
    return os.path.join(prod_data, "var", "ready", "feed_probe_" + day + ".json")


def write_probe(prod_data, run):
    """(ok, why): the file, and on a FAIL the alert feed_probe:<day> (error) on the one alert path"""
    day = run.get("day", "")
    ok, why = json_io.atomic_write(probe_path(prod_data, day), json.dumps(run, indent=1, sort_keys=True) + "\n")
    if not ok:
        return False, why
    if run.get("verdict") == "FAIL":
        fails = [r.get("feed", "") + " (" + str(r.get("reason", ""))[:80] + ")" for r in run.get("rows", [])
                 if r.get("status") == "FAIL"]
        text = ", ".join(fails)
        sv = run.get("services", {})
        for k in sorted(sv):
            if sv[k].get("level") == "FAIL" and sv[k].get("primary", "") not in text:
                fails.append("chain " + k + " (" + sv[k].get("reason", "") + ")")
        hm = run.get("run", "0000")
        AlertLog(os.path.join(prod_data, "var", "alerts.jsonl")).raise_(
            "feed_probe:" + day, "error", "feed probe " + hm[:2] + ":" + hm[2:] + " FAIL: " + ", ".join(fails),
            run.get("ts", 0))
    return True, ""


def probe_main(argv, prod_data, repo, out, err):
    """osa_services providers check --probe --answers DIR [--symbol S] [--now UTC_SECONDS]"""
    if not prod_data:
        err.write("osa_services providers check --probe: $OSA_PUBLIC_DATA is not set\n")
        return 2
    import time
    answers, symbol, now = "", "SPY", int(time.time())
    i = 0
    usage = ("usage: osa_services providers check --probe --answers DIR [--symbol S] [--now UTC_SECONDS]\n"
             "  (the twin probes saved answers only: one <feed>.json per feed in DIR; it asks no provider)\n")
    while i < len(argv):
        a = argv[i]
        if a == "--probe":
            pass
        elif a in ("--answers", "--symbol", "--now") and i + 1 < len(argv):
            i += 1
            v = argv[i]
            if a == "--answers":
                answers = v
            elif a == "--symbol":
                symbol = v
            else:
                if not v.isdigit():
                    err.write(usage)
                    return 64
                now = int(v)
        else:
            err.write(usage)
            return 64
        i += 1
    if not answers:
        err.write("osa_services providers check --probe: the twin asks no provider; give --answers DIR (saved answers)\n")
        return 64
    if not os.path.isdir(answers):
        err.write("osa_services providers check --probe: --answers " + answers + " is not a folder\n")
        return 2
    path = pc.providers_path(prod_data, repo)
    cfg, errs = pc.load_providers_file(path)
    if cfg is None:
        err.write(path + " refused:\n" + "".join("  %s\n" % e for e in errs))
        return 2
    held = ""
    owner = pc.read_feeds_owner(prod_data)
    if not owner.osa():
        held = pc.FEEDS_HELD
    else:
        from osa.manager.scheduler import load_jobs
        jp = os.path.join(prod_data, "etc", "jobs.json")
        if not os.path.exists(jp):
            jp = os.path.join(repo, "etc", "jobs.json")
        jj, _ = json_io.read_json(jp)
        jobs, jerrs = load_jobs(jj) if jj is not None else ([], ["unreadable"])
        if jerrs or not any(s.name == "feed_probe" and s.enabled for s in jobs):
            held = "the job feed_probe is not enabled"
    if held:
        err.write("feed probe held: " + held + " (every row SKIP)\n")
    from osa.data.news.sources import source_names
    run = run_probes(cfg, plan_probes(cfg, source_names()), prod_data, now, answers, held, symbol)
    out.write(render_probe_text(run))
    ok, why = write_probe(prod_data, run)
    if not ok:
        err.write("cannot write " + probe_path(prod_data, run["day"]) + ": " + why + "\n")
        return 2
    out.write("file: " + probe_path(prod_data, run["day"]) + "\n")
    return 1 if run["verdict"] == "FAIL" else 0

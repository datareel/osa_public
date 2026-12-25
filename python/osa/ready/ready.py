# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""ready: `osa ready`, the daily readiness check (docs/readiness.md). Run by the manager's job premarket_ready at
03:30 and 09:00 ET on trading days (shipped disabled), or by hand. Each check gives one or more rows PASS / WARN /
FAIL / SKIP with a one-line reason:
   1 cores         every core.json through the manager's own loader (CoreHost, no file written)
   2 regime        today's market regime (read, not kept)
   3 inputs        the stock project's bars cache, each day core's plan rows for today's Session_Day, its news
                   store, the options project's feed, every data service status file
                   ($OSA_PUBLIC_DATA/services/<s>/status.json, schema service_status/1) and osa_prod's news/status.json
   4 ai_login      SKIP: the twin calls no AI model (the engine checks its AI client's login here)
   5 scorecard     yesterday's daily report written; no core had every entry refused
   6 memory        the trade memory store (the JSON Lines file readable)
   7 disk          free space on the data root
   8 manager       the manager's lock held, its status fresh, etc/jobs.json valid
   9 replication   SKIP "replication off": the twin has no backup node
  10 live          the twin is virtual only: SKIP, or a WARN naming a core.json that asks for paper / live
  11 keys          SKIP: the twin reads no keys (no provider, broker or ssh key is looked up)
  12 feeds_owner   $OSA_PUBLIC_DATA/etc/feeds_owner.json (feeds_owner/1; missing = old_osa): PASS when old_osa owns the
                   feeds and no osa_prod fetcher job is enabled; FAIL when one is (that would duplicate the feeds)
  13 site          the /stocks files of the site export ($OSA_PUBLIC_DATA/website/staging/ocacore/): missing, not valid or
                   older than site_max_age_min in the export's hours = WARN, never a FAIL (A190: a site file is an
                   output); before the site_export job is enabled the stock project's own osa_cores.json is read
                   for comparison
  14 site_pages    SKIP: no network in the twin
  15 audit_anchor  the daily anchoring of the audit seals (etc/audit_anchor.json): off = SKIP; never a FAIL
  16 feed_probe    today's feed probe file (osa_services providers check --probe: var/ready/feed_probe_<day>.json):
                   PASS when it exists, ran after feed_probe_after (03:30 ET) and has 0 FAIL (WARN rows: WARN);
                   missing, held, too early or with a FAIL is a FAIL from feed_probe_due (03:40 ET) on, a WARN
                   before. SKIP while the engine does not own the feeds or on a non-trading day. The file only.
  17 feeds         the feeds registry (etc/feeds.json): the disabled providers and their reasons; WARN when the data
                   folder's copy is refused; FAIL (feeds_paid:<chain>) when a chain's every paid provider is
                   disabled while a free one runs, or every broker account is disabled while a paper / live core
                   needs one. A row of a provider no longer used is DISABLED.
A row names its scope when it is made (A202, no default): "system", "prod" (the production core), "dev:<core>" or
"site". A284 (owner 12/23: readiness is only to say what is wrong): no row blocks any core; a FAIL shows on the run
and raises one alert (ready_fail:<day>). Nothing here makes a network call, starts a process, or reads a key."""
import fcntl
import os
import re
import time

from osa.audit import anchor as audit_anchor
from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import jvalue
from osa.cores.core_host import CoreHost
from osa.cores.trade_memory import load_memory_backend
from osa.data import feeds_registry
from osa.data import provider_chain as _pc
from osa.data.provider_chain import FEEDS_HELD, feed_test_leftover
from osa.data.provider_chain import read_feeds_owner as _chain_feeds_owner
from osa.export.site_export import site_export_files, site_export_valid
from osa.manager.alerts import AlertLog
from osa.manager.health import count_refusals, load_health, HealthSettings
from osa.manager.scheduler import load_jobs
from osa.report.regime_guard import read_regime, regime_matches
from osa.settings.settings import is_hold_model, load_core_file
from osa.store.market_source import parse_plan_csv, plan_csv_path
from osa.store.record_store import open_record_store

GROUPS = ("news", "data", "alerts", "ai", "broker")   # broker: the engine's broker key rows (the twin has no broker)
_NAME = re.compile(r"^[a-z0-9_]{1,40}$")
_FEED_ID = re.compile(r"^(market|news|broker)/[a-z][a-z0-9_]{0,31}$")
_TOP_KEYS = ("schema", "description", "disk_fail_gb", "disk_warn_gb", "bars_max_age_min", "news_max_age_min",
             "ooa_max_age_min", "ooa_from", "ooa_to", "site_max_age_min", "site_from", "site_to",
             "feed_probe_after", "feed_probe_due", "fetcher_job_prefixes", "services", "providers") + (
    # the C++ engine's keys (one etc/ready.json for both code bases): accepted and ignored here; the twin has no
    # key, probe, broker, AI login, ssh or site page checks (those rows SKIP)
    "live_probes", "broker_probes", "first_broker", "ai_timeout_sec", "ssh_keys", "site_pages")
# a provider's keys; the last eight are the engine's (key rows, logs, status files, probes): accepted and ignored here
_PROVIDER_KEYS = ("name", "title", "group", "paid", "job", "backup", "note", "feed",
                  "keys", "logs", "status_file", "probe", "log_tag", "broker", "mode", "quota_tight")


# ---------------------------------------------------------------- config

class ServiceHours:
    def __init__(self, interval_sec=300, from_=4 * 60, to=20 * 60):
        self.interval_sec = interval_sec   # stale after 3 x
        self.from_ = from_                 # its hours (ET minutes, trading days); staleness only inside them
        self.to = to
        # A229: a nightly service (its job runs once on trading days at nightly_at, ET minutes; -1 = none) is judged
        # by that run: stale when its status was not written since the last trading day's run that is due
        # (nightly_at + grace_min before now), at any hour and over weekends and holidays
        self.nightly_at = -1
        self.grace_min = 60
        # A230: alert only: a FAIL of this service (its status row, its chain and feeds in the feed probe) is shown
        # as a WARN; the chain itself still alerts (provider_down:<service>)
        self.alert_only = False


class Provider:
    def __init__(self):
        self.name = ""
        self.title = ""
        self.group = "news"
        self.paid = False
        self.job = ""          # the osa_prod job that uses it ("" = none yet)
        self.backup = []       # providers that back it up
        self.note = ""
        self.feed = ""         # its entry in etc/feeds.json ("news/<name>", "market/<name>")


class ReadyConfig:
    def __init__(self):
        self.disk_fail_gb = 10.0
        self.disk_warn_gb = 25.0
        self.bars_max_age_min = 20
        self.news_max_age_min = 60
        self.ooa_max_age_min = 30
        self.ooa_from = 9 * 60 + 30
        self.ooa_to = 16 * 60 + 15
        self.site_max_age_min = 45
        self.site_from = 4 * 60
        self.site_to = 20 * 60 + 15
        self.feed_probe_after = 3 * 60 + 30   # check 16: a probe run before this ET minute is not today's
        self.feed_probe_due = 3 * 60 + 40     # check 16: from this ET minute a missing or failed probe is a FAIL
        self.fetcher_job_prefixes = ["news_source_"]
        self.services = {}
        self.providers = []


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _only_keys(j, keys, where, errs):
    if not isinstance(j, dict):
        errs.append(where + ": not an object")
        return False
    ok = True
    for k in j:
        if k not in keys:
            errs.append(where + ': unknown key "' + k + '"')
            ok = False
    return ok


def _num_in(j, k, cur, lo, hi, errs, whole=False):
    if k not in j:
        return cur
    v = j[k]
    if not _is_num(v):
        errs.append(k + ": a number")
        return cur
    if v < lo or v > hi:
        errs.append(k + ": out of range")
        return cur
    return int(v) if whole else float(v)


def _hhmm_in(j, k, cur, errs):
    if k not in j:
        return cur
    m = cal.parse_hhmm(j[k]) if isinstance(j[k], str) else None
    if m is None or m < 0:
        errs.append(k + ': "HH:MM"')
        return cur
    return m


def _str_list(j, k, where, errs):
    if k not in j:
        return []
    v = j[k]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        errs.append(where + "." + k + ": a list of strings")
        return []
    return list(v)


def load_ready_config(j):
    """(ReadyConfig, []) or (None, errs). Unknown keys and wrong kinds are refused. The engine's key, probe, broker,
    AI login, ssh and site page entries (the same file serves the C++ engine) are accepted and ignored."""
    errs = []
    if not _only_keys(j, _TOP_KEYS, "ready.json", errs):
        return None, errs
    c = ReadyConfig()
    if j.get("schema", "") != "ready_config/1":
        errs.append('ready.json: schema must be "ready_config/1"')
    c.disk_fail_gb = _num_in(j, "disk_fail_gb", c.disk_fail_gb, 0, 100000, errs)
    c.disk_warn_gb = _num_in(j, "disk_warn_gb", c.disk_warn_gb, 0, 100000, errs)
    c.bars_max_age_min = _num_in(j, "bars_max_age_min", c.bars_max_age_min, 1, 1440, errs, True)
    c.news_max_age_min = _num_in(j, "news_max_age_min", c.news_max_age_min, 1, 1440, errs, True)
    c.ooa_max_age_min = _num_in(j, "ooa_max_age_min", c.ooa_max_age_min, 1, 1440, errs, True)
    c.site_max_age_min = _num_in(j, "site_max_age_min", c.site_max_age_min, 1, 1440, errs, True)
    c.site_from = _hhmm_in(j, "site_from", c.site_from, errs)
    c.site_to = _hhmm_in(j, "site_to", c.site_to, errs)
    c.ooa_from = _hhmm_in(j, "ooa_from", c.ooa_from, errs)
    c.ooa_to = _hhmm_in(j, "ooa_to", c.ooa_to, errs)
    c.feed_probe_after = _hhmm_in(j, "feed_probe_after", c.feed_probe_after, errs)
    c.feed_probe_due = _hhmm_in(j, "feed_probe_due", c.feed_probe_due, errs)
    if c.feed_probe_due < c.feed_probe_after:
        errs.append("feed_probe_due is before feed_probe_after")
    if c.disk_warn_gb < c.disk_fail_gb:
        errs.append("disk_warn_gb is under disk_fail_gb")
    if "fetcher_job_prefixes" in j:
        c.fetcher_job_prefixes = _str_list(j, "fetcher_job_prefixes", "ready.json", errs)
    if "services" in j:
        if not isinstance(j["services"], dict):
            errs.append("services: an object")
        else:
            for k, v in j["services"].items():
                w = "services." + k
                if not _NAME.match(k):
                    errs.append(w + ": a name of a-z 0-9 _")
                if not _only_keys(v, ("interval_sec", "from", "to", "nightly_at", "grace_min", "alert_only",
                                      "description"), w, errs):
                    continue
                h = ServiceHours()
                h.interval_sec = _num_in(v, "interval_sec", h.interval_sec, 5, 86400, errs, True)
                h.from_ = _hhmm_in(v, "from", h.from_, errs)
                h.to = _hhmm_in(v, "to", h.to, errs)
                h.nightly_at = _hhmm_in(v, "nightly_at", h.nightly_at, errs)
                h.grace_min = _num_in(v, "grace_min", h.grace_min, 0, 720, errs, True)
                if "alert_only" in v:
                    if not isinstance(v["alert_only"], bool):
                        errs.append(w + ".alert_only: true or false")
                    else:
                        h.alert_only = v["alert_only"]
                c.services[k] = h
    names = set()
    if "providers" in j:
        if not isinstance(j["providers"], list):
            errs.append("providers: a list")
        else:
            for p in j["providers"]:
                w = "providers[" + (p.get("name", "?") if isinstance(p, dict) and isinstance(p.get("name"), str)
                                    else "?") + "]"
                if not _only_keys(p, _PROVIDER_KEYS, w, errs):
                    continue
                x = Provider()
                x.name = p.get("name", "") if isinstance(p.get("name"), str) else ""
                if not _NAME.match(x.name) or x.name in names:
                    errs.append(w + ": a unique name of a-z 0-9 _")
                names.add(x.name)
                for k in ("title", "group", "job", "note"):
                    if k in p and not isinstance(p[k], str):
                        errs.append(w + "." + k + ": a string")
                x.title = p.get("title", x.name) if isinstance(p.get("title"), str) else x.name
                x.group = p.get("group", "news") if isinstance(p.get("group"), str) else "news"
                if x.group not in GROUPS:
                    errs.append(w + ": group " + "|".join(GROUPS))
                if "paid" in p and not isinstance(p["paid"], bool):
                    errs.append(w + ".paid: true or false")
                x.paid = p.get("paid") is True
                x.job = p.get("job", "") if isinstance(p.get("job"), str) else ""
                x.note = p.get("note", "") if isinstance(p.get("note"), str) else ""
                x.backup = _str_list(p, "backup", w, errs)
                if "feed" in p:   # its entry in etc/feeds.json
                    if not isinstance(p["feed"], str) or not _FEED_ID.match(p["feed"]):
                        errs.append(w + ".feed: market|news|broker/<provider> (etc/feeds.json)")
                    else:
                        x.feed = p["feed"]
                c.providers.append(x)
    for p in c.providers:
        for b in p.backup:
            if b not in names:
                errs.append("providers[" + p.name + '].backup: no provider "' + b + '"')
    if errs:
        return None, errs
    return c, []


def ready_config_path(prod_data, repo):
    own = os.path.join(prod_data, "etc", "ready.json")
    if os.path.exists(own):
        return own
    return os.path.join(repo, "etc", "ready.json")


def valid_ready_scope(scope):
    """A202: system | prod | site | dev:<core>"""
    return isinstance(scope, str) and (scope in ("system", "prod", "site") or (scope.startswith("dev:") and len(scope) > 4))


class ReadyRow:
    """A202: a row names its scope when it is made; there is no default."""

    def __init__(self, scope, check=0, id_="", name="", status="", reason=""):
        if not valid_ready_scope(scope):
            raise ValueError("a readiness row needs a scope (system | prod | site | dev:<core>): " + repr(scope))
        self.check = check
        self.id = id_
        self.name = name
        self.status = status   # PASS | WARN | FAIL | SKIP | DISABLED
        self.reason = reason
        self.scope = scope     # system | prod | dev:<core> | site
        self.facts = None      # A497: the facts a row's level came from (None: not written)

    def blocks(self):
        return False   # A284: no row blocks; a FAIL is a line of the run and an alert (write_ready)

    def to_json(self):
        j = {"check": self.check, "id": self.id, "name": self.name, "status": self.status, "reason": self.reason,
             "scope": self.scope, "blocks": self.blocks()}
        if self.facts is not None:
            j["facts"] = self.facts
        return j


# ---------------------------------------------------------------- small helpers

def read_feeds_owner(prod_data):
    """(owner, why): "old_osa" (default, also for a missing or bad file), "osa" or "osa_public" (the twin's own feed);
    why names a bad file. The one
    reader of the flag is the provider chain's."""
    o = _chain_feeds_owner(prod_data)
    return o.owner, (o.error + ": read as old_osa" if o.error else "")


def _mtime(p):
    try:
        return int(os.stat(p).st_mtime)
    except OSError:
        return -1


def age_text(sec):
    if sec < 0:
        return "?"
    if sec < 120:
        return "%d s" % sec
    if sec < 7200:
        return "%d min" % (sec // 60)
    if sec < 172800:
        return "%d h" % (sec // 3600)
    return "%d days" % (sec // 86400)


_TAG_RX = re.compile(r'^"source":"([^"]+)"$')


def _string_values(j, out):   # the texts only: a count such as "items":401 is not an HTTP 401
    if isinstance(j, str):
        out.append(j + "\n")
    elif isinstance(j, dict):
        for v in j.values():
            _string_values(v, out)
    elif isinstance(j, list):
        for v in j:
            _string_values(v, out)


def _source_parts(j, name, out):
    if isinstance(j, dict):
        if isinstance(j.get("source"), str) and j["source"] == name:
            _string_values(j, out)
            return
        for v in j.values():
            _source_parts(v, name, out)
    elif isinstance(j, list):
        for v in j:
            if isinstance(v, str):
                if len(v) > len(name) and v.startswith(name) and v[len(name)] == ":":
                    out.append(v + "\n")
            else:
                _source_parts(v, name, out)


def source_part_of_line(line, tag):
    """A228: the part of a shared JSON log line that one source wrote: the text values of every object whose "source"
    is the tag's name, and every array string that starts with "<name>:" (the news chain's "tried" list). None when
    the tag is not "source":"<name>" or the line is not a JSON object (the whole line then counts, as before)."""
    m = _TAG_RX.match(tag)
    if not m:
        return None
    if not line.lstrip(" \t").startswith("{"):
        return None
    try:
        import json
        j = json.loads(line)
    except ValueError:
        return None
    if not isinstance(j, dict):
        return None
    out = []
    _source_parts(j, m.group(1), out)
    return "".join(out)


def scan_lines(files, day, rx, tag=""):
    """(count, example): lines of `files` that match `rx` (case ignored). A file whose name has the day in it counts
    every line, any other only the lines that carry the day; example: the first matching line (cut to 120). tag: only
    lines for one source; a tag "source":"<name>" on a JSON line matches `rx` against that source's own part only
    (source_part_of_line, A228), so another source's 401 is not counted."""
    try:
        r = re.compile(rx, re.I)
    except re.error:
        return 0, ""
    n, ex = 0, ""
    for f in files:
        text = json_io.read_text(f)
        if text is None:
            continue
        dated = day in os.path.basename(f)
        for line in text.split("\n"):
            if not dated and day not in line:
                continue
            part = source_part_of_line(line, tag) if tag else None
            if part is not None:
                if not part:
                    continue   # nothing of this source on the line
            elif tag and tag not in line:
                continue
            seen = part if part is not None else line
            if not r.search(seen):
                continue
            n += 1
            if not ex:
                ex = seen[:120]
    return n, ex


def env_names_from_block(block):
    """The variable names set (non-empty) in an environment block ("A=1\\0B=\\0" -> {A}); values are dropped."""
    out = set()
    for part in block.split("\0"):
        eq = part.find("=")
        if eq > 0 and eq + 1 < len(part):
            out.add(part[:eq])
    return out


def manager_running(prod_data, name="manager"):
    """(held, pid): the manager's lock is held (no lock file is created: a missing one = not running). A210: name
    "manager_ai": the ai group's manager, var/manager_ai.lock and var/manager_ai.pid"""
    lp = os.path.join(prod_data, "var", name + ".lock")
    try:
        fd = os.open(lp, os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return False, 0
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            held = False
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            held = True
    finally:
        os.close(fd)
    t = json_io.read_text(os.path.join(prod_data, "var", name + ".pid")) or ""
    try:
        pid = int(t.strip() or "0")
    except ValueError:
        pid = 0
    return held, pid


# ---------------------------------------------------------------- service status files

def service_status_row(service, st, now, cfg, paid, leftover=""):
    """leftover: provider_chain.feed_test_leftover() for this status (written while osa_prod owned the feeds, read while it
    does not): a WARN "from the feed test at <time>, not current", never a FAIL"""
    r = ReadyRow("system", 3, "service:" + service, "service " + service)
    if not isinstance(st, dict) or st.get("schema", "") != "service_status/1":
        r.status, r.reason = "FAIL", "status file is not service_status/1"
        return r
    h = cfg.services.get(service) or ServiceHours()
    interval = h.interval_sec
    if _is_num(st.get("interval_sec")):
        interval = max(5, int(st["interval_sec"]))
    prov, prim = jvalue(st, "provider", ""), jvalue(st, "primary", "")
    up = cal.parse_time(st["updated"]) if isinstance(st.get("updated"), str) else None
    age = now - up if up is not None else -1
    et = cal.to_et(now)
    in_hours = cal.is_trading_day(et.date) and h.from_ <= et.minute < h.to
    lim = 3 * interval
    # A229: a nightly service: the start of the last trading day's run that is due by now (0 = none, or not nightly)
    nightly_due = 0
    if h.nightly_at >= 0:
        z = cal.days_from_civil(et.date)
        for i in range(15):
            d = cal.civil_from_days(z - i)
            if not cal.is_trading_day(d):
                continue
            start = cal.from_et(d, h.nightly_at)
            if start + 60 * h.grace_min <= now:
                nightly_due = start
                break
    base = ("provider " + (prov or "?") + " (primary " + (prim or "?") + "), updated " +
            (age_text(age) + " ago" if up is not None else "unknown"))
    last_error = jvalue(st, "last_error", "")
    ok = jvalue(st, "ok", True)
    off = ", ".join(d for d in st.get("disabled", []) if isinstance(d, str)) if isinstance(st.get("disabled"), list) \
        else ""   # providers disabled in etc/feeds.json: skipped on purpose, not a fallback
    if off:
        base += "; disabled: " + off
    all_off = not ok and jvalue(st, "all_disabled", False)
    if leftover and not (all_off or (not ok and last_error == FEEDS_HELD)):
        r.status = "WARN"
        r.reason = (leftover + " (feeds owner old_osa): " + base +
                    ("; its last error: " + last_error[:100] if last_error else ""))
    elif all_off:
        r.status = "DISABLED"
        r.reason = "every provider is disabled in etc/feeds.json (" + off + "): not used"
    elif not ok and last_error == FEEDS_HELD:
        r.status, r.reason = "SKIP", "held: " + last_error + "; " + base
    elif jvalue(st, "paid_disabled", False):
        r.status = "FAIL"
        r.reason = "every PAID provider is disabled in etc/feeds.json: " + base
    elif jvalue(st, "paid_fallback", False) or (jvalue(st, "on_fallback", False) and prim in paid):
        r.status = "FAIL"
        r.reason = "PAID primary on a fallback: " + base + ("; last error: " + last_error[:100] if last_error else "")
    elif up is None or (nightly_due > 0 and up < nightly_due):
        r.status = "FAIL"
        r.reason = ("stale (not written since its nightly run of " + cal.et_iso(nightly_due) + "): " + base
                    if up is not None else "stale (no update time): " + base)
    elif nightly_due <= 0 and in_hours and age > lim:
        r.status = "FAIL"
        r.reason = "stale (older than 3 x %d s in its hours): %s" % (interval, base)
    elif not ok:
        r.status, r.reason = "FAIL", "not ok: " + base + "; last error: " + last_error[:100]
    elif jvalue(st, "on_fallback", False):
        r.status, r.reason = "WARN", "free primary on its fallback: " + base
    else:
        r.status, r.reason = "PASS", base + (" (nightly at " + cal.hhmm(h.nightly_at) + " on trading days)"
                                             if h.nightly_at >= 0 else "" if in_hours else " (outside its hours)")
    if h.alert_only and r.status == "FAIL":   # A230: shown and alerted by its chain, never blocking
        r.status = "WARN"
        r.reason = "alert only (does not block; its chain alerts provider_down:" + service + "): " + r.reason
    return r


# ---------------------------------------------------------------- the site export's files

def site_rows(staging, files, now, enforce, cfg):
    out = []
    et = cal.to_et(now)
    hours = cal.is_trading_day(et.date) and cfg.site_from <= et.minute < cfg.site_to
    # A190: a site file is an output: missing, stale or not valid is a WARN, never a FAIL
    bad = "WARN"
    tail = "" if enforce else " (before the switch: /stocks still comes from old_osa)"
    for f in files:
        r = ReadyRow("site", 13, "site:" + f, "site " + f)   # the website is an output (A150)
        p = os.path.join(staging, f)
        m = _mtime(p)
        why = ""
        valid = True
        if m >= 0 and f.endswith(".json"):
            j, why = json_io.read_json(p)
            if j is None:
                valid = False
            elif f == "osa_cores.json":
                valid, why = site_export_valid(j)
        if m < 0:
            r.status, r.reason = bad, "missing in the staging folder" + tail
        elif not valid:
            r.status, r.reason = bad, "not valid: " + (why or "")[:120] + tail
        elif hours and now - m > cfg.site_max_age_min * 60:
            r.status = bad
            r.reason = "stale: written %s ago (limit %d min in the export's hours)%s" % (
                age_text(now - m), cfg.site_max_age_min, tail)
        else:
            r.status = "PASS"
            r.reason = "written " + age_text(now - m) + " ago" + ("" if hours else " (outside the export's hours)")
        out.append(r)
    return out


# ---------------------------------------------------------------- the run

class ReadyOptions:
    def __init__(self, prod_data="", osa_data="", ooa_data="", repo="", now=0, only=None, proc_root="/proc"):
        self.prod_data = prod_data
        self.osa_data = osa_data
        self.ooa_data = ooa_data
        self.repo = repo
        self.now = now
        self.only = set(only or ())   # check ids (empty: all)
        self.proc_root = proc_root     # kept for the engine's options; the twin reads no environment


class _Ctx:
    def __init__(self, o):
        self.o = o
        self.cfg = ReadyConfig()
        self.day = ""
        self.yday = ""
        self.et = None
        self.prod = ""
        self.rows = []
        self.job_enabled = {}
        self.jobs_ok = False
        self.jobs_why = ""
        self.owner = "old_osa"

    def want(self, id_):
        return not self.o.only or id_ in self.o.only

    def add(self, check, id_, name, status, reason, scope):   # A202: every row names its scope (no default)
        self.rows.append(ReadyRow(scope, check, id_, name, status, reason))

    def scope_of(self, core):
        return "prod" if core == self.prod else "dev:" + core


class _CoreInfo:
    def __init__(self):
        self.name = ""
        self.good = False
        self.refused = ""
        self.cfg = None
        self.run_mode = "virtual"   # as core.json says it (the host refuses paper / live)


def _load_cores(prod_data):
    host = CoreHost(prod_data, False)   # a look only: nothing written
    host.begin_cycle(0, "ready")
    prod = host.production()
    v = []
    for name in sorted(host.cores()):
        st = host.cores()[name]
        x = _CoreInfo()
        x.name = name
        x.good = st.good and not st.refused
        x.refused = st.refused
        x.cfg = st.cfg if st.good else None
        j, _ = json_io.read_json(os.path.join(prod_data, "cores", name, "core.json"))
        if isinstance(j, dict) and isinstance(j.get("run_mode"), str):
            x.run_mode = j["run_mode"]
        v.append(x)
    return v, prod


def _prev_trading_day(d):
    z = cal.days_from_civil(d)
    for i in range(1, 15):
        p = cal.civil_from_days(z - i)
        if cal.is_trading_day(p):
            return cal.iso(p)
    return ""


def _check_cores(c, cores):   # 1
    good = 0
    for x in cores:
        if x.good:
            good += 1
            continue
        c.add(1, "core:" + x.name, "core " + x.name, "FAIL",
              "core.json refused by the loader: " + (x.refused[:160] if x.refused else "no good config") +
              (" (keeps its last good config)" if x.cfg is not None else ""), c.scope_of(x.name))
    if not c.prod:
        c.add(1, "cores", "cores", "WARN", "cores/registry.json names no production core", "system")
    elif not any(x.name == c.prod for x in cores):
        c.add(1, "cores", "cores", "FAIL", "the production core " + c.prod + " has no core folder", "system")
    if not cores:
        c.add(1, "cores", "cores", "FAIL", "no core under " + c.o.prod_data + "/cores", "system")
    else:
        c.add(1, "cores", "cores", "PASS" if good == len(cores) else "WARN",
              "%d of %d core.json files load (production %s)" % (good, len(cores), c.prod or "none"), "system")


def _check_regime(c, cores):   # 2
    r = read_regime(c.o.osa_data, c.o.prod_data, c.day)
    if r.label == "unknown":
        c.add(2, "regime", "regime", "WARN", "today's regime is unknown (" + r.why + "): no guard holds entries for it", "system")
        return
    extra = ""
    for x in cores:
        if x.name == c.prod and x.good:
            ok, why = regime_matches(x.cfg, r)
            if not ok:
                extra = "; PROD regime guard will hold new entries: " + why
    c.add(2, "regime", "regime", "PASS", r.label + " for " + c.day + " (" + r.why + ")" + extra, "system")


def _check_inputs(c, cores):   # 3
    now = c.o.now
    trading = cal.is_trading_day(c.et.date)
    # the bars cache
    base = os.path.join(c.o.osa_data, "var/osa_sip/cache/bars1m")
    today = os.path.join(base, c.day)
    newest, files = -1, 0
    try:
        names = os.listdir(today)
    except OSError:
        names = []
    for n in names:
        files += 1
        newest = max(newest, _mtime(os.path.join(today, n)))
    session = trading and 4 * 60 + 10 <= c.et.minute < 20 * 60
    if files > 0:
        age = now - newest
        if session and age > c.cfg.bars_max_age_min * 60:
            c.add(3, "bars", "bars cache", "FAIL",
                  "old_osa's 1-minute bars for %s are stale: newest %s old (%d symbols; limit %d min)" % (
                      c.day, age_text(age), files, c.cfg.bars_max_age_min), "system")
        else:
            c.add(3, "bars", "bars cache", "PASS", "%d symbols for %s, newest %s old" % (files, c.day, age_text(age)), "system")
    else:
        y = c.yday
        yhave = bool(y) and os.path.isdir(os.path.join(base, y))
        if session:
            c.add(3, "bars", "bars cache", "WARN",
                  "no bars for " + c.day + " yet in old_osa's cache (" + ("last day " + y if yhave else "no recent day") +
                  "); a missing input is reported, not a refusal", "system")
        else:
            c.add(3, "bars", "bars cache", "PASS" if yhave else "WARN",
                  "before the session: last day " + y + " is there" if yhave
                  else "no bars folder for " + y + " (the previous trading day)", "system")
    # the plans for today's Session_Day, per enabled day core
    for x in cores:
        if not x.good or not x.cfg.enabled or is_hold_model(x.cfg.model) or x.cfg.model == "edge_rules":
            continue
        root = os.path.join(c.o.osa_data, "cores", x.cfg.osa_core) if x.cfg.osa_core else c.o.osa_data
        sh = x.cfg.trade.plan_side == "short"
        csv = plan_csv_path(root, sh)
        text = json_io.read_text(csv)
        if text is None:
            c.add(3, "plans:" + x.name, "plans " + x.name, "WARN",
                  "no plan file " + csv + " (reported; a missing input is not a refusal)", c.scope_of(x.name))
            continue
        n_today = n_other = 0
        for p in parse_plan_csv(text, now):
            if p.session_day == c.day:
                n_today += 1
            else:
                n_other += 1
        where = ("osa core " + x.cfg.osa_core if x.cfg.osa_core else "production root") + (" short list" if sh else "")
        if n_today:
            c.add(3, "plans:" + x.name, "plans " + x.name, "PASS",
                  "%d rows for Session_Day %s (%s, file %s old)" % (n_today, c.day, where, age_text(now - _mtime(csv))),
                  c.scope_of(x.name))
        else:
            c.add(3, "plans:" + x.name, "plans " + x.name, "WARN",
                  "no row for Session_Day %s (%d rows for other days; %s)" % (c.day, n_other, where), c.scope_of(x.name))
    # the stock project's news store
    m = _mtime(os.path.join(c.o.osa_data, "db/news/store", c.day, "news.jsonl"))
    if m < 0:
        m = _mtime(os.path.join(c.o.osa_data, "db/news/store/last_write"))
    if m < 0:
        c.add(3, "news", "news (old_osa)", "WARN", "no news store for " + c.day + " in old_osa's data", "system")
    elif now - m > c.cfg.news_max_age_min * 60:
        c.add(3, "news", "news (old_osa)", "WARN", "old_osa's news store last written %s ago (limit %d min)" % (
            age_text(now - m), c.cfg.news_max_age_min), "system")
    else:
        c.add(3, "news", "news (old_osa)", "PASS", "old_osa's news store written " + age_text(now - m) + " ago", "system")
    # the options project's feed
    f = os.path.join(c.o.ooa_data, "feed/options/latest.json")
    m = _mtime(f)
    j, _ = json_io.read_json(f)
    hours = trading and c.cfg.ooa_from <= c.et.minute < c.cfg.ooa_to
    if m < 0 or not isinstance(j, dict):
        c.add(3, "ooa_feed", "OOA feed", "WARN", "no readable OOA options feed (" + f + ")", "system")
    elif hours and now - m > c.cfg.ooa_max_age_min * 60:
        c.add(3, "ooa_feed", "OOA feed", "WARN", "OOA options feed %s old in OOA's hours (day %s)" % (
            age_text(now - m), jvalue(j, "day", "?")), "system")
    else:
        c.add(3, "ooa_feed", "OOA feed", "PASS", "day %s, written %s ago%s" % (
            jvalue(j, "day", "?"), age_text(now - m), "" if hours else " (OOA polls in market hours)"), "system")
    # the data services' status files
    paid = {p.name for p in c.cfg.providers if p.paid}
    n = 0
    sdir = os.path.join(c.o.prod_data, "services")
    try:
        snames = sorted(os.listdir(sdir))
    except OSError:
        snames = []
    for s in snames:
        sf = os.path.join(sdir, s, "status.json")
        if not os.path.isdir(os.path.join(sdir, s)) or not os.path.exists(sf):
            continue
        st, _ = json_io.read_json(sf)
        c.rows.append(service_status_row(s, st, now, c.cfg, paid,
                                         feed_test_leftover(c.o.prod_data, s, st, c.owner == "osa")))
        n += 1
    v2own = c.owner == "osa"
    if n == 0:
        c.add(3, "services", "service status files", "WARN" if v2own else "SKIP",
              "no services/<service>/status.json yet while osa_prod owns the feeds" if v2own
              else "no osa_prod data service writes a status file yet (feeds owner old_osa)", "system")
    # osa_prod's news status
    st, _ = json_io.read_json(os.path.join(c.o.prod_data, "news/status.json"))
    if not isinstance(st, dict):
        c.add(3, "news_status", "news status (osa_prod)", "FAIL" if v2own else "SKIP",
              "osa_prod owns the feeds but news/status.json is missing" if v2own
              else "osa_prod's news service is off (feeds owner old_osa): no news/status.json", "system")
    else:
        t = jvalue(st, "time", 0)
        stale = jvalue(st, "stale", True) or now - t > 15 * 60
        reason = jvalue(st, "reason", "")
        why = ("stale: " + (reason or "written " + age_text(now - t) + " ago")) if stale \
            else "fresh, written " + age_text(now - t) + " ago"
        c.add(3, "news_status", "news status (osa_prod)", "PASS" if not stale else ("FAIL" if v2own else "WARN"),
              why + ("" if v2own else " (osa_prod news is not in use: feeds owner old_osa)"), "system")
    # A193: the email news source processes the mail once osa_prod owns the feeds (marked read, moved to the processed
    # mailbox); left read only, the mail piles up unprocessed
    es, _ = json_io.read_json(os.path.join(c.o.prod_data, "news/email/api_settings.json"))
    if v2own and c.job_enabled.get("news_source_email", False) and isinstance(es, dict) and es.get("enabled") is True:
        marks = es.get("mark_seen") is True
        box = es.get("processed_mailbox") if isinstance(es.get("processed_mailbox"), str) else ""
        if marks or box:
            c.add(3, "news_email", "email news source", "PASS",
                  "processes the mail:" + (" marks it read" if marks else "") +
                  (("," if marks else "") + " moves it to " + box if box else ""), "system")
        else:
            c.add(3, "news_email", "email news source", "WARN",
                  "reads only (mark_seen false, no processed_mailbox) though osa_prod owns the feeds: the mail is not marked "
                  "read or moved (old_osa: mark_seen true, OSA/processed_news; news/email/api_settings.json)", "system")


def _check_scorecard(c, cores):   # 5
    if not c.yday:
        return
    any_day = any(os.path.isdir(os.path.join(c.o.prod_data, "cores", x.name, c.yday)) for x in cores)
    rep = os.path.join(c.o.prod_data, "reports", "report_" + c.yday + ".json")
    rj, _ = json_io.read_json(rep)
    if not any_day:
        c.add(5, "scorecard", "scorecard", "PASS", "no core traded " + c.yday + ": nothing to score", "system")
    elif not isinstance(rj, dict) or rj.get("day", "") != c.yday:
        c.add(5, "scorecard", "scorecard", "FAIL", "no daily report for " + c.yday + " (reports/report_" + c.yday +
              ".json): the day end did not run", "system")
    else:
        cs = rj.get("cores")
        c.add(5, "scorecard", "scorecard", "PASS", "daily report for %s written (%d cores)" % (
            c.yday, len(cs) if isinstance(cs, (dict, list)) else 0), "system")
    hs = HealthSettings()
    hj, _ = json_io.read_json(os.path.join(c.o.prod_data, "etc/health.json"))
    if hj is not None:
        s, _ = load_health(hj)
        if s is not None:
            hs = s
    for x in cores:
        if x.cfg is not None and is_hold_model(x.cfg.model):
            continue
        folder = os.path.join(c.o.prod_data, "cores", x.name, c.yday)
        if not os.path.isdir(folder):
            continue
        refused, placed = count_refusals(folder)
        if refused >= hs.refusal_min and placed == 0:
            c.add(5, "refused:" + x.name, "all refused " + x.name, "FAIL",
                  "%s refused every entry on %s (%d refusals, 0 placed)" % (x.name, c.yday, refused), c.scope_of(x.name))


def _check_memory(c):   # 6
    b, why = load_memory_backend(c.o.prod_data)
    if why:
        c.add(6, "memory", "memory store", "FAIL", "memory/store.json refused: " + why, "system")
        return
    mem = os.path.join(c.o.prod_data, "memory")
    if b == "oodb":
        db = os.path.join(mem, "trades.oodb")
        if not os.path.exists(db):
            c.add(6, "memory", "memory store", "PASS", "oodb backend, no database yet (no record)", "system")
            return
        recs, why = open_record_store(db).read_all()   # the JSON Lines stand-in's walk (read only)
        c.add(6, "memory", "memory store", "FAIL" if why else "PASS",
              "oodb (JSON Lines stand-in): %d records%s" % (len(recs), ("; " + why[:160]) if why else ", clean walk"), "system")
        return
    f = os.path.join(mem, "trades.jsonl")
    if not os.path.exists(f):
        c.add(6, "memory", "memory store", "PASS", "jsonl backend, no record yet", "system")
        return
    recs, bad = json_io.read_jsonl(f)
    c.add(6, "memory", "memory store", "FAIL" if bad else "PASS",
          "jsonl, %d records readable%s" % (len(recs), (", %d bad lines" % bad) if bad else ""), "system")


def _check_disk(c):   # 7
    try:
        s = os.statvfs(c.o.prod_data)
    except OSError:
        c.add(7, "disk", "disk", "FAIL", "cannot read free space of " + c.o.prod_data, "system")
        return
    gb = s.f_bavail * s.f_frsize / (1024.0 * 1024 * 1024)
    st = "FAIL" if gb < c.cfg.disk_fail_gb else "WARN" if gb < c.cfg.disk_warn_gb else "PASS"
    c.add(7, "disk", "disk", st, "%.1f GB free on the data root (fail under %d GB)" % (gb, int(c.cfg.disk_fail_gb)), "system")


def _check_manager(c):   # 8
    run, pid = manager_running(c.o.prod_data)
    st, _ = json_io.read_json(os.path.join(c.o.prod_data, "var/manager_status.json"))
    have = isinstance(st, dict)
    t = cal.parse_time(st["time"]) if have and isinstance(st.get("time"), str) else None
    age = c.o.now - t if t is not None else -1
    if not run:
        c.add(8, "manager", "manager", "FAIL", "the manager is not running (var/manager.lock not held)", "system")
    elif t is None or age > 120:
        c.add(8, "manager", "manager", "FAIL", "running (pid %d) but its status is %s" % (
            pid, age_text(age) + " old" if t is not None else "missing"), "system")
    else:
        c.add(8, "manager", "manager", "PASS", "running (pid %d), status %s old" % (pid, age_text(age)), "system")
    # A210: the ai group's manager, when the cores run in two processes: the rules manager's status says "group":
    # "rules", or an ai group manager has run here (var/manager_ai.pid). A WARN, unless the production core is an AI
    # core: then it is that core's row (FAIL, scope prod)
    split = (have and st.get("group") == "rules") or os.path.exists(os.path.join(c.o.prod_data, "var/manager_ai.pid"))
    if split:
        arun, apid = manager_running(c.o.prod_data, "manager_ai")
        arun = arun and apid > 1
        ast, _ = json_io.read_json(os.path.join(c.o.prod_data, "var/manager_ai_status.json"))
        at = cal.parse_time(ast["time"]) if isinstance(ast, dict) and isinstance(ast.get("time"), str) else None
        aage = c.o.now - at if at is not None else -1
        prod_ai = False
        if c.prod:
            pj, _ = json_io.read_json(os.path.join(c.o.prod_data, "cores", c.prod, "core.json"))
            if isinstance(pj, dict) and pj.get("enabled") is True:
                prod_ai = pj.get("model") in ("ai_trader", "hold_ai")
        bad, scope = ("FAIL", "prod") if prod_ai else ("WARN", "system")
        if not arun:
            c.add(8, "manager_ai", "ai manager", bad, "the ai group's manager is not running (var/manager_ai.lock not "
                  "held): the AI cores are not traded", scope)
        elif at is None or aage > 120:
            c.add(8, "manager_ai", "ai manager", bad, "running (pid %d) but its status is %s" % (
                apid, age_text(aage) + " old" if at is not None else "missing"), scope)
        else:
            c.add(8, "manager_ai", "ai manager", "PASS", "running (pid %d), status %s old" % (apid, age_text(aage)), scope)
    if not c.jobs_ok:
        c.add(8, "jobs", "job list", "FAIL", c.jobs_why, "system")
    elif have and jvalue(st, "jobs_error", ""):
        c.add(8, "jobs", "job list", "FAIL", "the manager refuses its job list: " + jvalue(st, "jobs_error", ""), "system")
    else:
        on = sum(1 for v in c.job_enabled.values() if v)
        flags = []
        h = st.get("health") if have else None
        if isinstance(h, dict) and isinstance(h.get("flags"), list):
            flags = [x for x in h["flags"] if isinstance(x, str)]
        fl = "; ".join(flags)
        c.add(8, "jobs", "job list", "WARN" if fl else "PASS",
              "etc/jobs.json valid: %d jobs, %d enabled%s" % (len(c.job_enabled), on,
                                                              ("; health flags: " + fl[:200]) if fl else ""), "system")


def _check_replication(c):   # 9
    c.add(9, "replication", "replication", "SKIP", "replication off", "system")


def _check_live(c, cores):   # 10
    asks = [x.name for x in cores if x.run_mode in ("paper", "live")]
    if not asks:
        c.add(10, "live", "live cores", "SKIP", "no paper / live core (every core is virtual)", "system")
        return
    for name in asks:
        c.add(10, "live:" + name, "live " + name, "WARN",
              "core.json asks for paper / live: the twin runs virtual only (the core is refused, no broker is called)",
              c.scope_of(name))


def _check_keys(c):   # 11
    c.add(11, "keys", "keys", "SKIP", "the twin reads no keys (no provider, broker or ssh key is looked up)", "system")


def _check_ai_login(c):   # 4
    c.add(4, "ai_login", "AI login", "SKIP", "the twin calls no AI model (no login to check)", "system")


def _check_feeds_owner(c):   # 12
    c.owner, why = read_feeds_owner(c.o.prod_data)
    on = sorted(k for k, v in c.job_enabled.items() if v and any(k.startswith(p) for p in c.cfg.fetcher_job_prefixes))
    lst = ", ".join(on)
    if c.owner == "old_osa":
        if on:
            c.add(12, "feeds_owner", "feeds owner", "FAIL",
                  "old_osa owns the feeds but osa_prod fetcher jobs are enabled (" + lst + "): that duplicates the feeds", "system")
        elif why:
            c.add(12, "feeds_owner", "feeds owner", "WARN", why + "; no osa_prod fetcher job enabled", "system")
        else:
            c.add(12, "feeds_owner", "feeds owner", "PASS", "old_osa owns the feeds; no osa_prod fetcher job is enabled", "system")
    else:
        c.add(12, "feeds_owner", "feeds owner", "PASS", "%s owns the feeds; %d osa_prod fetcher jobs enabled" % (c.owner, len(on)), "system")


def _check_site(c):   # 13
    osa_publishes = c.job_enabled.get("site_export", False)
    staging = os.path.join(c.o.prod_data, "website/staging/ocacore")
    c.rows.extend(site_rows(staging, site_export_files(), c.o.now, osa_publishes, c.cfg))
    if not osa_publishes:
        for r in site_rows(os.path.join(c.o.osa_data, "ocacore"), ["osa_cores.json"], c.o.now, False, c.cfg):
            r.id = "site_old_osa"
            r.name = "site old_osa osa_cores.json"
            reason = r.reason
            at = reason.find(" (before the switch")
            if at >= 0:
                reason = reason[:at]
            r.reason = "old_osa's export (read only, for comparison): " + reason
            c.rows.append(r)


def _check_site_pages(c):   # 14
    c.add(14, "site_pages", "site pages", "SKIP", "no network in the twin (the live pages are not fetched)", "site")


def _check_audit_anchor(c):   # 15
    a, why = audit_anchor.read_anchor_config(c.o.prod_data)
    if why:
        c.add(15, "audit_anchor", "audit anchoring", "WARN", why, "system")
        return
    if not a.on():
        c.add(15, "audit_anchor", "audit anchoring", "SKIP",
              "anchoring off (enabled false)" if a.present else "anchoring off (no etc/audit_anchor.json)", "system")
        return
    warn = []
    if a.ots and not audit_anchor.find_on_path(a.ots_command):
        warn.append("the OpenTimestamps client '" + a.ots_command + "' is not installed")
    if a.git and a.signing_key and not os.path.exists(a.signing_key):
        warn.append("the git signing key " + a.signing_key + " is missing")
    if a.git and not os.path.exists(os.path.join(a.git_repo, ".git")):
        warn.append(a.git_repo + " is not a git repository")
    if not c.job_enabled.get("audit_anchor", False):
        warn.append("the job audit_anchor is off")
    st, _ = json_io.read_json(audit_anchor.anchor_status_path(c.o.prod_data))
    if isinstance(st, dict) and isinstance(st.get("days"), dict):
        failed = ""
        for d in st["days"]:
            ms = st["days"][d].get("methods") if isinstance(st["days"][d], dict) else None
            for mk, mv in (ms.items() if isinstance(ms, dict) else ()):
                if isinstance(mv, dict) and mv.get("status") == "failed" and not failed:
                    failed = d + " " + mk + ": " + jvalue(mv, "error", "")
        if failed:
            warn.append("a failed anchor: " + failed)
    methods = " ".join(m for m, on in (("opentimestamps", a.ots), ("site", a.site), ("git", a.git)) if on)
    if not warn:
        c.add(15, "audit_anchor", "audit anchoring", "PASS", "on: " + methods, "system")
    else:
        c.add(15, "audit_anchor", "audit anchoring", "WARN",
              warn[0] + (" (+%d more)" % (len(warn) - 1) if len(warn) > 1 else ""), "system")


def feed_probe_row(prod_data, now, owner, job_on, cfg):
    """check 16: today's feed probe file in prod_data at now (the file only; the probe makes the calls)"""
    r = ReadyRow("system", 16, "feed_probe", "feed probe")
    et = cal.to_et(now)
    day = cal.iso(et.date)

    def done(st, why):
        r.status, r.reason = st, why
        return r

    if owner != "osa":
        return done("SKIP", "feeds owner " + owner + ": osa_prod's feed probe runs after the takeover (one poller per "
                    "provider)")
    if not cal.is_trading_day(et.date):
        return done("SKIP", day + " is not a trading day (the probe runs on trading days)")
    due = et.minute >= cfg.feed_probe_due
    bad = "FAIL" if due else "WARN"
    when = "" if due else " (before %02d:%02d: the first run is not due yet)" % divmod(cfg.feed_probe_due, 60)
    j, _ = json_io.read_json(os.path.join(prod_data, "var", "ready", "feed_probe_" + day + ".json"))
    if not isinstance(j, dict) or j.get("schema", "") != "feed_probe/1":
        return done(bad, "no feed probe for " + day + " (var/ready/feed_probe_" + day + ".json; osa_services providers "
                    "check --probe" + (", job feed_probe" if job_on else "; the job feed_probe is OFF") + ")" + when)
    if jvalue(j, "held", False):
        return done(bad, "the probe was held: " + jvalue(j, "held_reason", "") + when)
    ts = jvalue(j, "ts", 0)
    pt = cal.to_et(ts)
    if cal.iso(pt.date) != day or pt.minute < cfg.feed_probe_after:
        return done(bad, "the newest probe ran %s, before %02d:%02d today" % (
            (cal.et_iso(ts),) + divmod(cfg.feed_probe_after, 60)) + when)
    cnt = j.get("counts") if isinstance(j.get("counts"), dict) else {}
    rows = [x for x in (j.get("rows") if isinstance(j.get("rows"), list) else []) if isinstance(x, dict)]
    sv = j.get("services") if isinstance(j.get("services"), dict) else {}

    def alert_only(svc):   # A230: the FAILs of alert-only services do not count
        h = cfg.services.get(svc)
        return h is not None and h.alert_only

    def covers(x):
        cv = x.get("covers")
        return [k if isinstance(k, str) else "" for k in cv] if isinstance(cv, list) else []

    def row_alert_only(x):
        cv = covers(x)
        return bool(cv) and all(alert_only(k.split(":", 1)[0]) for k in cv)

    def row_backed(x):   # A284: a failing feed whose every service another provider answered (PASS or WARN)
        cv = covers(x)
        if not cv:
            return False
        for k in cv:
            e = sv.get(k.split(":", 1)[0])
            if not isinstance(e, dict) or jvalue(e, "level", "") not in ("PASS", "WARN"):
                return False
        return True
    ao_rows = ao_chains = backed_rows = 0
    lst, ao_list, backed_list = [], [], []
    for x in rows:
        if jvalue(x, "status", "") == "FAIL":
            if row_alert_only(x):
                ao_rows += 1
                ao_list.append(jvalue(x, "feed", ""))
            elif row_backed(x):
                backed_rows += 1
                backed_list.append(jvalue(x, "feed", ""))
            else:
                lst.append(jvalue(x, "feed", ""))
    for k in sorted(sv):
        if isinstance(sv[k], dict) and jvalue(sv[k], "level", "") == "FAIL":
            if alert_only(k):
                ao_chains += 1
                ao_list.append("chain " + k)
            else:
                lst.append("chain " + k)
    row_fails = max(0, jvalue(cnt, "fail", 0) - ao_rows - backed_rows)
    fails = row_fails + max(0, jvalue(cnt, "service_fail", 0) - ao_chains)
    warns, npass = jvalue(cnt, "warn", 0), jvalue(cnt, "pass", 0)
    run = jvalue(j, "run", "")
    at = run[:2] + ":" + run[2:] if len(run) == 4 else run
    ao_text = (("; alert only (does not block): " + ", ".join(ao_list)) if ao_list else "") + (
        ("; failed but backed up (another provider answers its service): " + ", ".join(backed_list)) if backed_list else "")
    if fails or (jvalue(j, "verdict", "") == "FAIL" and not ao_list and not backed_list):
        return done(bad, "the %s probe has %d FAIL%s%s" % (at, row_fails, ": " + ", ".join(lst) if lst else "", ao_text) + when)
    if warns or ao_list or backed_list:
        wl = [jvalue(x, "feed", "") for x in rows if jvalue(x, "status", "") == "WARN"]
        return done("WARN", "the %s probe: %d PASS, %d WARN%s, 0 FAIL%s%s" % (
            at, npass, warns, " (" + ", ".join(wl) + ")" if wl else "",
            " (%d backed up)" % backed_rows if backed_rows else "", ao_text))
    return done("PASS", "the %s probe: %d PASS, 0 FAIL (%d SKIP)" % (at, npass, jvalue(cnt, "skip", 0)))


def _check_feed_probe(c):   # 16
    c.rows.append(feed_probe_row(c.o.prod_data, c.o.now, c.owner, c.job_enabled.get("feed_probe", False), c.cfg))


def _check_feeds(c, cores):   # 17
    reg = feeds_registry.feeds_now(c.o.prod_data, c.o.repo)
    off = ["%s (%s, since %s)" % (e.id(), e.reason, e.changed) for e in reg.entries() if not e.enabled]
    head = "%d providers, %d disabled%s" % (len(reg.entries()), len(off), ": " + "; ".join(off) if off else "")
    if reg.error():
        c.add(17, "feeds", "feeds registry", "WARN", reg.error() + "; " + head, "system")
    else:
        c.add(17, "feeds", "feeds registry", "PASS", head, "system")
    pcfg, _ = _pc.load_providers_file(_pc.providers_path(c.o.prod_data, c.o.repo))
    if pcfg is None:
        return   # check 3 / the services report it
    prod_core = any(x.good and x.run_mode != "virtual" for x in cores)
    for g in feeds_registry.paid_gaps(pcfg, reg):
        id_, nm = "feeds_paid:" + g.chain, "paid feeds " + g.chain
        if g.stack == "broker":
            c.add(17, id_, nm, "FAIL" if prod_core else "DISABLED",
                  g.text() + (" while a paper / live core needs one" if prod_core else ""), "system")
        elif g.free_left:
            c.add(17, id_, nm, "FAIL", g.text() + " (owner rule: the paid providers are the primary data)", "system")
        else:
            c.add(17, id_, nm, "DISABLED", g.text(), "system")


def run_ready(o):
    """Every check; the result (schema ready/1). Writes nothing."""
    c = _Ctx(o)
    c.et = cal.to_et(o.now)
    c.day = cal.iso(c.et.date)
    c.yday = _prev_trading_day(c.et.date)
    cpath = ready_config_path(o.prod_data, o.repo)
    j, why = json_io.read_json(cpath)
    if j is None:
        c.add(0, "config", "config", "FAIL", "no readable " + cpath + (": " + why if why else "") +
              " (defaults used, no provider listed)", "system")
    else:
        cfg, errs = load_ready_config(j)
        if cfg is None:
            c.add(0, "config", "config", "FAIL", cpath + " refused: " + errs[0] + " (defaults used)", "system")
        else:
            c.cfg = cfg
    jp = os.path.join(o.prod_data, "etc/jobs.json")
    jj, why = json_io.read_json(jp)
    if jj is None:
        c.jobs_why = "etc/jobs.json not readable" + (": " + why if why else "")
    else:
        jobs, errs = load_jobs(jj)
        if errs:
            c.jobs_why = "etc/jobs.json refused: " + errs[0]
        else:
            c.jobs_ok = True
            for s in jobs:
                c.job_enabled[s.name] = s.enabled
    cores, c.prod = _load_cores(o.prod_data)
    _check_feeds_owner(c)   # first: the inputs check reads the owner
    if not c.want("feeds_owner"):
        c.rows = [r for r in c.rows if r.id != "feeds_owner"]
    steps = (("cores", lambda: _check_cores(c, cores)), ("regime", lambda: _check_regime(c, cores)),
             ("inputs", lambda: _check_inputs(c, cores)), ("ai_login", lambda: _check_ai_login(c)),
             ("scorecard", lambda: _check_scorecard(c, cores)), ("memory", lambda: _check_memory(c)),
             ("disk", lambda: _check_disk(c)), ("manager", lambda: _check_manager(c)),
             ("replication", lambda: _check_replication(c)), ("live", lambda: _check_live(c, cores)),
             ("keys", lambda: _check_keys(c)), ("site", lambda: _check_site(c)),
             ("site_pages", lambda: _check_site_pages(c)), ("audit_anchor", lambda: _check_audit_anchor(c)),
             ("feed_probe", lambda: _check_feed_probe(c)), ("feeds", lambda: _check_feeds(c, cores)))
    for id_, fn in steps:
        if c.want(id_):
            fn()
    rows = sorted(c.rows, key=lambda r: r.check)   # stable
    counts = {"pass": 0, "warn": 0, "fail": 0, "skip": 0, "disabled": 0}
    blocks = False
    for r in rows:
        counts[{"PASS": "pass", "WARN": "warn", "FAIL": "fail", "DISABLED": "disabled"}.get(r.status, "skip")] += 1
        blocks = blocks or r.blocks()
    return {"schema": "ready/1", "day": c.day, "run": "%02d%02d" % (c.et.minute // 60, c.et.minute % 60),
            "time": cal.et_iso(o.now), "ts": o.now, "production": c.prod,
            "verdict": "FAIL" if counts["fail"] else "WARN" if counts["warn"] else "PASS",
            "blocks_prod": blocks, "counts": counts, "feeds_owner": c.owner,
            "probes": {"data": "off: no network in the twin", "broker": "off: no broker in the twin"},
            "config": cpath, "checks": [r.to_json() for r in rows]}


def render_ready_text(r):
    out = ["osa ready %s (production %s, feeds owner %s)" % (
        jvalue(r, "time", ""), jvalue(r, "production", ""), jvalue(r, "feeds_owner", ""))]
    for x in r.get("checks") or []:
        sc = jvalue(x, "scope", "system")
        out.append("%-4s %2d %s: %s%s" % (jvalue(x, "status", ""), jvalue(x, "check", 0), jvalue(x, "name", ""),
                                          jvalue(x, "reason", ""), "" if sc == "system" else " [" + sc + "]"))
    c = r.get("counts") if isinstance(r.get("counts"), dict) else {}
    out.append("== %s: %d pass, %d warn, %d fail, %d skip%s%s" % (
        jvalue(r, "verdict", ""), jvalue(c, "pass", 0), jvalue(c, "warn", 0), jvalue(c, "fail", 0),
        jvalue(c, "skip", 0), ", %d disabled" % jvalue(c, "disabled", 0) if jvalue(c, "disabled", 0) else "",
        "; the PROD core opens no new entries today (D23)" if jvalue(r, "blocks_prod", False) else ""))
    return "\n".join(out) + "\n"


def write_ready(prod_data, run):
    """var/ready/<day>_<HHMM>.json and var/ready/latest.json; any FAIL (but a site row) raises the alert
    ready_fail:<day> (error) on the one alert path (A284: alert only). (ok, why)."""
    import json
    d = os.path.join(prod_data, "var", "ready")
    text = json.dumps(run, indent=1, ensure_ascii=False) + "\n"
    day, hm = jvalue(run, "day", ""), jvalue(run, "run", "")
    ok, why = json_io.atomic_write(os.path.join(d, day + "_" + hm + ".json"), text)
    if not ok:
        return False, why
    ok, why = json_io.atomic_write(os.path.join(d, "latest.json"), text)
    if not ok:
        return False, why
    # A284: every FAIL alerts (an error line for the owner); no check holds any core's entries
    fails = ", ".join(jvalue(x, "name", "") for x in run.get("checks") or []
                      if jvalue(x, "status", "") == "FAIL" and jvalue(x, "scope", "") != "site")
    if fails:
        hs = HealthSettings()
        hj, _ = json_io.read_json(os.path.join(prod_data, "etc/health.json"))
        if hj is not None:
            s, _ = load_health(hj)
            if s is not None:
                hs = s
        AlertLog(os.path.join(prod_data, "var", "alerts.jsonl"), hs.alert_daily_cap).raise_(
            "ready_fail:" + day, "error",
            "readiness %s:%s FAIL: %s (alert only: every core keeps trading)" % (hm[:2], hm[2:], fails),
            jvalue(run, "ts", 0))
    return True, ""


_RUN_STATUSES = ("PASS", "WARN", "FAIL", "SKIP", "DISABLED")


def check_ready_run(run):
    """A497: what `osa ready write` refuses in a run on its standard input: "" when it is a ready/1 run (schema, day
    YYYY-MM-DD, run HHMM, ts, verdict PASS|WARN|FAIL, checks a list of rows each with a check, an id and a known
    status), else why."""
    def is_str(k):
        return isinstance(run.get(k), str)
    if not isinstance(run, dict):
        return "not a JSON object"
    if run.get("schema") != "ready/1":
        return "schema is not ready/1"
    if not is_str("day") or not re.match(r"^\d{4}-\d{2}-\d{2}$", run["day"]):
        return "day is not YYYY-MM-DD"
    if not is_str("run") or not re.match(r"^\d{4}$", run["run"]):
        return "run is not HHMM"
    if not isinstance(run.get("ts"), int) or isinstance(run.get("ts"), bool):
        return "no ts"
    if run.get("verdict") not in ("PASS", "WARN", "FAIL"):
        return "verdict is not PASS, WARN or FAIL"
    if not isinstance(run.get("checks"), list):
        return "checks is not a list"
    for x in run["checks"]:
        if (not isinstance(x, dict) or not isinstance(x.get("check"), int) or isinstance(x.get("check"), bool)
                or not isinstance(x.get("id"), str) or x.get("status") not in _RUN_STATUSES):
            return "a row without a check, an id or a known status"
    return ""


def ready_write_run(prod_data, run, now):
    """A run's files, its FAIL alert and its audit lines: the one write path of `osa ready` and of `osa ready
    write` (the readiness rules' levels, A497). (ok, why)."""
    from osa.audit import events as audit
    prev, _ = json_io.read_json(os.path.join(prod_data, "var/ready/latest.json"))
    prev_owner = prev.get("feeds_owner", "") if isinstance(prev, dict) else ""
    ok, why = write_ready(prod_data, run)
    if not ok:
        return False, why
    audit.install_default(prod_data)
    try:
        at = now or int(time.time())
        audit.hook_readiness(run.get("verdict") != "FAIL",
                             {"verdict": run.get("verdict", ""), "blocks_prod": run.get("blocks_prod", False)}, at)
        owner = run.get("feeds_owner", "")
        if prev_owner and owner and prev_owner != owner:
            audit.hook_feeds_owner_switch(prev_owner, owner, {"seen_by": "osa ready"}, at)
    finally:
        audit.install(None)
    return True, ""

# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""provider_chain: the one provider chain every data service uses.

The paid data providers are the primary data, free sources the backup. For each data type (quotes, screener,
fundamentals, news, options, calendar) etc/providers.json lists a chain: paid providers first, then free ones. A
chain cycle tries the providers in that order and stops at the first that answers; a provider that fails rests on a
short backoff (probe_sec * 2^(n-1), at most probe_cap_sec), so the primary is probed again within minutes.

A fallback from a paid primary is logged ($OSA_PUBLIC_DATA/services/<service>/events.jsonl and stderr), shown
(status.json, schema service_status/1, and chain.json), counted (level FAIL; a free-only chain on fallback is a WARN)
and alerted once on the change and once each US Eastern day while it lasts, through the one alert path.

One poller per provider: before any fetch the chain reads $OSA_PUBLIC_DATA/etc/feeds_owner.json ({"schema":
"feeds_owner/1", "owner": "old_osa" | "osa" | "osa_public"}). Missing or bad means old_osa; then every fetch is
refused (level HELD). "osa" is the production engine; "osa_public" is this twin running its own data feed
(python/osa/data/feeds, docs/own_data_feed.md). Either one makes the chain run (FeedsOwner.osa_prod()); only "osa_public" lets the
twin's live transport send a request (FeedsOwner.twin()), and the engine reads "osa_public" as not its own.

The feeds registry (etc/feeds.json, python/osa/data/feeds_registry.py) is read each cycle: a disabled provider is
skipped without a try (not a failure, never a fallback; the primary is the first enabled provider), every provider
disabled is level DISABLED (the service is not used), and every PAID provider disabled is a FAIL (alert
feeds_paid_disabled:<data type>, on the change and once a day).

A chain with "poll": "all" (news) asks every paid provider that is not resting each cycle; it is ok while any
answered, a paid provider that failed while another answers is a WARN naming it (A284; its own alert
provider_failed:<service>:<name> stays level error), the free
providers after them are backups only (asked only when no paid provider answered: the fallback FAIL), and none
answering is the hard fail (down).

In this twin a "provider" is a reader: the fetch callbacks read recorded files, or (only with every gate of
python/osa/data/feeds open) the live transport there."""
import json
import os
import re
import sys

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import feeds_registry
from osa.manager.alerts import AlertLog

FEEDS_HELD = "old_osa owns the feeds (one poller per provider)"
FEEDS_OWNERS = ("old_osa", "osa", "osa_public")   # osa_public: the twin's own feed (python/osa/data/feeds)
SERVICE_NAMES = ("quotes", "screener", "fundamentals", "news", "options", "calendar")


def service_names():
    return list(SERVICE_NAMES)


class ProviderSpec:
    def __init__(self, name="", title="", paid=False, note=""):
        self.name, self.title, self.paid, self.note = name, title, paid, note


class ChainConfig:
    def __init__(self, service="", chain=None, probe_sec=60, probe_cap_sec=300, description="", supplements=None,
                 poll="first", data_type=""):
        self.service = service
        # the data type of etc/providers.json (kept when a job renames service); "" = taken from service
        self.data_type = data_type
        # "first" (the default): a cycle stops at the first provider that answers. "all": every paid provider each
        # cycle, the free ones as backups only (see the module notes)
        self.poll = poll
        self.description = description
        self.chain = list(chain or [])
        self.supplements = list(supplements or [])
        self.probe_sec = probe_sec
        self.probe_cap_sec = probe_cap_sec
        # the level of the "down" alert (poll "first"): "error" (a FAIL) or "warn" (in the alert log and status only).
        # Not read from etc/providers.json: the news supplements set it (A114): a free supplement that does not answer
        # is a WARN; nasdaq_halts stays a FAIL.
        self.down_level = "error"

    def primary(self):
        return self.chain[0]

    def poll_all(self):
        return self.poll == "all"

    def stack(self):
        return feeds_registry.feed_stack_of(self.data_type or self.service)

    def find(self, name):
        for p in self.chain:
            if p.name == name:
                return p
        return None


class ProvidersConfig:
    def __init__(self):
        self.services = {}


# ---------------- config ----------------

_HOST = re.compile(r"(://)|(\b[a-z0-9-]+\.(com|net|io|org|markets|app|co|us)\b)", re.I)
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


def _credential_key(k):
    l = k.lower()
    return any(w in l for w in ("key", "secret", "token", "password", "passwd", "auth"))


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _text_field(o, k, where, errs):
    """(ok, value or None)"""
    if k not in o:
        return True, None
    if not isinstance(o[k], str):
        errs.append(where + "." + k + ": must be text")
        return False, None
    if _HOST.search(o[k]):
        errs.append(where + "." + k + ": names a host (provider names only, no host names in config)")
        return False, None
    return True, o[k]


def _int_field(o, k, lo, hi, where, errs):
    if k not in o:
        return None
    v = o[k]
    if not _is_int(v):
        errs.append(where + "." + k + ": must be a whole number")
        return None
    if v < lo or v > hi:
        errs.append("%s.%s: %d is out of range %d..%d" % (where, k, v, lo, hi))
        return None
    return v


def _known_keys(o, allowed, where, errs):
    ok = True
    for k in sorted(o):
        if _credential_key(k):
            errs.append(where + "." + k + ": credential keys are refused (keys live in the key store, never in config)")
            ok = False
        elif k not in allowed:
            errs.append(where + "." + k + ": unknown key")
            ok = False
    return ok


def load_providers(f):
    """(ProvidersConfig, []) or (None, errs). Unknown keys, credential keys, host names, a free provider before a
    paid one and bad ranges are refused."""
    errs = []
    cfg = ProvidersConfig()
    if not isinstance(f, dict):
        return None, ["providers: not a JSON object"]
    _known_keys(f, {"schema", "description", "services"}, "providers", errs)
    if f.get("schema", "") != "providers/1":
        errs.append('providers.schema: must be "providers/1"')
    svcs = f.get("services")
    if not isinstance(svcs, dict):
        errs.append("providers.services: missing (an object with one chain per data type)")
        return None, errs
    for k in sorted(svcs):
        if k not in SERVICE_NAMES:
            errs.append("services." + k + ": unknown data type (quotes, screener, fundamentals, news, options, calendar)")
    for name in SERVICE_NAMES:
        w = "services." + name
        if name not in svcs:
            errs.append(w + ": missing (every data type has a chain)")
            continue
        s = svcs[name]
        if not isinstance(s, dict):
            errs.append(w + ": must be an object")
            continue
        c = ChainConfig(name)
        c.data_type = name
        _known_keys(s, {"description", "chain", "supplements", "probe_sec", "probe_cap_sec", "poll"}, w, errs)
        if "poll" in s:
            if s["poll"] not in ("first", "all"):
                errs.append(w + '.poll: "first" or "all"')
            else:
                c.poll = s["poll"]
        ok, v = _text_field(s, "description", w, errs)
        if v is not None:
            c.description = v
        v = _int_field(s, "probe_sec", 10, 900, w, errs)
        if v is not None:
            c.probe_sec = v
        v = _int_field(s, "probe_cap_sec", 10, 3600, w, errs)
        if v is not None:
            c.probe_cap_sec = v
        if c.probe_cap_sec < c.probe_sec:
            errs.append(w + ".probe_cap_sec: must not be under probe_sec")
        seen = set()
        ch = s.get("chain")
        if not isinstance(ch, list) or not ch or len(ch) > 12:
            errs.append(w + ".chain: a list of 1 to 12 providers")
        else:
            first_free = ""
            for i, p in enumerate(ch):
                pw = "%s.chain[%d]" % (w, i)
                if not isinstance(p, dict):
                    errs.append(pw + ": must be an object")
                    continue
                _known_keys(p, {"name", "title", "paid", "note"}, pw, errs)
                n = p.get("name")
                if not isinstance(n, str) or not _NAME.match(n):
                    errs.append(pw + ".name: required, [a-z][a-z0-9_]* (a provider name, never a host)")
                    continue
                if not isinstance(p.get("paid"), bool):
                    errs.append(pw + ".paid: required, true or false")
                    continue
                ps = ProviderSpec(n, "", p["paid"], "")
                ok, v = _text_field(p, "title", pw, errs)
                if v is not None:
                    ps.title = v
                ok, v = _text_field(p, "note", pw, errs)
                if v is not None:
                    ps.note = v
                if ps.name in seen:
                    errs.append(pw + ".name: " + ps.name + " is listed twice")
                seen.add(ps.name)
                if not ps.paid and not first_free:
                    first_free = ps.name
                if ps.paid and first_free:
                    errs.append(pw + ": paid provider " + ps.name + " after free provider " + first_free +
                                " (owner rule: the paid providers are the primary, free ones the backup)")
                c.chain.append(ps)
        if "supplements" in s:
            if not isinstance(s["supplements"], list):
                errs.append(w + ".supplements: must be a list of provider names")
            else:
                for n in s["supplements"]:
                    if not isinstance(n, str) or not _NAME.match(n):
                        errs.append(w + ".supplements: each a provider name [a-z][a-z0-9_]*")
                        continue
                    if n in seen:
                        errs.append(w + ".supplements: " + n + " is also in the chain or listed twice")
                    seen.add(n)
                    c.supplements.append(n)
        cfg.services[name] = c
    if errs:
        return None, errs
    return cfg, []


def load_providers_file(path):
    j, why = json_io.read_json(path)
    if j is None:
        return None, [path + ": " + why]
    return load_providers(j)


def providers_path(prod_data, repo_dir):
    """$OSA_PUBLIC_DATA/etc/providers.json when it exists, else the repo's etc/providers.json"""
    p = prod_data + "/etc/providers.json"
    if prod_data and os.path.exists(p):
        return p
    return repo_dir + "/etc/providers.json"


# ---------------- the feeds owner ----------------

class FeedsOwner:
    def __init__(self):
        self.owner = "old_osa"
        self.from_file = False
        self.error = ""

    def osa(self):
        """the feeds are not old_osa's: the chain runs (the engine's osa_prod, or the twin's own feed)"""
        return self.owner in ("osa", "osa_public")

    def twin(self):
        """the twin's own feed owns the feeds: gate 1 of python/osa/data/feeds"""
        return self.owner == "osa_public"


def read_feeds_owner(prod_data):
    f = FeedsOwner()
    p = prod_data + "/etc/feeds_owner.json"
    if not prod_data or not os.path.exists(p):
        return f
    j, why = json_io.read_json(p)
    if not isinstance(j, dict):
        f.error = "etc/feeds_owner.json: " + (why or "not a JSON object") + " (taken as old_osa)"
        return f
    for k in sorted(j):
        if k not in ("schema", "owner", "note"):
            f.error = "etc/feeds_owner.json: unknown key " + k + " (taken as old_osa)"
            return f
    owner = json_io.renamed_source(j.get("owner", ""))
    if j.get("schema", "") != "feeds_owner/1" or owner not in FEEDS_OWNERS:
        f.error = ("etc/feeds_owner.json: needs schema feeds_owner/1 and owner osa, old_osa or osa_public "
                   "(taken as old_osa)")
        return f
    f.owner = owner
    f.from_file = True
    return f


# ---------------- state and status ----------------

def service_dir(prod_data, service):
    return prod_data + "/services/" + service


def service_status_path(prod_data, service):
    return service_dir(prod_data, service) + "/status.json"


PASS, WARN, FAIL, HELD, NONE, DISABLED = "PASS", "WARN", "FAIL", "HELD", "NONE", "DISABLED"


def level_name(level):
    return level


def level_of(s):
    """NONE (missing / not service_status/1), DISABLED (every provider of the chain is disabled in etc/feeds.json:
    the service is not used), HELD (feeds owned by old_osa), FAIL (nothing answered, a paid primary fell back, every
    paid provider is disabled, or a paid partial with "fail": 12/24), WARN (a free primary fell back, a free
    provider of a poll "all" chain failed, or there a paid provider failed while another answered: A284), PASS"""
    if not isinstance(s, dict) or s.get("schema", "") != "service_status/1":
        return NONE
    ok = s.get("ok", False)
    if not ok and s.get("all_disabled", False):
        return DISABLED
    if not ok and s.get("last_error", "") == FEEDS_HELD:
        return HELD
    if s.get("paid_disabled", False):
        return FAIL
    if not ok or s.get("paid_fallback", False):
        return FAIL
    # A284 ("we have backup news"): in a poll-all chain a paid provider that fails while another answers is a WARN;
    # it is still named in failed / paid_failed and alerted as an error on its own key
    if isinstance(s.get("paid_failed"), list) and s["paid_failed"]:
        return WARN
    pt = s.get("partial") if isinstance(s.get("partial"), dict) else None   # A241
    if pt is not None and pt.get("paid", False) and pt.get("fail", True):   # 12/24: a few left out is a WARN
        return FAIL
    if s.get("on_fallback", False):
        return WARN
    if isinstance(s.get("failed"), list) and s["failed"]:
        return WARN
    if pt is not None:
        return WARN
    return PASS


def _iso_or_empty(t):
    return cal.et_iso(t) if t else ""


class ProviderState:
    def __init__(self):
        self.failures_in_row = 0
        self.last_try = self.last_ok = self.last_fail = self.next_try = 0
        self.last_error = ""
        self.alert_day = ""   # poll "all": the US Eastern day of this provider's last provider_failed alert


class ChainState:
    def __init__(self):
        self.mode = ""       # "" (never ran) | primary | fallback | down | held
        self.current = ""
        self.last_ok = 0
        self.since = 0
        self.last_error = ""
        self.alert_day = ""
        self.paid_alert_day = ""   # the US Eastern day of the last "every paid provider disabled" alert
        self.providers = {}


class Attempt:
    def __init__(self, ok=False, error=""):
        self.ok, self.error = ok, error


class CycleReport:
    def __init__(self):
        self.held = False
        self.ok = False
        self.provider = ""
        self.tried = []
        self.event = ""      # "" | fallback | down | recovered | held | failed | disabled | paid_disabled
        self.disabled = []   # the providers skipped as disabled (etc/feeds.json): not tried, not a failure
        self.paid_disabled = False   # the chain has paid providers and every one is disabled (a FAIL)
        self.alerted = False
        self.level = NONE
        self.status = None


def _jint(j, k):
    v = j.get(k, 0)
    return v if _is_int(v) else 0


class ProviderChain:
    def __init__(self, cfg, prod_data):
        self._cfg = cfg
        self._prod_data = prod_data
        self._st = ChainState()
        self._load()

    def config(self):
        return self._cfg

    def state(self):
        return self._st

    def _load(self):
        self._st = ChainState()
        j, _ = json_io.read_json(service_dir(self._prod_data, self._cfg.service) + "/chain.json")
        if not isinstance(j, dict):
            return
        st = self._st
        st.mode = j.get("mode", "")
        st.current = j.get("current", "")
        st.last_ok = _jint(j, "last_ok_t")
        st.since = _jint(j, "since_t")
        st.last_error = j.get("last_error", "")
        st.alert_day = j.get("alert_day", "")
        st.paid_alert_day = j.get("paid_alert_day", "")
        provs = j.get("providers")
        if isinstance(provs, dict):
            for k, p in provs.items():
                ps = ProviderState()
                ps.failures_in_row = _jint(p, "failures_in_row")
                ps.last_try = _jint(p, "last_try")
                ps.last_ok = _jint(p, "last_ok")
                ps.last_fail = _jint(p, "last_fail")
                ps.next_try = _jint(p, "next_try")
                ps.last_error = p.get("last_error", "")
                ps.alert_day = p.get("alert_day", "")
                st.providers[k] = ps

    def _pstate(self, name):
        if name not in self._st.providers:
            self._st.providers[name] = ProviderState()
        return self._st.providers[name]

    def run(self, now, fetch):
        """One cycle at now: the providers in order, skipping those resting and those disabled in etc/feeds.json
        (re-read each cycle when it changed), until one answers. The primary is the first enabled provider, so a
        disabled provider is never a fallback. fetch(spec) -> Attempt is called only when osa_prod owns the feeds. Writes
        status.json, chain.json, events, and raises the alerts."""
        rep = CycleReport()
        st, cfg = self._st, self._cfg
        before, before_cur = st.mode, st.current
        owner = read_feeds_owner(self._prod_data)
        if not owner.osa():
            rep.held = True
            st.current = ""
            if st.mode != "held":
                st.since = now
            st.mode = "held"
            st.last_error = FEEDS_HELD
            rep.tried.append(FEEDS_HELD + ("" if not owner.error else "; " + owner.error))
            if before != "held":
                rep.event = "held"
            self._save(now, rep)
            return rep
        # the feeds registry: a disabled provider is not tried and is no failure
        stack = cfg.stack()
        reg = feeds_registry.feeds_now(self._prod_data)
        on = []
        any_paid = paid_on = False
        for p in cfg.chain:
            any_paid = any_paid or p.paid
            ok, why = reg.enabled(stack, p.name)
            if ok:
                on.append(p)
                paid_on = paid_on or p.paid
            else:
                rep.disabled.append(p.name)
                rep.tried.append(p.name + ": disabled (" + why + ")")
        rep.paid_disabled = any_paid and not paid_on
        day = cal.iso(cal.to_et(now).date)

        def paid_alert(changed):   # every paid provider disabled: a FAIL, alerted on the change and once a day
            if not rep.paid_disabled or (not changed and st.paid_alert_day == day):
                return
            names = ", ".join(p.name for p in cfg.chain if p.paid)
            log = AlertLog(self._prod_data + "/var/alerts.jsonl")
            dt = cfg.data_type or cfg.service
            rep.alerted = log.raise_("feeds_paid_disabled:" + dt, "error",
                                     cfg.service + ": every PAID provider is disabled in etc/feeds.json (" + names +
                                     ")" + ("" if not on else ", data from free " + on[0].name) + " (FAIL)",
                                     now) or rep.alerted
            st.paid_alert_day = day

        def paid_close():
            paid_changed = rep.paid_disabled and not st.paid_alert_day
            if rep.paid_disabled and not rep.event and paid_changed:
                rep.event = "paid_disabled"
            if not rep.paid_disabled:
                st.paid_alert_day = ""
            paid_alert(paid_changed)

        if not on:   # every provider disabled: the service is not used
            st.current = ""
            if st.mode != "disabled":
                st.since = now
                rep.event = "disabled"
            st.mode = "disabled"
            st.last_error = "every provider is disabled in etc/feeds.json"
            rep.paid_disabled = False   # not used at all: DISABLED, not a FAIL
            st.paid_alert_day = ""
            self._save(now, rep)
            return rep
        if cfg.poll_all():   # every enabled provider asked each cycle
            self._run_all(now, fetch, before, on, rep)
            paid_close()
            self._save(now, rep)
            return rep
        for p in on:
            ps = self._pstate(p.name)
            if ps.next_try > now:
                rep.tried.append(p.name + ": resting until " + cal.et_iso(ps.next_try) + " (" + ps.last_error + ")")
                continue
            a = fetch(p)
            ps.last_try = now
            if a.ok:
                ps.failures_in_row = 0
                ps.last_ok = now
                ps.next_try = 0
                ps.last_error = ""
                rep.tried.append(p.name + ": ok")
                rep.ok = True
                rep.provider = p.name
                break
            ps.failures_in_row += 1
            ps.last_fail = now
            ps.last_error = a.error or "no answer"
            rest = cfg.probe_sec << min(ps.failures_in_row - 1, 16)
            ps.next_try = now + min(rest, cfg.probe_cap_sec)
            rep.tried.append(p.name + ": " + ps.last_error)
        prim = on[0]   # the first enabled provider
        mode = "down" if not rep.ok else ("primary" if rep.provider == prim.name else "fallback")
        st.current = rep.provider
        if rep.ok:
            st.last_ok = now
        pst = self._pstate(prim.name)
        st.last_error = ("" if mode == "primary" else
                         (prim.name + ": " + pst.last_error if pst.last_error else "no provider answered"))
        if mode != st.mode:
            st.since = now
        st.mode = mode
        if mode == "fallback" and (before != "fallback" or before_cur != rep.provider):
            rep.event = "fallback"
        elif mode == "down" and before != "down":
            rep.event = "down"
        elif mode == "primary" and before in ("fallback", "down"):
            rep.event = "recovered"
        paid_close()
        # the alert: on the change, and once each US Eastern day while it lasts
        if mode in ("fallback", "down"):
            if rep.event or st.alert_day != day:
                paid = prim.paid
                level = cfg.down_level if mode == "down" else "error" if paid else "warn"
                if mode == "down":
                    text = (cfg.service + ": no provider answered (" + st.last_error + ")" +
                            (" (WARN)" if level == "warn" else ""))
                else:
                    text = (cfg.service + ": " + ("PAID primary " if paid else "primary ") + prim.name + " is down (" +
                            pst.last_error + "), data from backup " + rep.provider + (" (FAIL)" if paid else " (WARN)"))
                log = AlertLog(self._prod_data + "/var/alerts.jsonl")
                rep.alerted = log.raise_("provider_" + mode + ":" + cfg.service, level, text, now) or rep.alerted
                st.alert_day = day
        self._save(now, rep)
        return rep

    def _run_all(self, now, fetch, before, on, rep):
        """poll "all": every paid provider not resting is asked; ok while any answered; each failing paid provider is
        named (status "failed" / "paid_failed", level FAIL) and alerted on its own key once on the change and once
        each US Eastern day while it lasts; the free ones are backups (the fallback FAIL); none answering is down"""
        st, cfg = self._st, self._cfg
        new_fail = []
        paid_ok = False
        for p in on:
            ps = self._pstate(p.name)
            # a free provider is a backup only: asked when no paid provider answered this cycle
            if not p.paid and paid_ok:
                continue
            if not p.paid and rep.ok:
                break   # the first free backup that answered ends the cycle
            if ps.next_try > now:
                rep.tried.append(p.name + ": resting until " + cal.et_iso(ps.next_try) + " (" + ps.last_error + ")")
                continue
            a = fetch(p)
            ps.last_try = now
            if a.ok:
                ps.failures_in_row = 0
                ps.last_ok = now
                ps.next_try = 0
                ps.last_error = ""
                rep.tried.append(p.name + ": ok")
                if not rep.ok:
                    rep.provider = p.name
                rep.ok = True
                if p.paid:
                    paid_ok = True
                continue
            ps.failures_in_row += 1
            ps.last_fail = now
            ps.last_error = a.error or "no answer"
            rest = cfg.probe_sec << min(ps.failures_in_row - 1, 16)
            ps.next_try = now + min(rest, cfg.probe_cap_sec)
            rep.tried.append(p.name + ": " + ps.last_error)
            if ps.failures_in_row == 1:
                new_fail.append(p.name)
        mode = "down" if not rep.ok else ("primary" if paid_ok else "fallback")
        before_cur = st.current
        st.current = rep.provider
        if rep.ok:
            st.last_ok = now
        errs = []
        for p in on:
            ps = self._pstate(p.name)
            if ps.failures_in_row > 0 and (p.paid or p.name == rep.provider or not paid_ok):
                errs.append(p.name + ": " + ps.last_error)
        errs = "; ".join(errs)
        st.last_error = errs if rep.ok else (errs or "no provider answered")
        if mode != st.mode:
            st.since = now
        st.mode = mode
        if mode == "down" and before != "down":
            rep.event = "down"
        elif mode == "fallback" and (before != "fallback" or before_cur != rep.provider):
            rep.event = "fallback"
        elif mode == "primary" and before in ("down", "fallback"):
            rep.event = "recovered"
        elif new_fail:
            rep.event = "failed"
        day = cal.iso(cal.to_et(now).date)
        log = AlertLog(self._prod_data + "/var/alerts.jsonl")
        for p in on:   # each failing paid provider: its own alert, naming it, even while the others answered
            ps = self._pstate(p.name)
            if ps.failures_in_row == 0 or not p.paid:
                continue
            if p.name not in new_fail and ps.alert_day == day:
                continue
            text = (cfg.service + ": PAID provider " + p.name + " failed (" + ps.last_error + ")" +
                    (", the other providers answered" if rep.ok else "") + " (FAIL)")
            if log.raise_("provider_failed:" + cfg.service + ":" + p.name, "error", text, now):
                rep.alerted = True
            ps.alert_day = day
        if mode == "fallback" and (rep.event == "fallback" or st.alert_day != day):
            if log.raise_("provider_fallback:" + cfg.service, "error",
                          cfg.service + ": every PAID provider is down, data from the free backup " + rep.provider +
                          " (" + st.last_error + ") (FAIL)", now):
                rep.alerted = True
            st.alert_day = day
        if mode == "down" and (rep.event or st.alert_day != day):
            if log.raise_("provider_down:" + cfg.service, "error",
                          cfg.service + ": no provider answered (" + st.last_error + ") (FAIL)", now):
                rep.alerted = True
            st.alert_day = day

    def usable(self, now):
        """For a service that fetches in parts: the providers that may be asked now (not resting, chain order; empty
        while old_osa owns the feeds)."""
        if not read_feeds_owner(self._prod_data).osa():
            return []
        reg = feeds_registry.feeds_now(self._prod_data)
        stack = self._cfg.stack()
        out = []
        for p in self._cfg.chain:
            if not reg.is_on(stack, p.name):
                continue   # disabled in etc/feeds.json: not asked
            ps = self._st.providers.get(p.name)
            if ps is not None and ps.next_try > now:
                continue
            out.append(p)
        return out

    def record(self, now, outcomes):
        """The cycle recorded from what each provider did (name -> Attempt); a provider missing did not answer."""
        return self.run(now, lambda p: outcomes.get(p.name) or
                        Attempt(False, "not asked (an earlier part failed or the cycle stopped)"))

    def note_partial(self, now, provider, backup, missing, answered, asked=0):
        """A241: after a cycle, the provider that answered left some symbols out: those went to backup (the next
        usable provider, "" when none could be asked), which answered `answered` of them. status.json gets "partial"
        ({provider, paid, backup, missing, answered, fail}); a free provider's partial answer is a WARN (warn).
        12/24: a paid partial of a few symbols is a WARN naming them; it is a FAIL (alerted provider_partial:<service>,
        error) when more than partial_warn_max(asked) are left out in one cycle (an outage), or a symbol no provider
        answered is unanswered PARTIAL_FAIL_RUNS cycles in a row. The streaks are in
        services/<service>/partial_streak.json, cleared by a cycle with nothing missing (call it with missing empty).
        asked: how many symbols the provider was asked (0: unknown, the share rule uses 2)"""
        streak_path = service_dir(self._prod_data, self._cfg.service) + "/partial_streak.json"
        if not missing:   # a whole answer: the streaks are over
            if os.path.exists(streak_path) and json_io.write_allowed(streak_path):
                try:
                    os.remove(streak_path)
                except OSError:
                    pass
            return
        p = self._cfg.find(provider)
        paid = bool(p is not None and p.paid)
        path = service_dir(self._prod_data, self._cfg.service) + "/status.json"
        status, _ = json_io.read_json(path)
        if not isinstance(status, dict):
            return
        # the symbols no provider answered, and for how many cycles in a row
        before, _ = json_io.read_json(streak_path)
        prev = before.get("unanswered") if isinstance(before, dict) else None
        prev = prev if isinstance(prev, dict) else {}
        streaks, stuck = {}, []
        for sym in missing:
            if sym in answered:
                continue
            v = prev.get(sym, 0)
            n = (int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0) + 1
            streaks[sym] = n
            if n >= PARTIAL_FAIL_RUNS:
                stuck.append(sym)
        json_io.atomic_write(streak_path, json.dumps({"unanswered": streaks, "time": cal.et_iso(now)},
                                                     separators=(",", ":")) + "\n")
        most = partial_warn_max(asked)
        wide = len(missing) > most
        fail = paid and (wide or bool(stuck))
        status["partial"] = {"provider": provider, "paid": paid, "backup": backup, "missing": list(missing),
                             "answered": list(answered), "fail": fail}
        json_io.atomic_write(path, json.dumps(status, separators=(",", ":")) + "\n")
        names = " ".join(missing[:10]) + (" ..." if len(missing) > 10 else "")
        if not paid:
            why = " (WARN)"
        elif wide:
            why = " (FAIL: paid partial, over %d left out)" % most
        elif stuck:
            why = " (FAIL: paid partial, unanswered %d cycles in a row: %s)" % (PARTIAL_FAIL_RUNS, " ".join(stuck))
        else:
            why = (" (WARN: a few left out; a FAIL when one stays unanswered %d cycles in a row or over %d are left out)"
                   % (PARTIAL_FAIL_RUNS, most))
        text = (self._cfg.service + ": " + provider + " left %d symbol(s) out (" % len(missing) + names + "); " +
                ("no backup could be asked" if not backup else backup + " answered %d" % len(answered)) + why)
        AlertLog(self._prod_data + "/var/alerts.jsonl").raise_("provider_partial:" + self._cfg.service,
                                                             "error" if fail else "warn", text, now)
        sys.stderr.write("provider chain " + text + "\n")

    def _save(self, now, rep):
        st, cfg = self._st, self._cfg
        prim = next((p for p in cfg.chain if p.name not in rep.disabled), cfg.primary())   # the first enabled one
        on_fb = st.mode == "fallback"
        status = {"schema": "service_status/1", "service": cfg.service, "updated": cal.et_iso(now), "ok": rep.ok,
                  "provider": st.current, "primary": prim.name, "on_fallback": on_fb,
                  "paid_fallback": on_fb and prim.paid, "last_ok": _iso_or_empty(st.last_ok),
                  "last_error": st.last_error}
        if cfg.poll_all():   # every provider asked each cycle: the failing ones, by name
            failed, paid_failed = [], []
            for p in cfg.chain:
                if p.name in rep.disabled:
                    continue   # not asked
                ps = st.providers.get(p.name)
                if ps is None or ps.failures_in_row == 0:
                    continue
                if not p.paid and st.mode == "primary":
                    continue   # a free backup not needed this cycle is not "failing"
                failed.append(p.name)
                if p.paid:
                    paid_failed.append(p.name)
            status["poll"] = "all"
            status["failed"] = failed
            status["paid_failed"] = paid_failed
        # only when a provider is disabled (etc/feeds.json), so the shape is unchanged otherwise
        if rep.disabled:
            status["disabled"] = list(rep.disabled)
        if rep.paid_disabled:
            status["paid_disabled"] = True
        if st.mode == "disabled":
            status["all_disabled"] = True
            status["primary"] = ""
        rep.status = status
        rep.level = level_of(status)
        d = service_dir(self._prod_data, cfg.service)
        json_io.atomic_write(d + "/status.json", json_io.dumps(status) + "\n")
        provs = {}
        for p in cfg.chain:
            ps = self._pstate(p.name)
            provs[p.name] = {"paid": p.paid, "disabled": p.name in rep.disabled,
                             "failures_in_row": ps.failures_in_row, "last_try": ps.last_try,
                             "last_ok": ps.last_ok, "last_fail": ps.last_fail, "next_try": ps.next_try,
                             "last_error": ps.last_error, "alert_day": ps.alert_day}
        chain = {"service": cfg.service, "updated": cal.et_iso(now), "mode": st.mode, "current": st.current,
                 "level": rep.level, "since_t": st.since, "last_ok_t": st.last_ok, "last_error": st.last_error,
                 "alert_day": st.alert_day, "paid_alert_day": st.paid_alert_day, "feeds_owner": "old_osa" if rep.held else "osa", "tried": rep.tried,
                 "providers": provs}
        json_io.atomic_write(d + "/chain.json", json_io.dump1(chain) + "\n")
        if rep.event:
            ev = {"time": cal.et_iso(now), "service": cfg.service, "event": rep.event, "provider": st.current,
                  "primary": prim.name, "paid_primary": prim.paid, "level": rep.level, "error": st.last_error}
            json_io.append_jsonl(d + "/events.jsonl", ev)
            sys.stderr.write("provider chain %s: %s (%s)%s%s\n" % (
                cfg.service, rep.event, rep.level, "" if not st.current else ", now on " + st.current,
                "" if not st.last_error else ": " + st.last_error))


def tag_records(records, provider):
    """The source tag on JSON records ("source": provider)"""
    for r in records:
        if isinstance(r, dict):
            r["source"] = provider


def feed_test_leftover(prod_data, service, status, osa_owns_now):
    """A service status written while osa_prod owned the feeds (a feed test, or a takeover since undone), read while osa_prod
    does not own them: "from the feed test at <updated>, not current", else "" (also whenever osa_prod owns the feeds now).
    Who owned the feeds at the write is the status's own "feeds_owner" when it has one, else its chain.json's."""
    if osa_owns_now or not isinstance(status, dict):
        return ""
    if isinstance(status.get("feeds_owner"), str):
        writer = status["feeds_owner"]
    else:
        chain, _ = json_io.read_json(service_dir(prod_data, service) + "/chain.json")
        writer = chain.get("feeds_owner", "") if isinstance(chain, dict) else ""
    if json_io.renamed_source(writer) != "osa":
        return ""
    at = status.get("updated", "")
    return "from the feed test at " + (at or "an unknown time") + ", not current"


# 12/24: a paid partial is a FAIL when a symbol stays unanswered this many cycles in a row, or more than
# partial_warn_max(asked) are left out in one cycle
PARTIAL_FAIL_RUNS = 2


def partial_warn_max(asked):
    return asked // 50 if asked // 50 > 2 else 2


class ServiceRow:
    def __init__(self, service):
        self.service = service
        self.provider = self.primary = self.updated = self.last_error = ""
        self.level = NONE
        self.ok = self.on_fallback = self.paid_fallback = False
        self.failed = []            # poll "all": the providers failing
        self.paid_disabled = False  # every paid provider disabled (FAIL)
        self.disabled = []          # the providers disabled in etc/feeds.json
        self.leftover = ""          # feed_test_leftover(): written while osa_prod owned the feeds, not current (HELD)
        self.partial = ""           # A241: "<provider> left N symbol(s) out ..." ("" = none)


def read_service_rows(prod_data):
    """Every service's status, for the readiness check and the cockpit: the data types, then any other service."""
    names = list(SERVICE_NAMES)
    more = []
    try:
        for e in os.scandir(prod_data + "/services"):
            if e.is_dir() and e.name not in names and os.path.exists(os.path.join(e.path, "status.json")):
                more.append(e.name)
    except OSError:
        pass
    names += sorted(more)
    out = []
    osa_owns = read_feeds_owner(prod_data).osa()
    for s in names:
        r = ServiceRow(s)
        j, _ = json_io.read_json(service_status_path(prod_data, s))
        if isinstance(j, dict):
            r.level = level_of(j)
            r.provider = j.get("provider", "")
            r.primary = j.get("primary", "")
            r.updated = j.get("updated", "")
            r.last_error = j.get("last_error", "")
            r.ok = j.get("ok", False)
            r.on_fallback = j.get("on_fallback", False)
            r.paid_fallback = j.get("paid_fallback", False)
            r.failed = [n for n in j.get("failed", []) if isinstance(n, str)] if isinstance(j.get("failed"), list) else []
            r.paid_disabled = j.get("paid_disabled", False)
            pt = j.get("partial")
            if isinstance(pt, dict):   # A241
                n = len(pt["missing"]) if isinstance(pt.get("missing"), list) else 0
                a = len(pt["answered"]) if isinstance(pt.get("answered"), list) else 0
                b = pt.get("backup", "") if isinstance(pt.get("backup"), str) else ""
                r.partial = (str(pt.get("provider", "")) + " left %d symbol(s) out, " % n +
                             ("no backup asked" if not b else "backup " + b + " answered %d" % a))
            r.disabled = ([d for d in j.get("disabled", []) if isinstance(d, str)]
                          if isinstance(j.get("disabled"), list) else [])
            # a status left from a feed test (osa_prod owned the feeds then, not now): HELD with a note, never a FAIL
            if r.level not in (NONE, DISABLED, HELD):
                r.leftover = feed_test_leftover(prod_data, s, j, osa_owns)
                if r.leftover:
                    r.level = HELD
        out.append(r)
    return out


def row_text(r):
    """one line for people"""
    t = r.service + " " + r.level
    off = ", ".join(r.disabled)
    tail = " (disabled: " + off + ")" if off else ""
    if r.level == NONE:
        return t + " (no status yet)"
    if r.level == DISABLED:
        return t + ": every provider is disabled in etc/feeds.json (" + off + "): not used"
    if r.level == HELD:
        if r.leftover:
            return (t + " (" + r.leftover + "; old_osa owns the feeds" +
                    ("; its last error: " + r.last_error if r.last_error else "") + ")")
        return t + " (old_osa owns the feeds)"
    if r.level == PASS:
        return t + " on " + r.provider + tail
    if r.ok and not r.on_fallback and not r.failed and not r.paid_disabled and r.partial:
        return t + " on " + r.provider + ": " + r.partial + tail
    if r.paid_disabled:
        return t + ": every paid provider is disabled (" + off + ")" + (", on free " + r.provider if r.provider else "")
    if not r.ok:
        return t + ": no provider answered (" + r.last_error + ")"
    if r.failed:
        return t + ": " + ", ".join(r.failed) + " failing, others answered (" + r.last_error + ")"
    return (t + ": on backup " + r.provider + ", " + ("paid " if r.paid_fallback else "") + "primary " + r.primary +
            " down (" + r.last_error + ")")

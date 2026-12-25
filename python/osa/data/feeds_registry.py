# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""feeds_registry: the one registry of every provider of the three API stacks, and whether each is in use; the twin
of the engine's osa_prod/cpp/src/data/feeds_registry.cpp (docs/data_providers.md "The feeds registry").

  stack   market   the market data chains of etc/providers.json, their supplements, the list builders' reads
          news     the news chain and its supplements, and the mailbox source
          broker   the broker accounts

The file is etc/feeds.json (schema feeds/1): one entry per provider, {"stack", "name", "enabled", "reason",
"changed"}. The repo's copy is the catalog: every provider once, all enabled. `osa feeds enable|disable` writes
$OSA_PUBLIC_DATA/etc/feeds.json (atomically, the whole list) and records each change in the audit trail; an entry
there wins over the repo's. The loader refuses unknown keys, a stack outside the three, a provider the catalog does
not list, a name twice, a disabled entry without a reason, a bad date, and a host in the reason. A bad data folder
copy keeps the last good registry and is reported.

Every reader re-reads the files when their mtime, size or inode changed (no restart). A disabled provider is skipped
in its chain without a try (not a fallback, not a FAIL), not probed, shown DISABLED (not failed) in `osa ready` and
`osa_services providers check`, and never given its key (a key record whose every feed is disabled is not loaded).
Disabling the last enabled paid provider of a chain (or the last broker) is a FAIL: the CLI warns and raises the
alert feeds_paid_disabled:<chain>, and the chain raises it again once a day while it runs on free providers only.

Provider names only: no host, no key."""
import os
import re

from osa.calendar import market as cal
from osa.core import json_io

STACKS = ("market", "news", "broker")
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def feed_stacks():
    return list(STACKS)


def feed_stack_of(service_or_type):
    """news and news_<source> are news; every other data type (and the job services built on them) is market"""
    s = service_or_type
    return "news" if s == "news" or s.startswith("news_") else "market"


class FeedEntry:
    def __init__(self, stack="", name="", enabled=True, reason="", changed=""):
        self.stack, self.name, self.enabled, self.reason, self.changed = stack, name, enabled, reason, changed

    def id(self):
        return self.stack + "/" + self.name

    def to_json(self):
        return {"stack": self.stack, "name": self.name, "enabled": self.enabled, "reason": self.reason,
                "changed": self.changed}

    def copy(self):
        return FeedEntry(self.stack, self.name, self.enabled, self.reason, self.changed)


_GOOD_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_HAS_HOST = re.compile(r"(://)|(\b[a-z0-9-]+\.(com|net|io|org|markets|app|co|us)\b)", re.I)


def _credential_key(k):
    l = k.lower()
    return any(w in l for w in ("key", "secret", "token", "password", "passwd", "auth"))


def _printable(s):
    return all(not (ord(c) < 0x20 or ord(c) == 0x7f) for c in s)


def _unknown(where, k):
    return where + "." + k + (": credential keys are refused (keys live in the key store)" if _credential_key(k)
                              else ": unknown key")


def load_feeds(f, catalog=None):
    """(entries or None, errs): check a feeds/1 file. catalog: the repo's entries (every entry of the file must be
    one of them); None when the file is the catalog itself."""
    errs, got = [], []
    if not isinstance(f, dict):
        return None, ["feeds: not a JSON object"]
    for k in f:
        if k not in ("schema", "description", "feeds"):
            errs.append(_unknown("feeds", k))
    if f.get("schema") != "feeds/1":
        errs.append('feeds.schema: must be "feeds/1"')
    if "description" in f and not isinstance(f["description"], str):
        errs.append("feeds.description: must be text")
    if not isinstance(f.get("feeds"), list):
        errs.append("feeds.feeds: missing (a list of {stack, name, enabled, reason, changed})")
        return None, errs
    seen = set()
    cat = {e.id() for e in catalog} if catalog is not None else set()
    for i, x in enumerate(f["feeds"]):
        w = "feeds[%d]" % i
        if not isinstance(x, dict):
            errs.append(w + ": must be an object")
            continue
        bad = False
        for k in x:
            if k not in ("stack", "name", "enabled", "reason", "changed"):
                errs.append(_unknown(w, k))
                bad = True
        e = FeedEntry()
        if not isinstance(x.get("stack"), str) or x["stack"] not in STACKS:
            errs.append(w + ".stack: required, market, news or broker")
            continue
        e.stack = x["stack"]
        if not isinstance(x.get("name"), str) or not _GOOD_NAME.match(x["name"]):
            errs.append(w + ".name: required, [a-z][a-z0-9_]* (a provider name, never a host)")
            continue
        e.name = x["name"]
        w = "feeds[" + e.id() + "]"
        if not isinstance(x.get("enabled"), bool):
            errs.append(w + ".enabled: required, true or false")
            bad = True
        else:
            e.enabled = x["enabled"]
        if "reason" in x:
            if not isinstance(x["reason"], str):
                errs.append(w + ".reason: must be text")
                bad = True
            else:
                e.reason = x["reason"]
                if len(e.reason.encode("utf-8")) > 200 or not _printable(e.reason):
                    errs.append(w + ".reason: one line of at most 200 characters")
                    bad = True
                elif _HAS_HOST.search(e.reason):
                    errs.append(w + ".reason: names a host (provider names only, no host names in config)")
                    bad = True
        if not e.enabled and not e.reason.strip(" \t"):
            errs.append(w + ".reason: required when disabled (why the feed is no longer used)")
            bad = True
        ch = x.get("changed")
        d = cal.parse_date(ch) if isinstance(ch, str) else None
        if d is None or cal.iso(d) != ch:
            errs.append(w + ".changed: required, a date YYYY-MM-DD")
            bad = True
        else:
            e.changed = ch
        if e.id() in seen:
            errs.append(w + ": listed twice")
            bad = True
        seen.add(e.id())
        if catalog is not None and e.id() not in cat:
            errs.append(w + ": unknown provider (not in the repo's etc/feeds.json catalog)")
            bad = True
        if not bad:
            got.append(e)
    if errs:
        return None, errs
    return got, []


def _mark_of(path):
    try:
        st = os.stat(path) if path else None
    except OSError:
        st = None
    if st is None:
        return (False, 0, 0, 0)
    return (True, st.st_mtime_ns, st.st_size, st.st_ino)


class FeedsRegistry:
    def __init__(self, prod_data, repo_dir):
        self.prod_data, self.repo = prod_data, repo_dir
        self._repo_mark = self._data_mark = None
        self._first = True
        self._cat, self._data, self._eff = [], [], []
        self._repo_error = self._data_error = self._error = ""
        self._loads = 0

    def data_path(self):
        return os.path.join(self.prod_data, "etc", "feeds.json") if self.prod_data else ""

    def repo_path(self):
        return os.path.join(self.repo, "etc", "feeds.json")

    def refresh(self):
        """re-read the files when their mtime, size or inode changed; True when anything was (re)loaded"""
        rm, dm = _mark_of(self.repo_path()), _mark_of(self.data_path())
        repo_changed = self._first or rm != self._repo_mark
        data_changed = self._first or dm != self._data_mark or repo_changed
        if not repo_changed and not data_changed:
            return False
        self._first = False
        if repo_changed:
            self._repo_mark = rm
            j, why = json_io.read_json(self.repo_path())
            if why:
                self._repo_error = self.repo_path() + ": " + why + " (no catalog: every provider counts as enabled)"
                self._cat = []
            else:
                c, errs = load_feeds(j)
                if errs:
                    self._repo_error = self.repo_path() + " refused: " + errs[0]
                    self._cat = []
                else:
                    self._repo_error = ""
                    self._cat = c
        if data_changed:
            self._data_mark = dm
            if not dm[0]:
                self._data, self._data_error = [], ""
            else:
                j, why = json_io.read_json(self.data_path())
                if why:
                    self._data_error = self.data_path() + ": " + why + " (the last good registry is kept)"
                else:
                    d, errs = load_feeds(j, self._cat)
                    if errs:
                        self._data_error = (self.data_path() + " refused: " + errs[0] +
                                            (" (+%d more)" % (len(errs) - 1) if len(errs) > 1 else "") +
                                            " (the last good registry is kept)")
                    else:
                        self._data_error = ""
                        self._data = d   # the last good copy (kept when a later one is refused)
        self._loads += 1
        self._rebuild()
        return True

    def _rebuild(self):
        over = {e.id(): e for e in self._data}
        self._eff = [over.get(c.id(), c) for c in self._cat]
        self._error = self._repo_error
        if self._data_error:
            self._error += ("; " if self._error else "") + self._data_error

    def find(self, stack, name):
        for e in self._eff:
            if e.stack == stack and e.name == name:
                return e
        return None

    def enabled(self, stack, name):
        """(enabled, why): a provider the catalog does not list is enabled; why: "<reason> (since <changed>)" """
        e = self.find(stack, name)
        if e is None or e.enabled:
            return True, ""
        return False, e.reason + " (since " + e.changed + ")"

    def is_on(self, stack, name):
        return self.enabled(stack, name)[0]

    def entries(self):
        return list(self._eff)

    def catalog(self):
        return list(self._cat)

    def error(self):
        return self._error

    def loads(self):
        return self._loads


def default_repo():
    return REPO


_cache = {}


def feeds_now(prod_data, repo_dir=""):
    """the registry of a data folder (one cached per data folder and repo), refreshed on every call"""
    repo = repo_dir or default_repo()
    key = (prod_data, repo)
    r = _cache.get(key)
    if r is None:
        r = _cache[key] = FeedsRegistry(prod_data, repo)
    r.refresh()
    return r


def feed_enabled(prod_data, stack, name, repo_dir=""):
    """(enabled, why) of <stack>/<name> now"""
    return feeds_now(prod_data, repo_dir).enabled(stack, name)


def probe_skip(prod_data, service, provider):
    """(True, "disabled: ...") when the provider of that data type is disabled, so the probe does not ask it"""
    on, why = feed_enabled(prod_data, feed_stack_of(service), provider)
    return (False, "") if on else (True, "disabled: " + why)


class PaidGap:
    def __init__(self, stack="", chain=""):
        self.stack, self.chain = stack, chain
        self.paid = []
        self.free_left = False

    def text(self):
        p = ", ".join(self.paid)
        if self.stack == "broker":
            return "every broker account is disabled (" + p + ")"
        return self.chain + ": every paid provider is disabled (" + p + ")" + (
            ", the chain runs on free providers only" if self.free_left else
            ", and every free one: the data type is not fetched")


def paid_gaps(pc_cfg, reg):
    """the chains (and the broker stack) whose every paid provider is disabled"""
    out = []
    for name in sorted(pc_cfg.services):
        c = pc_cfg.services[name]
        stack = feed_stack_of(name)
        g = PaidGap(stack, name)
        paid_on = False
        for p in c.chain:
            on = reg.is_on(stack, p.name)
            if p.paid:
                g.paid.append(p.name)
                paid_on = paid_on or on
            else:
                g.free_left = g.free_left or on
        if g.paid and not paid_on:
            out.append(g)
    b = PaidGap("broker", "broker")
    any_on = False
    for e in reg.entries():
        if e.stack == "broker":
            b.paid.append(e.name)
            any_on = any_on or e.enabled
    if b.paid and not any_on:
        out.append(b)
    return out


def resolve_feed(reg, name):
    """(entry, "") for "<provider>" or "<stack>/<provider>", else (None, why: unknown or ambiguous)"""
    hits = [e for e in reg.entries() if (e.id() == name if "/" in name else e.name == name)]
    if not hits:
        return None, "unknown provider " + name + " (not in etc/feeds.json; `osa feeds list` shows them)"
    if len(hits) > 1:
        return None, name + " is in more than one stack: say" + "".join(" " + h.id() for h in hits)
    return hits[0].copy(), ""


class FeedChange:
    def __init__(self):
        self.before = self.after = None
        self.changed = False   # False: it already was so (nothing written)
        self.path = ""


def set_feed(prod_data, repo_dir, name, enable, reason, day):
    """(FeedChange, "") or (None, why): the change, written atomically to $OSA_PUBLIC_DATA/etc/feeds.json (the
    whole list) under a lock"""
    out = FeedChange()
    if not prod_data:
        return None, "$OSA_PUBLIC_DATA is not set"
    if not enable and not (reason or "").strip(" \t"):
        return None, "disable needs --reason TEXT (why the feed is no longer used)"
    box = {"why": "", "ok": False}

    def change():
        reg = FeedsRegistry(prod_data, repo_dir or default_repo())
        reg.refresh()
        if not reg.catalog():
            box["why"] = "no catalog: " + reg.error()
            return
        if reg.error() and reg.data_path() in reg.error():
            box["why"] = "the data root's etc/feeds.json is refused, fix it first: " + reg.error()
            return
        e, why = resolve_feed(reg, name)
        if e is None:
            box["why"] = why
            return
        out.before = e.copy()
        out.path = reg.data_path()
        if e.enabled == enable and (enable or e.reason == reason):
            out.after = e
            box["ok"] = True   # already so: nothing written
            return
        e.enabled = enable
        e.reason = "" if enable else reason
        e.changed = day
        all_ = [e if x.id() == e.id() else x for x in reg.entries()]
        f = {"schema": "feeds/1",
             "description": "The feeds registry of this data root (docs/data_providers.md \"The feeds registry\"): "
                            "written by `osa feeds enable|disable`, every change in the audit trail. It wins over the "
                            "repo's etc/feeds.json.",
             "feeds": [x.to_json() for x in all_]}
        _, errs = load_feeds(f, reg.catalog())   # the new file must load against the catalog first
        if errs:
            box["why"] = "refused: " + errs[0]
            return
        ok, w = json_io.atomic_write(out.path, json_io.dump1(f) + "\n")
        if not ok:
            box["why"] = "cannot write " + out.path + ": " + w
            return
        out.after = e
        out.changed = True
        box["ok"] = True

    locked, lwhy = json_io.with_lock(os.path.join(prod_data, "etc", "feeds.json"), change)
    if not locked:
        return None, box["why"] or "cannot lock etc/feeds.json: " + lwhy
    if not box["ok"]:
        return None, box["why"]
    return out, ""

# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""rate_limit: the shared rate limiter of the rate-limited providers, the twin of the engine's
osa_prod/cpp/src/data/rate_limit.cpp (docs/data_providers.md "Rate limits").

The limits are settings: etc/rate_limits.json in the data folder, else the repo's (provider names only, no hosts, no
keys). One entry per provider, named by its domain label (the part of a request's host before its top-level domain:
elite.<name>.com and <name>.com are one provider). The state is shared through one file per provider:

  $OSA_PUBLIC_DATA/var/rate_limits/<name>.json        {"next_at", "blocked_until", "strikes", "last_http", ...}
  $OSA_PUBLIC_DATA/var/rate_limits/<name>.json.lock   the lock every reader and writer holds

  - spacing: a request waits until next_at; taking the slot moves next_at to now + min_interval_sec;
  - a 429 blocks the provider for every caller until blocked_until: Retry-After (seconds or an HTTP date), else a
    block length the answer's body names ("try again in 60 seconds"), else backoff_base_sec * 2^(strikes-1) up to
    backoff_cap_sec;
  - after the block the 429'd request is sent again, at most retries_after_block times;
  - a wait that would pass the deadline or max_wait_sec is not started ("rate limited: ...").

This module sends nothing: the twin's own feed (osa.data.feeds.transport) takes each request's slot here before it
sends, so a provider with an entry is spaced and blocked by these limits; a provider with none keeps the feed's
per-host floor and the etc/providers.json rest after a 429."""
import calendar as _cal
import json
import math
import os
import re
import time

from osa.calendar import market as cal
from osa.core import json_io


class HostLimit:
    def __init__(self, name="", min_interval_sec=2.0, backoff_base_sec=60, backoff_cap_sec=900, retries_after_block=0,
                 max_wait_sec=900):
        self.name = name
        self.min_interval_sec = min_interval_sec
        self.backoff_base_sec = backoff_base_sec
        self.backoff_cap_sec = backoff_cap_sec
        self.retries_after_block = retries_after_block
        self.max_wait_sec = max_wait_sec


class RateLimits:
    def __init__(self):
        self.hosts = {}

    def find(self, name):
        return self.hosts.get(name)


_NAME = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
_KEYS = {"min_interval_sec", "backoff_base_sec", "backoff_cap_sec", "retries_after_block", "max_wait_sec", "rate_per_min",
         "note"}


def _secs(s):
    return "%.1f" % s if s < 10 else "%.0f" % s


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_rate_limits(j):
    """(RateLimits, errs): "schema": "rate_limits/1"; unknown keys, bad names and out-of-range values are refused"""
    out, errs = RateLimits(), []
    if not isinstance(j, dict):
        return out, ["not a JSON object"]
    for k in j:
        if k not in ("schema", "description", "providers"):
            errs.append("unknown key " + k)
    if j.get("schema") != "rate_limits/1":
        errs.append("schema must be rate_limits/1")
    if not isinstance(j.get("providers"), dict):
        errs.append("providers must be an object")
        return out, errs
    for n, p in j["providers"].items():
        if not _NAME.match(n):
            errs.append("provider name " + n + ": a domain label ([a-z][a-z0-9-]*), never a host")
            continue
        if not isinstance(p, dict):
            errs.append(n + ": not an object")
            continue
        h, ok = HostLimit(n), True
        for k in p:
            if k not in _KEYS:
                errs.append(n + ": unknown key " + k)
                ok = False

        def num(k, lo, hi, dflt):
            nonlocal ok
            if k not in p:
                return dflt
            v = p[k]
            if not _is_num(v) or v < lo or v > hi:
                errs.append("%s: %s must be a number in [%s, %s]" % (n, k, _secs(lo), _secs(hi)))
                ok = False
                return dflt
            return float(v)

        def inum(k, lo, hi, dflt):
            nonlocal ok
            if k not in p:
                return dflt
            v = p[k]
            if not _is_int(v) or v < lo or v > hi:
                errs.append("%s: %s must be an integer in [%d, %d]" % (n, k, lo, hi))
                ok = False
                return dflt
            return v

        h.min_interval_sec = num("min_interval_sec", 0, 600, h.min_interval_sec)
        if "rate_per_min" in p:   # N requests a minute, spaced evenly (60 / N s apart)
            rpm = num("rate_per_min", 0.1, 6000, 0.0)
            if "min_interval_sec" in p:
                errs.append(n + ": rate_per_min or min_interval_sec, not both")
                ok = False
            elif rpm > 0:
                h.min_interval_sec = 60.0 / rpm
        h.backoff_base_sec = inum("backoff_base_sec", 1, 3600, h.backoff_base_sec)
        h.backoff_cap_sec = inum("backoff_cap_sec", 1, 86400, h.backoff_cap_sec)
        h.retries_after_block = inum("retries_after_block", 0, 10, h.retries_after_block)
        h.max_wait_sec = inum("max_wait_sec", 0, 7200, h.max_wait_sec)
        if h.backoff_cap_sec < h.backoff_base_sec:
            errs.append(n + ": backoff_cap_sec below backoff_base_sec")
            ok = False
        if ok:
            out.hosts[n] = h
    return out, errs


def load_rate_limits_file(path):
    j, why = json_io.read_json(path)
    if why:
        return RateLimits(), [path + ": " + why]
    return parse_rate_limits(j)


def rate_limits_path(prod_data, repo_dir):
    p = os.path.join(prod_data, "etc", "rate_limits.json") if prod_data else ""
    if p and os.path.exists(p):
        return p
    return os.path.join(repo_dir, "etc", "rate_limits.json")


def rate_state_dir(prod_data):
    return os.path.join(prod_data, "var", "rate_limits")


def url_host(url):
    s = url.find("://")
    b = 0 if s < 0 else s + 3
    m = re.search(r"[/?#]", url[b:])
    h = url[b:] if m is None else url[b:b + m.start()]
    at = h.rfind("@")
    if at >= 0:
        h = h[at + 1:]
    colon = h.find(":")
    if colon >= 0:
        h = h[:colon]
    return h.lower()


def domain_label(host):
    """ "a.b.invalid" -> "b", "b.io" -> "b", "" when none """
    last = host.rfind(".")
    if last <= 0:
        return ""
    prev = host.rfind(".", 0, last)
    return host[prev + 1:last]


def parse_retry_after(value, now):
    """Retry-After: delta seconds or an HTTP date -> seconds from now; -1 when absent or unreadable"""
    v = (value or "").strip()
    if not v:
        return -1
    if v.isdigit() and v.isascii():
        return 86400 if len(v) > 6 else min(int(v), 86400)
    try:
        t = time.strptime(v, "%a, %d %b %Y %H:%M:%S GMT")
    except ValueError:
        return -1
    d = math.ceil(_cal.timegm(t) - now)
    return 0 if d <= 0 else int(min(d, 86400))


_BODY_BLOCK = re.compile(r"(blocked|try again in|retry after|retry in|wait)\D{0,20}?(\d{1,5})\s*"
                         r"(s|sec|secs|second|seconds|m|min|mins|minute|minutes)\b", re.I)


def parse_body_block(body):
    """a block length a 429 body names ("blocked 60 s", "try again in 2 minutes"); -1 none"""
    m = _BODY_BLOCK.search((body or "")[:4096])
    if not m:
        return -1
    n = int(m.group(2))
    if m.group(3).lower().startswith("m"):
        n *= 60
    return min(n, 86400)


def when(t):
    """a UTC time as "<ET time> ET" (the limiter's messages)"""
    return cal.et_iso(int(math.ceil(t))) + " ET"


_when = when


class LimiterState:
    def __init__(self):
        self.next_at = self.blocked_until = self.last_429_at = 0.0
        self.strikes = self.last_http = 0
        self.reason = ""


def _read_state(path):
    s = LimiterState()
    j, why = json_io.read_json(path)
    if why or not isinstance(j, dict):
        return s
    s.next_at = float(j.get("next_at", 0.0) or 0.0)
    s.blocked_until = float(j.get("blocked_until", 0.0) or 0.0)
    s.last_429_at = float(j.get("last_429_at", 0.0) or 0.0)
    s.strikes = int(j.get("strikes", 0) or 0)
    s.last_http = int(j.get("last_http", 0) or 0)
    s.reason = j.get("reason", "") if isinstance(j.get("reason"), str) else ""
    return s


def _write_state(path, s):
    j = {"schema": "rate_limit_state/1", "next_at": s.next_at, "blocked_until": s.blocked_until,
         "last_429_at": s.last_429_at, "strikes": s.strikes, "last_http": s.last_http, "reason": s.reason}
    if s.blocked_until > 0:
        j["blocked_until_et"] = _when(s.blocked_until)
    json_io.atomic_write(path, json.dumps(j, separators=(",", ":")) + "\n")


def _locked(path, fn):
    """fn() under the provider's lock file (json_io.with_lock; a folder that cannot be written: best effort in this
    process, and the state is not kept)"""
    box = {}
    ok, _ = json_io.with_lock(path, lambda: box.update(v=fn()))
    return box["v"] if ok else fn()


class HostLimiter:
    """One provider's shared state. clock: UTC seconds (tests: a fake clock); sleep: waits that many seconds."""

    def __init__(self, state_dir, lim, clock=None, sleep=None):
        self.dir, self.lim = state_dir, lim
        self.clock = clock or time.time
        self.sleep = sleep or (lambda s: time.sleep(s) if s > 0 else None)

    def path(self):
        return os.path.join(self.dir, self.lim.name + ".json")

    def state(self):
        return _locked(self.path(), lambda: _read_state(self.path()))

    def acquire(self, deadline=0.0):
        """(True, "", waited) with the slot taken, else (False, "rate limited: ...", waited)"""
        start, slept = self.clock(), 0.0
        while True:
            box = {}

            def take():
                s = _read_state(self.path())
                now = self.clock()
                target = max(s.next_at, s.blocked_until)
                box.update(s=s, target=target, got=False)
                if target <= now:
                    s.next_at = now + self.lim.min_interval_sec
                    _write_state(self.path(), s)
                    box["got"] = True

            _locked(self.path(), take)
            if box["got"]:
                return True, "", slept
            s, target = box["s"], box["target"]
            blocked = s.blocked_until >= target and s.blocked_until > 0
            what = (self.lim.name + " blocked until " + _when(s.blocked_until) + (" (" + s.reason + ")" if s.reason else "")
                    if blocked else "%s spacing (%s s between requests)" % (self.lim.name, _secs(self.lim.min_interval_sec)))
            if deadline > 0 and target > deadline:
                return False, ("rate limited: " + what + "; the wait ends after this job's deadline " + _when(deadline)
                               + ", request not sent"), slept
            if self.lim.max_wait_sec > 0 and target - start > self.lim.max_wait_sec:
                return False, ("rate limited: %s; the wait is over max_wait_sec %d s, request not sent"
                               % (what, self.lim.max_wait_sec)), slept
            d = target - self.clock()
            if d > 0:
                self.sleep(d)
                slept += d

    def record(self, status, block_sec=-1):
        """a 429 sets blocked_until for every caller and returns it; any other answer below 500 clears the count"""
        box = {"until": 0.0}

        def rec():
            s = _read_state(self.path())
            now = self.clock()
            if status == 429:
                s.strikes += 1
                if block_sec >= 0:
                    b = block_sec
                else:
                    b = int(min(self.lim.backoff_cap_sec, self.lim.backoff_base_sec * 2.0 ** min(s.strikes - 1, 20)))
                b = max(b, 1)
                s.blocked_until = max(s.blocked_until, now + b)
                s.next_at = max(s.next_at, s.blocked_until)
                s.last_429_at = now
                s.last_http = 429
                s.reason = "HTTP 429, " + ("the provider asked %d s" % b if block_sec >= 0
                                           else "backoff %d s (429 #%d in a row)" % (b, s.strikes))
                box["until"] = s.blocked_until
                _write_state(self.path(), s)
            elif 0 < status < 500 and (s.strikes != 0 or s.last_http != status):
                s.strikes = 0
                s.last_http = status
                _write_state(self.path(), s)

        _locked(self.path(), rec)
        return box["until"]


def job_deadline(margin_sec=15.0, environ=None):
    """a manager job's deadline: $OSA_JOB_DEADLINE (UTC s) less margin_sec; 0 none"""
    v = (os.environ if environ is None else environ).get("OSA_JOB_DEADLINE", "")
    try:
        d = float(v)
    except ValueError:
        return 0.0
    return d - margin_sec if d > 0 else 0.0


def load_live_limits(prod_data, repo_dir, note=None):
    """the limits of rate_limits_path (a bad data folder copy: the repo's file, else none), noting why"""
    p = rate_limits_path(prod_data, repo_dir)
    lim, errs = load_rate_limits_file(p)
    if not errs:
        return lim
    if note:
        note("rate limits refused (%s): %s" % (p, " ".join(e + ";" for e in errs)))
    repo = os.path.join(repo_dir, "etc", "rate_limits.json")
    if p != repo:
        lim, errs = load_rate_limits_file(repo)
        if not errs:
            if note:
                note("rate limits: using " + repo)
            return lim
    if note:
        note("rate limits: no usable file, requests are not spaced")
    return RateLimits()

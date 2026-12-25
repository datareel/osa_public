# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The cores of a data root and their configs. A core's config is picked up on the next model cycle, never by a
restart: at the start of every cycle begin_cycle() reads each <root>/cores/<name>/core.json and compares its content
hash with the one last seen.
  changed + valid    the new config is swapped in for this cycle; every changed key (old, new) is logged
  changed + invalid  the core keeps its last good config; the reason is logged and shown in its status
  enabled / disabled / added / removed   applied the same way, on the next cycle
Every applied change and every refusal goes to cores/<name>/var/config_journal.jsonl, and the core's state to
cores/<name>/var/status.json.

The twin is virtual only: a core.json with run_mode paper or live is refused (the engine's live gate is not here)."""
import json
import os
import time
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core.json_io import append_jsonl, atomic_write, read_json
from osa.settings.settings import CoreConfig, load_core_config
from osa.trading import audit_hooks as audit

from .ai_memory import strict_loads

VIRTUAL_ONLY = "run_mode %s is not in the public twin (virtual only)"


def content_hash(data):
    """FNV-1a 64 over the file's bytes."""
    h = 1469598103934665603
    for c in data:
        h ^= c
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h


def _flatten(j, prefix, out):
    if isinstance(j, dict) and j:
        for k in j:
            _flatten(j[k], k if not prefix else prefix + "." + k, out)
    else:
        out[prefix] = j


def _json_eq(a, b):
    """Equality as the engine's JSON compares (numbers by value; a bool is never a number)."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_eq(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_eq(x, y) for x, y in zip(a, b))
    num = (int, float)
    if isinstance(a, num) and isinstance(b, num) and not isinstance(a, bool) and not isinstance(b, bool):
        return a == b
    return type(a) is type(b) and a == b


def config_diff(old_file, new_file):
    """The changed keys between two core.json files, flattened ("settings.max_shares"): [{key, old, new}], sorted."""
    a, b = {}, {}
    if isinstance(old_file, dict):
        _flatten(old_file, "", a)
    if isinstance(new_file, dict):
        _flatten(new_file, "", b)
    out = []
    for k in sorted(set(a) | set(b)):
        o, n = a.get(k), b.get(k)
        if not _json_eq(o, n):
            out.append({"key": k, "old": o, "new": n})
    return out


@dataclass
class CoreState:
    cfg: CoreConfig = field(default_factory=CoreConfig)   # the last good config (the one in use)
    json: object = None
    good_hash: int = 0
    good: bool = False
    seen_hash: int = 0
    mtime_ns: int = 0
    refused: str = ""
    applied_at: str = ""


@dataclass
class Change:
    core: str = ""
    action: str = ""      # started | updated | refused | stopped | disabled
    detail: str = ""
    changes: list = field(default_factory=list)


class CoreHost:
    def __init__(self, root, write_files=True):
        self._root = root
        self.write = write_files
        self._cores = {}
        self._owner = None   # A210: (name, CoreState) -> bool; None: every core

    def set_owner(self, owner):
        """A210: a group manager (osa manager --group rules|ai) writes the config journal, the status file and the
        config audit events of the cores it runs only; every core is still read (cores() stays the full map)."""
        self._owner = owner

    def owned(self, name):
        if self._owner is None:
            return True
        st = self._cores.get(name)
        return st is not None and bool(self._owner(name, st))

    def root(self):
        return self._root

    def cores(self):
        return self._cores

    def core(self, name):
        return self._cores.get(name)

    def running(self):
        """Enabled cores with a good config."""
        return [k for k in sorted(self._cores) if self._cores[k].good and self._cores[k].cfg.enabled]

    def production(self):
        """cores/registry.json "production" ("" when none)."""
        j, _ = read_json(os.path.join(self._root, "cores", "registry.json"))
        return j["production"] if isinstance(j, dict) and isinstance(j.get("production"), str) else ""

    def _log(self, name, c, now, cycle):
        if not self.owned(name):
            return   # A210: the other group's manager logs it
        audit.config_change(name, c.action, c.detail, c.changes, now)
        if not self.write:
            return
        append_jsonl(os.path.join(self._root, "cores", name, "var", "config_journal.jsonl"),
                     {"type": "config", "time": cal.et_iso(now), "cycle": cycle, "action": c.action,
                      "detail": c.detail, "changes": c.changes})

    def _status(self, name, now):
        if not self.write or not self.owned(name):
            return
        st = self._cores[name]
        s = {"core": name, "checked_at": cal.et_iso(now), "config_ok": not st.refused, "config_error": st.refused,
             "running": st.good and st.cfg.enabled, "enabled": st.good and st.cfg.enabled,
             "hash": "%016x" % st.good_hash if st.good else "", "applied_at": st.applied_at, "mtime_ns": st.mtime_ns}
        atomic_write(os.path.join(self._root, "cores", name, "var", "status.json"),
                     json.dumps(s, indent=2, sort_keys=True, ensure_ascii=False) + "\n")

    def rescan(self):
        return self.begin_cycle(int(time.time()), "rescan")

    def begin_cycle(self, now, cycle=""):
        """The start of a model cycle: pick up every changed core.json. The changes, in core name order."""
        ch = []
        seen = set()
        base = os.path.join(self._root, "cores")
        try:
            names = sorted(os.listdir(base))
        except OSError:
            names = []
        for name in names:
            folder = os.path.join(base, name)
            if not os.path.isdir(folder):
                continue
            path = os.path.join(folder, "core.json")
            try:
                with open(path, "rb") as f:
                    data = f.read()
                mtime = os.stat(path).st_mtime_ns
            except OSError:
                continue
            seen.add(name)
            st = self._cores.setdefault(name, CoreState())
            st.mtime_ns = mtime
            h = content_hash(data)
            if h == st.seen_hash and (st.good or st.refused):
                continue
            st.seen_hash = h
            try:
                j = strict_loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                j, cfg, errs = None, None, ["core.json is not valid JSON"]
            else:
                cfg, errs = load_core_config(j)
            if cfg is not None and cfg.name != name:
                cfg, errs = None, ['name "%s" is not the folder name "%s"' % (cfg.name, name)]
            if cfg is not None and cfg.run_mode != "virtual":
                cfg, errs = None, [VIRTUAL_ONLY % cfg.run_mode]
            if cfg is None:
                why = "; ".join(errs)
                st.refused = why
                c = Change(name, "refused", why + (" (keeps its last good config)" if st.good else " (not started)"))
                self._log(name, c, now, cycle)
                self._status(name, now)
                ch.append(c)
                continue
            if st.good and h == st.good_hash:   # back to the file in use after a refused edit
                st.refused = ""
                self._status(name, now)
                continue
            was_running = st.good and st.cfg.enabled
            c = Change(name, "", "", config_diff(st.json if st.good else {}, j))
            if cfg.enabled and not was_running:
                c.action = "started"
            elif not cfg.enabled and was_running:
                c.action, c.detail = "stopped", "disabled"
            elif not cfg.enabled:
                c.action = "disabled"
            else:
                c.action, c.detail = "updated", "applied on this cycle"
            st.cfg, st.json, st.good, st.good_hash, st.refused = cfg, j, True, h, ""
            st.applied_at = cal.et_iso(now)
            self._log(name, c, now, cycle)
            self._status(name, now)
            ch.append(c)
        for name in sorted(self._cores):
            if name not in seen:
                st = self._cores.pop(name)
                if st.good and st.cfg.enabled:
                    ch.append(Change(name, "stopped", "removed"))
        return ch

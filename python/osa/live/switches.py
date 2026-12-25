# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The operator's kill switch, kept under <data>/brokers (the engine's broker_switches, without a broker):

  HALT              While it is there no core opens a new entry (orders that lower the risk, stops, targets, exits,
                    flattens and cancels still go) and the working entries are cancelled each cycle (the manager's
                    entry guard "halt", the hold cores' HALT). set_halt writes it with no confirmation (stopping never
                    waits); clear_halt needs confirm "RESUME". An unreadable brokers/ counts as halted.
  broker_log.jsonl  one line per halt / resume (the engine also logs each order attempt here; the twin sends none).

Nothing here makes a broker call."""
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import is_int
from osa.trading import audit_hooks  # noqa: F401 (the audit module's quiet scopes)


def brokers_dir(root):
    return os.path.join(root, "brokers")


def halt_path(root):
    return os.path.join(brokers_dir(root), "HALT")


def broker_log_path(root):
    return os.path.join(brokers_dir(root), "broker_log.jsonl")


def halt_on(root):
    """(on, why). An empty root, an unreadable brokers folder or one that is not a folder count as halted."""
    if not root:
        return True, "no data folder"
    d = brokers_dir(root)
    try:
        st = os.stat(d)
    except FileNotFoundError:
        st = None
    except OSError:
        return True, "can't read " + d
    if st is not None and not os.path.isdir(d):
        return True, d + " is not a folder"
    p = halt_path(root)
    try:
        os.stat(p)
    except FileNotFoundError:
        return False, ""
    except OSError:
        return True, "can't read " + p
    j, _ = json_io.read_json(p)
    reason = j.get("reason") if isinstance(j, dict) and isinstance(j.get("reason"), str) else ""
    when = j.get("time") if isinstance(j, dict) and isinstance(j.get("time"), str) else "?"
    return True, "HALT since " + when + (": " + reason if reason else "")


def halt_since(root):
    """When the HALT now on was set (its "ts", else the file's time); 0 when there is none. Every core's entry guard
    "halt" applies from then, so a restart's replay of the minutes before it gives the same journal."""
    if not root:
        return 0
    p = halt_path(root)
    try:
        st = os.stat(p)
    except OSError:
        return 0
    j, _ = json_io.read_json(p)
    if isinstance(j, dict) and is_int(j.get("ts")):
        return j["ts"]
    return int(st.st_mtime)


def append_broker_log(root, line):
    if not root:
        return False
    p = broker_log_path(root)
    fresh = not os.path.exists(p)
    ok = json_io.append_jsonl(p, line)
    ok = ok[0] if isinstance(ok, tuple) else bool(ok)
    if ok and fresh:
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    return ok


def set_halt(root, reason, now):
    """(ok, error)."""
    from osa.audit import events as audit
    p = halt_path(root)
    ok, why = json_io.atomic_write(p, json_io.dumps({"time": cal.et_iso(now), "ts": now, "reason": reason}) + "\n")
    if not ok:
        return False, why
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    append_broker_log(root, {"time": cal.et_iso(now), "ts": now, "event": "halt", "reason": reason})
    audit.halt(reason, now)
    return True, ""


def clear_halt(root, confirm, now):
    """(ok, error): removes the HALT; needs confirm "RESUME"."""
    from osa.audit import events as audit
    if confirm != "RESUME":
        return False, "resume needs --confirm RESUME"
    p = halt_path(root)
    if not json_io.write_allowed(p):
        return False, "refused: %s is outside the twin's data folder" % p
    try:
        os.remove(p)
    except FileNotFoundError:
        pass
    except OSError as e:
        return False, "can't remove %s: %s" % (p, e)
    append_broker_log(root, {"time": cal.et_iso(now), "ts": now, "event": "resume"})
    audit.resume(now)
    return True, ""

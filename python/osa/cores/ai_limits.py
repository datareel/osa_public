# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""One shared cooldown per AI login after a rate limit or overload answer (old_osa cpp/src/cores/ai_limits.{h,cpp};
the owner 12/23: "it's not the AI costs it the rate limits").

Every AI call of one login (the AI Trader's decisions and reviews, the hold AI cores' calls) goes through the same
login, so one file per login holds the cooldown for all of them:
  <dir>/<agent>.json        {"schema": "ai_limit/1", "agent", "blocked_until", "blocked_until_et", "strikes", "last",
                             "reason"}
  <dir>/<agent>.json.lock   the flock every writer holds
<dir> is $OSA_PUBLIC_DATA/var/ai_limits (set_ai_limits_dir overrides it; "": no cooldown at all). The twin's logins
are named by backend: "ai_cli" (the live backend, the AI CLI) and "ai_api" (the api backend); the engine names its
own.

Rules: an answer that says the login is rate limited, over its usage limit or overloaded (HTTP 429 / 529, "usage
limit", "rate limit", "overloaded") blocks the login until the reset time the answer names, else for base_sec doubled
per such answer in a row, at most cap_sec. While blocked no call of that login starts: the caller gets
"<agent> rate limited until HH:MM ET (...)" and skips the call (no retry loop; the next due call after the block is the
retry). Any normal answer clears the count. A call that fails for another reason does not touch it.

Shipped off (the owner's rule of 12/24: what a replay cannot prove goes in off until a live session): the data root's
etc/ai_limits.json {"enabled": true} turns it on; no file, or anything else: off, and nothing is read or written.

The twin calls no AI model: the answers it reads are recorded ones (a recorded reply may carry the login's error
answer), so the tests drive the cooldown that way."""
import json
import os
import threading
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core.json_io import atomic_write, data_root, dump1, read_json, with_lock


AI_LOGINS = ("ai_cli", "ai_api")   # the twin's AI logins: the live backend (the AI CLI) and the api backend


@dataclass
class AiLimitSettings:
    base_sec: int = 300    # 5 minutes after the first limit answer
    cap_sec: int = 3600    # at most 60 minutes


_mu = threading.Lock()
_dir_set = False
_dir_value = ""


def ai_limits_dir():
    """The folder of the cooldown files: set_ai_limits_dir's value if set (tests), else
    $OSA_PUBLIC_DATA/var/ai_limits when etc/ai_limits.json says {"enabled": true}, else "" (no cooldown)."""
    with _mu:
        if _dir_set:
            return _dir_value
    root = data_root()
    if not root:
        return ""
    on, _ = read_json(os.path.join(root, "etc", "ai_limits.json"))
    if not isinstance(on, dict) or on.get("enabled") is not True:
        return ""
    return os.path.join(root, "var", "ai_limits")


def ai_limits_on():
    return ai_limits_dir() != ""


def set_ai_limits_dir(d):
    global _dir_set, _dir_value
    with _mu:
        _dir_set, _dir_value = True, d


def reset_ai_limits_dir():
    """tests: back to the data root's choice"""
    global _dir_set, _dir_value
    with _mu:
        _dir_set, _dir_value = False, ""


def _agent_ok(a):
    return isinstance(a, str) and 0 < len(a) <= 40 and all(c.isascii() and (c.isalnum() or c in "_-") for c in a)


def _file_of(agent):
    d = ai_limits_dir()
    if not d or not _agent_ok(agent):
        return ""
    return os.path.join(d, agent + ".json")


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _reset_in(text):
    """"usage limit reached|1798050000" (the AI CLI's own form) or "resets at <epoch>": the first 10-digit number after
    the marker (within 40 characters), when it is a plausible time; 0 = none"""
    for mark in ("|", "reset"):
        at = text.find(mark)
        while at >= 0:
            i, n = at, 0
            while i < len(text) and n < 40 and not ("0" <= text[i] <= "9"):
                i += 1
                n += 1
            j = i
            while j < len(text) and "0" <= text[j] <= "9":
                j += 1
            if j - i == 10:
                t = int(text[i:j])
                if 1500000000 < t < 4000000000:
                    return t
            at = text.find(mark, at + 1)
    return 0


def ai_limit_why(agent, now):
    """Why a call of `agent` may not start now ("" = it may)."""
    f = _file_of(agent)
    if not f:
        return ""
    s, _ = read_json(f)
    if not isinstance(s, dict):
        return ""
    until = s.get("blocked_until")
    until = int(until) if isinstance(until, (int, float)) and not isinstance(until, bool) else 0
    if until <= now:
        return ""
    et = cal.et_iso(until)
    hhmm = et[11:16] if len(et) >= 16 else et
    why = s.get("reason") if isinstance(s.get("reason"), str) else ""
    return agent + " rate limited until " + hhmm + " ET" + (" (" + why + ")" if why else "")


def cli_reply_limited(reply_text):
    """The AI CLI's JSON reply (or its raw text): (True, reset_at, what) when it says the login is rate limited, over
    its usage limit or overloaded (reset_at: the reset time it names, unix seconds, 0 = none; what: a short reason),
    else (False, 0, "")."""
    text = reply_text if isinstance(reply_text, str) else ""
    status = 0
    try:
        j = json.loads(text)
    except ValueError:
        j = None
    if isinstance(j, dict):
        # a normal answer is never a limit, whatever its text says (the AI may write about rate limits)
        if j.get("is_error") is not True:
            return False, 0, ""
        if _is_int(j.get("api_error_status")):
            status = j["api_error_status"]
        text = j["result"] if isinstance(j.get("result"), str) else ""
    t = text.lower()
    what = ""
    if status == 429 or "rate limit" in t or "rate_limit" in t or "error: 429" in t or "429 " in t:
        what = "rate limited"
    elif "usage limit" in t or "limit reached" in t:
        what = "usage limit reached"
    elif status in (529, 503) or "overloaded" in t or "error: 529" in t:
        what = "overloaded"
    if not what:
        return False, 0, ""
    return True, _reset_in(text), what


def ai_limit_hit(agent, now, reset_at, what, st=None):
    """A limit answer: block the login (the reset time if given and later than now, else the backoff). Returns the
    blocked-until time."""
    st = st or AiLimitSettings()
    f = _file_of(agent)
    out = [now + st.base_sec]
    if not f:
        return out[0]

    def write():
        s, _ = read_json(f)
        if not isinstance(s, dict):
            s = {}
        strikes = s["strikes"] if _is_int(s.get("strikes")) else 0
        strikes = min(strikes + 1, 30)
        back = st.base_sec
        i = 1
        while i < strikes and back < st.cap_sec:
            back *= 2
            i += 1
        back = min(back, st.cap_sec)
        until = reset_at if reset_at > now else now + back
        out[0] = until
        reason = what + (", reset time from the answer" if reset_at > now else
                         ", backoff %d s (%d in a row)" % (back, strikes))
        atomic_write(f, dump1({"schema": "ai_limit/1", "agent": agent, "blocked_until": until,
                               "blocked_until_et": cal.et_iso(until) + " ET", "strikes": strikes, "last": now,
                               "reason": reason}))
    with_lock(f, write)
    return out[0]


def ai_limit_ok(agent):
    """A normal answer: clear the count (no write when there is nothing to clear)."""
    f = _file_of(agent)
    if not f:
        return
    s, _ = read_json(f)
    if not isinstance(s, dict) or not (_is_int(s.get("strikes")) and s["strikes"] > 0):
        return

    def write():
        cur, _ = read_json(f)
        if not isinstance(cur, dict):
            return
        cur["strikes"] = 0
        cur["blocked_until"] = 0
        cur["reason"] = ""
        atomic_write(f, dump1(cur))
    with_lock(f, write)

#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# osa_ready_policy.py: the readiness rules (CHANGELOG A497, docs/readiness.md "The rules script").
#
# Owner's choice 12/23: "Python rules on C++ facts". `osa ready` (C++) gathers the facts and gives every row a
# level; this script decides the levels by the rules of etc/ready_policy.json ($OSA_PROD_DATA's copy wins over the
# repo's), so a rule changes with no rebuild. It writes nothing itself: the run goes to `osa ready write`, which
# writes var/ready/<day>_<HHMM>.json and latest.json (schema ready/1), raises the FAIL alert and the audit lines
# exactly as `osa ready` does, so the manager, the daily report, the cockpit, the audit trail and the standby
# check read it unchanged.
#
#   osa_ready_policy.py [the options of osa ready: --now T --print --json --sip --only IDS --quota-probes
#                           --site | --site-at HH:MM]
#   osa_ready_policy.py --from-json FILE [--json]   (tests) the rules on a saved run: printed, nothing run or written
#
# Exit 0 no FAIL, 1 a FAIL (or the run could not be written), 64 bad options (osa ready's own answer).
# The fallback: when `osa ready --print --json` gives no run (it crashed or printed no JSON), the C++ check runs on
# its own with the same options (`osa ready ...`, its own levels). A refused rules file keeps the C++ levels and
# adds a WARN row "ready_policy" that says why.
# No key is read here: the facts carry key NAMES only (set / missing), never a value.
import fnmatch
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATUSES = ("PASS", "WARN", "FAIL", "SKIP", "DISABLED")


def policy_path(prod_data):
    own = os.path.join(prod_data, "etc", "ready_policy.json")
    return own if os.path.exists(own) else os.path.join(REPO, "etc", "ready_policy.json")


def load_policy(path):
    """(policy, error): error "" when the file is good; a bad file gives (None, why)"""
    try:
        with open(path, encoding="utf-8") as f:
            p = json.load(f)
    except (OSError, ValueError) as e:
        return None, "%s not readable: %s" % (path, e)
    if not isinstance(p, dict) or p.get("schema") != "ready_policy/1":
        return None, "%s: schema is not ready_policy/1" % path
    unknown = set(p) - {"schema", "description", "news_pool", "levels"}
    if unknown:
        return None, "%s: unknown key %s" % (path, sorted(unknown)[0])
    np = p.get("news_pool", {"enabled": False})
    if not isinstance(np, dict) or not isinstance(np.get("enabled", False), bool) or \
            not isinstance(np.get("groups", ["news"]), list) or set(np) - {"enabled", "groups", "description"}:
        return None, "%s: news_pool must be {\"enabled\": true|false, \"groups\": [...]}" % path
    levels = p.get("levels", [])
    if not isinstance(levels, list):
        return None, "%s: levels must be a list" % path
    for i, lv in enumerate(levels):
        if not isinstance(lv, dict) or set(lv) - {"id", "from", "to", "why"} or not isinstance(lv.get("id"), str) or \
                lv.get("from") not in STATUSES or lv.get("to") not in STATUSES or not isinstance(lv.get("why", ""), str):
            return None, "%s: levels[%d] must be {\"id\", \"from\", \"to\", \"why\"} with from / to one of %s" % (
                path, i, "|".join(STATUSES))
    return p, ""


def apply_news_pool(rows, groups):
    """A497: the news sources are one pool. A source down is a WARN naming every source down while any other in use
    answers; when every one in use is down each is a FAIL. Returns the ids whose level or reason changed."""
    pool = [r for r in rows if isinstance(r.get("facts"), dict) and r["facts"].get("group") in groups]
    in_use = [r for r in pool if r["facts"].get("used") and not r["facts"].get("disabled")]
    down = [r for r in in_use if r["facts"].get("bad")]
    up = [r for r in in_use if not r["facts"].get("bad")]
    names = ", ".join(r["facts"].get("provider", r.get("id", "")) for r in down)
    changed = []
    for r in down:
        f = r["facts"]
        if up:
            status = "WARN"
            why = "; degraded: news sources down: %s (%d of %d in use answer)" % (names, len(up), len(in_use))
        else:
            status = "FAIL"
            why = "; every news source is down (%s)" % names
        reason = f.get("reason_base", r.get("reason", "")) + why
        if (status, reason) != (r.get("status"), r.get("reason")):
            r["status"], r["reason"] = status, reason
            changed.append(r.get("id", ""))
    changed += apply_news_service_pool(rows, bool(up))
    return changed


def is_news_service_row(r):
    """check 3's status row of a news service: service:news or service:news_<source> (no facts, a C++ level)"""
    rid = r.get("id", "")
    return rid == "service:news" or rid.startswith("service:news_")


def apply_news_service_pool(rows, keys_up):
    """A502: the news services' status rows (check 3, service:news_*) follow the same pool rule: one service down
    (marketaux's HTTP 402 on 12/24) is a WARN naming every service down while any other news service answers (or a
    news source's key row answers), and stays a FAIL only when every one is down. SKIP / DISABLED rows are not in use."""
    pool = [r for r in rows if is_news_service_row(r) and r.get("status") in ("PASS", "WARN", "FAIL")]
    down = [r for r in pool if r.get("status") == "FAIL"]
    up = [r for r in pool if r.get("status") != "FAIL"]
    if not down or not (up or keys_up):
        return []
    names = ", ".join(r.get("id", "")[len("service:"):] for r in down)
    changed = []
    for r in down:
        r["status"] = "WARN"
        r["reason"] = r.get("reason", "") + "; degraded: news services down: %s (%d of %d answer)" % (
            names, len(up), len(pool))
        changed.append(r.get("id", ""))
    return changed


def apply_levels(rows, levels):
    changed = []
    for lv in levels:
        for r in rows:
            if fnmatch.fnmatchcase(r.get("id", ""), lv["id"]) and r.get("status") == lv["from"] and lv["to"] != lv["from"]:
                r["status"] = lv["to"]
                r["reason"] = r.get("reason", "") + " (rules file: %s -> %s%s)" % (
                    lv["from"], lv["to"], ": " + lv["why"] if lv.get("why") else "")
                changed.append(r.get("id", ""))
    return changed


def recount(run):
    n = {"pass": 0, "warn": 0, "fail": 0, "skip": 0, "disabled": 0}
    blocks = False
    for r in run.get("checks", []):
        s = r.get("status", "")
        key = {"PASS": "pass", "WARN": "warn", "FAIL": "fail", "DISABLED": "disabled"}.get(s, "skip")
        n[key] += 1
        blocks = blocks or bool(r.get("blocks", False))
    run["counts"] = n
    run["verdict"] = "FAIL" if n["fail"] else "WARN" if n["warn"] else "PASS"
    run["blocks_prod"] = blocks


def apply_policy(run, policy, path, error=""):
    """the rules on one run (in place); returns the run"""
    rows = run.setdefault("checks", [])
    changed = []
    if error:
        rows.insert(0, {"check": 0, "id": "ready_policy", "name": "readiness rules", "status": "WARN",
                        "reason": error + " (the C++ levels kept)", "scope": "system", "blocks": False})
    else:
        np = policy.get("news_pool", {})
        if np.get("enabled", False):
            changed += apply_news_pool(rows, np.get("groups", ["news"]))
        changed += apply_levels(rows, policy.get("levels", []))
    recount(run)
    run["policy"] = {"script": "automate/osa_ready_policy.py", "file": path, "ok": not error,
                     "changed": sorted(set(changed))}
    return run


def render_text(r):
    """the text of `osa ready` (render_ready_text in cpp/src/ready/ready.cpp), line for line"""
    out = ["osa ready %s (production %s, feeds owner %s)" % (r.get("time", ""), r.get("production", ""), r.get("feeds_owner", ""))]
    for x in r.get("checks", []):
        sc = x.get("scope", "system")
        out.append("%-4s %2d %s: %s%s" % (x.get("status", ""), x.get("check", 0), x.get("name", ""), x.get("reason", ""),
                                         "" if sc == "system" else " [" + sc + "]"))
    c = r.get("counts", {})
    out.append("== %s: %d pass, %d warn, %d fail, %d skip%s%s" % (
        r.get("verdict", ""), c.get("pass", 0), c.get("warn", 0), c.get("fail", 0), c.get("skip", 0),
        ", %d disabled" % c["disabled"] if c.get("disabled", 0) else "",
        "; the PROD core opens no new entries today (D23)" if r.get("blocks_prod", False) else ""))
    return "\n".join(out) + "\n"


def dump(run):
    return json.dumps(run, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv):
    prod_data = os.environ.get("OSA_PROD_DATA") or os.path.join(os.path.expanduser("~"), "osa_prod_data")
    osa = os.environ.get("OSA_READY_POLICY_OSA") or os.path.join(REPO, "cpp", "bin", "osa")   # tests: another osa
    args, print_only, as_json, from_json = [], False, False, ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--print":
            print_only = True
        elif a == "--json":
            as_json = True
        elif a == "--from-json" and i + 1 < len(argv):
            from_json = argv[i + 1]
            i += 1
        else:
            args.append(a)
        i += 1
    if from_json:
        with open(from_json, encoding="utf-8") as f:
            run = json.load(f)
        print_only = True
    else:
        p = subprocess.run([osa, "ready", "--print", "--json"] + args, stdout=subprocess.PIPE)
        if p.returncode == 64:
            return 64   # bad options: osa printed its usage
        try:
            run = json.loads(p.stdout.decode("utf-8"))
            if not isinstance(run, dict) or run.get("schema") != "ready/1":
                raise ValueError("not a ready/1 run")
        except ValueError as e:
            sys.stderr.write("osa_ready_policy: osa ready gave no run (exit %d: %s): the C++ check runs on its own\n"
                             % (p.returncode, e))
            sys.stdout.flush()
            os.execv(osa, [osa, "ready"] + (["--print"] if print_only else []) + (["--json"] if as_json else []) + args)
    path = policy_path(prod_data)
    policy, error = load_policy(path)
    apply_policy(run, policy, path, error)
    sys.stdout.write(dump(run) if as_json else render_text(run))
    sys.stdout.flush()
    if not print_only:
        w = subprocess.run([osa, "ready", "write"], input=dump(run).encode("utf-8"))
        if w.returncode not in (0, 1):
            sys.stderr.write("osa_ready_policy: osa ready write refused the run (exit %d)\n" % w.returncode)
            return 1
        if w.returncode == 1 and run.get("verdict") != "FAIL":
            return 1   # not written (osa said why)
    return 1 if run.get("verdict") == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

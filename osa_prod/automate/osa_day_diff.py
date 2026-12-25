#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# osa_day_diff.py (A499, docs/day_diff.md): a recorded day of every core, replayed by two osa binaries, each
# compared with what the live manager wrote that day.
#
#   automate/osa_day_diff.py --day 2026-12-24 --new NEW_BIN [--old OLD_BIN] [--cores a,b] [--until HH:MM]
#                               [--edge-dir DIR] [--out DIR] [--json]
#
# For each binary a scratch root is made (never the live one): each day core's core.json, etc/, var/ and the day's
# inputs.jsonl; the hold cores' core.json and hold/steps.jsonl; the data root's etc/, registry.json and the day's
# regime files; the edge cores' var/edge/<core> from the copy taken that morning (--edge-dir; default
# backup/edge_inputs_<YYYYMMDD>/at_0929, else before_open). `osa replay day` then replays it the way a restart does
# (SipManager::ensure_day for the day cores, HoldCore::load for the hold cores).
#
# No AI call is made: the binary runs with ManagerOptions::no_ai_calls (the recorded replies answer, anything else is
# refused as under the kill switch), HOME is an empty scratch folder (no keys), and OSA_AI_CLI names an AI CLI stub (first on PATH
# too) that only writes a mark and fails. A run that reached it is reported as an AI CALL ATTEMPT and the result fails.
#
# The live data is only read. The comparison is the journal (journal.jsonl), line for line: the same, or the first line
# that differs, and the fills side by side. --until cuts the day at a minute (a day still running); without it the day
# ends at the last minute every core recorded, or 20:00 when the day is over.
# Exit: 0 every core the same in the new replay as live (or as the old replay, with --old); 1 differences; 2 an AI call
# attempt or a run that failed; 64 bad arguments.
import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

HOLD_MODELS = {"tam_rules", "fam_rules", "hold_ai"}


def et_minute(t):
    """'2026-12-23T04:02:00' -> minute of the day"""
    try:
        return int(t[11:13]) * 60 + int(t[14:16])
    except (TypeError, ValueError, IndexError):
        return None


def read_lines(p):
    try:
        with open(p, encoding="utf-8") as f:
            return f.read().splitlines()
    except OSError:
        return None


def jl(line):
    try:
        return json.loads(line)
    except ValueError:
        return {}


def copy_files(src, dst, skip=lambda n: False):
    """the regular files of src (one level) and its sub-folders, without backup copies"""
    if not os.path.isdir(src):
        return
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        for n in files:
            if skip(n) or ".before_" in n or ".bak" in n or n.endswith(".lock"):
                continue
            os.makedirs(os.path.join(dst, rel), exist_ok=True)
            shutil.copy2(os.path.join(root, n), os.path.join(dst, rel, n))


def last_minute(inputs):
    m = None
    for line in read_lines(inputs) or []:
        if '"minute"' in line[:40]:
            r = jl(line)
            if r.get("type") == "minute" and isinstance(r.get("m"), int):
                m = r["m"]
    return m


def cut_inputs(lines, until):
    """the records before the first minute record past `until`"""
    out = []
    for line in lines:
        if '"minute"' in line[:40]:
            r = jl(line)
            if r.get("type") == "minute" and isinstance(r.get("m"), int) and r["m"] > until:
                break
        out.append(line)
    return out


def hold_steps_until(lines, day_end_ts):
    out = []
    for line in lines:
        r = jl(line)
        t = r.get("now", r.get("started"))
        if isinstance(t, (int, float)) and t > day_end_ts:
            break
        out.append(line)
    return out


def et_ts(day, minute):
    """Unix time of a US Eastern minute of `day` (via zoneinfo)"""
    d = datetime.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=ZoneInfo("America/New_York"))
    return int((d + datetime.timedelta(minutes=minute)).timestamp())


def build_root(root, live, day, cores, hold, edge_dir, until):
    os.makedirs(root)
    open(os.path.join(root, "REPLAY_ROOT"), "w").write("osa_day_diff scratch root for %s\n" % day)
    copy_files(os.path.join(live, "etc"), os.path.join(root, "etc"))
    reg = os.path.join(live, "cores", "registry.json")
    os.makedirs(os.path.join(root, "cores"), exist_ok=True)
    if os.path.exists(reg):
        shutil.copy2(reg, os.path.join(root, "cores", "registry.json"))
    rg = os.path.join(live, "regime")
    if os.path.isdir(rg):
        os.makedirs(os.path.join(root, "regime"), exist_ok=True)
        for n in os.listdir(rg):
            if n.startswith(day):
                shutil.copy2(os.path.join(rg, n), os.path.join(root, "regime", n))
    # the day's news items: the halt source (store/halts.cpp FileHaltSource) reads its halts from this file, timed by
    # the halt lines the inputs hold (a halt cut the 12/24 AXNX entry at 10:04 live; without the file the replay
    # filled it at 10:06). Items fetched after a minute are not seen at that minute.
    ni = os.path.join(live, "news", "items", day + ".jsonl")
    if os.path.isfile(ni):
        os.makedirs(os.path.join(root, "news", "items"), exist_ok=True)
        shutil.copy2(ni, os.path.join(root, "news", "items", day + ".jsonl"))
    for c in cores:
        src = os.path.join(live, "cores", c)
        dst = os.path.join(root, "cores", c)
        os.makedirs(os.path.join(dst, day))
        lines = read_lines(os.path.join(src, day, "inputs.jsonl"))
        kept = cut_inputs(lines, until)
        # the core.json the day last traded on (its config_start, or the last config change): the replay then sees
        # no change made since, and a core turned off after the day still replays it
        last = None
        for line in kept:
            if '"config' in line[:40]:
                r = jl(line)
                if r.get("type") in ("config_start", "config") and isinstance(r.get("core"), dict):
                    last = r["core"]
        if last is not None:
            with open(os.path.join(dst, "core.json"), "w", encoding="utf-8") as f:
                json.dump(last, f, indent=1)
                f.write("\n")
        else:
            shutil.copy2(os.path.join(src, "core.json"), os.path.join(dst, "core.json"))
        copy_files(os.path.join(src, "etc"), os.path.join(dst, "etc"))
        copy_files(os.path.join(src, "var"), os.path.join(dst, "var"))
        with open(os.path.join(dst, day, "inputs.jsonl"), "w", encoding="utf-8") as f:
            for line in kept:
                f.write(line + "\n")
        e = os.path.join(edge_dir, c) if edge_dir else ""
        if e and os.path.isdir(e):
            copy_files(e, os.path.join(root, "var", "edge", c))
    for c in hold:
        src = os.path.join(live, "cores", c)
        dst = os.path.join(root, "hold", c)
        os.makedirs(os.path.join(dst, "hold"))
        shutil.copy2(os.path.join(src, "core.json"), os.path.join(dst, "core.json"))
        lines = hold_steps_until(read_lines(os.path.join(src, "hold", "steps.jsonl")) or [], et_ts(day, until + 1))
        with open(os.path.join(dst, "hold", "steps.jsonl"), "w", encoding="utf-8") as f:
            for line in lines:
                f.write(line + "\n")
    # the AI backstop: an empty home (no keys) and an AI CLI stub that only leaves a mark
    os.makedirs(os.path.join(root, "home"))
    stub = os.path.join(root, "stub_bin")
    os.makedirs(stub)
    mark = os.path.join(root, "AI_CALL_ATTEMPT")
    with open(os.path.join(stub, "ai_cli"), "w") as f:
        f.write("#!/bin/sh\necho \"$(date -u +%%FT%%TZ) ai_cli $*\" | cut -c1-300 >> '%s'\nexit 97\n" % mark)
    os.chmod(os.path.join(stub, "ai_cli"), 0o755)


ROLES = ("data", "live_data", "osa_data", "pin_replay")
# the variables this version's programs read
OWN_NAMES = {"data": "OSA_PROD_DATA", "live_data": "OSA_LIVE_DATA", "osa_data": "OSA_DATA", "pin_replay": "OSA_PIN_REPLAY"}


def env_names(prefixes, explicit=None):
    """{role: [variable names]}: explicit (--new-env NAME=ROLE / --old-env) when given, alone (so a renamed build's
    OSA_DATA, which means old_osa's data there, is never set to the scratch root); else OWN_NAMES and every prefix's
    <prefix>DATA, <prefix>LIVE_DATA, <prefix>OSA_DATA, <prefix>PIN_REPLAY"""
    if explicit:
        names = {r: [] for r in ROLES}
        for n, r in explicit:
            names[r].append(n)
        return names
    names = {r: [n] for r, n in OWN_NAMES.items()}
    for p in prefixes:
        for r, n in (("data", "DATA"), ("live_data", "LIVE_DATA"), ("osa_data", "OSA_DATA"), ("pin_replay", "PIN_REPLAY")):
            names[r].append(p + n)
    return names


def replay_env(root, osa_data, live, names):
    """the replay's whole environment: no key, the AI CLI stub first on PATH (and named by OSA_AI_CLI), a scratch HOME, and each role's
    variables (A499: OWN_NAMES by default)"""
    env = {
        "PATH": os.path.join(root, "stub_bin") + ":/usr/bin:/bin",
        "HOME": os.path.join(root, "home"),
        "OSA_AI_CLI": os.path.join(root, "stub_bin", "ai_cli"),
        "LANG": "C.UTF-8",
        "TZ": os.environ.get("TZ", "America/New_York"),
    }
    value = {"data": root, "live_data": live, "osa_data": osa_data, "pin_replay": "0"}
    for role in ROLES:
        for n in names.get(role, []):
            env[n] = value[role]
    return env


def parse_env_map(items):
    """--new-env / --old-env NAME=ROLE items -> [(NAME, ROLE)], or None when one is bad"""
    out = []
    for it in items:
        n, _, r = it.partition("=")
        if not n or not (n[0].isupper() and all(ch.isupper() or ch.isdigit() or ch == "_" for ch in n)) or r not in ROLES:
            return None
        out.append((n, r))
    return out


def run_replay(binary, root, now_iso, osa_data, ooa_data, live, names=None):
    env = replay_env(root, osa_data, live, names or env_names([]))
    cmd = [binary, "replay", "day", "--data", root, "--now", now_iso, "--osa-data", osa_data]
    if ooa_data:
        cmd += ["--ooa-data", ooa_data]
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=3600)
    with open(os.path.join(root, "replay_notes.jsonl"), "w") as f:
        f.write(p.stdout)
    with open(os.path.join(root, "replay_stderr.txt"), "w") as f:
        f.write(p.stderr)
    return p.returncode, p.stdout, p.stderr


def fills(lines):
    out = []
    for line in lines:
        r = jl(line)
        if r.get("type") == "fill":
            out.append("%s %s %s %s@%s" % (r.get("time"), r.get("side"), r.get("symbol"), r.get("qty"), r.get("price")))
    return out


def realized(lines):
    s = 0
    for line in lines:
        r = jl(line)
        if r.get("type") == "fill" and isinstance(r.get("pnl"), (int, float)):
            s += r["pnl"]
    return s


def first_diff(a, b):
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else None
        y = b[i] if i < len(b) else None
        if x != y:
            return i + 1, x, y
    return None


def describe(line):
    if line is None:
        return "(no line)"
    r = jl(line)
    keys = [k for k in ("time", "type", "side", "symbol", "qty", "price", "limit", "purpose", "reason", "why") if k in r]
    return " ".join("%s=%s" % (k, str(r[k])[:120]) for k in keys) or line[:200]


def journal_until(lines, day, until, hold):
    """the journal's lines up to the cut. A hold journal leaves out its ai_review lines: the live memory review writes
    them, a rebuild from the steps does not (the review is not a trade step)"""
    out = []
    for line in lines or []:
        r = jl(line)
        if hold and r.get("type") == "ai_review":
            continue
        t = r.get("time")
        if isinstance(t, str) and len(t) >= 16:
            if t[:10] > day or (t[:10] == day and et_minute(t) is not None and et_minute(t) > until):
                continue
        out.append(line)
    return out


def compare(name, base, other):
    d = first_diff(base, other)
    fb, fo = fills(base), fills(other)
    res = {"rows": [len(base), len(other)], "same": d is None, "fills": [len(fb), len(fo)], "fills_same": fb == fo}
    if d:
        res["first_line"] = d[0]
        res["was"] = describe(d[1])
        res["now"] = describe(d[2])
        only_b = [x for x in fb if x not in fo]
        only_o = [x for x in fo if x not in fb]
        res["fills_only_before"] = only_b[:20]
        res["fills_only_after"] = only_o[:20]
    return res


def main():
    ap = argparse.ArgumentParser(description="replay a recorded day with osa binaries and compare the journals")
    ap.add_argument("--day", required=True)
    ap.add_argument("--new", required=True, help="the osa binary under test")
    ap.add_argument("--old", help="the osa binary of the version that ran live (it must have `osa replay day`)")
    ap.add_argument("--cores", help="only these cores (comma separated)")
    ap.add_argument("--until", help="cut the day at this minute, HH:MM (US Eastern)")
    ap.add_argument("--edge-dir", help="the edge cores' var/edge copy (folder of <core>/ folders)")
    ap.add_argument("--live", default=os.environ.get("OSA_PROD_DATA", os.path.expanduser("~/osa_prod_data")),
                    help="the live data root that is only read (default $OSA_PROD_DATA, else ~/osa_prod_data)")
    ap.add_argument("--new-env", action="append", default=[], metavar="NAME=ROLE",
                    help="the new binary's variable NAME gets ROLE (data | live_data | osa_data | pin_replay); "
                         "repeatable; when given, only these names are set for the new binary")
    ap.add_argument("--old-env", action="append", default=[], metavar="NAME=ROLE",
                    help="the same for the old binary (default: this version's own names)")
    ap.add_argument("--env-prefix", action="append", default=[],
                    help="also set the replay's variables under this name prefix (repeatable; this version's own names are always set): "
                         "for a build whose programs read renamed variables")
    ap.add_argument("--osa-data", default=os.environ.get("OSA_DATA", os.path.expanduser("~/osa_data")))
    ap.add_argument("--ooa-data", default=os.environ.get("OSA_OOA_DATA", os.path.expanduser("~/ooa_data")))
    ap.add_argument("--out", help="the scratch folder (default: a new temporary one; kept)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    a = ap.parse_args()
    day = a.day
    try:
        datetime.datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        print("--day YYYY-MM-DD", file=sys.stderr)
        return 64
    for p in a.env_prefix:
        if not p or not p.endswith("_") or not all(ch.isupper() or ch.isdigit() or ch == "_" for ch in p) or not p[0].isupper():
            print("--env-prefix: capital letters, digits and _, ending in _ (e.g. OSA_)", file=sys.stderr)
            return 64
    new_map, old_map = parse_env_map(a.new_env), parse_env_map(a.old_env)
    if new_map is None or old_map is None:
        print("--new-env / --old-env NAME=ROLE: NAME in capitals, ROLE one of %s" % " | ".join(ROLES), file=sys.stderr)
        return 64
    for m, which in ((new_map, "--new-env"), (old_map, "--old-env")):
        if m and not any(r == "data" for _, r in m):
            print("%s: one NAME=data is needed (the scratch root)" % which, file=sys.stderr)
            return 64
    live = os.path.realpath(a.live)
    out = a.out or tempfile.mkdtemp(prefix="osa_day_diff_%s_" % day)
    if os.path.realpath(out).startswith(live + os.sep) or os.path.realpath(out) == live:
        print("--out must not be in the live data root", file=sys.stderr)
        return 64
    os.makedirs(out, exist_ok=True)
    want = set(a.cores.split(",")) if a.cores else None
    cores, hold, skipped = [], [], []
    for c in sorted(os.listdir(os.path.join(live, "cores"))):
        cj = os.path.join(live, "cores", c, "core.json")
        if not os.path.isfile(cj) or (want and c not in want):
            continue
        try:
            model = json.load(open(cj)).get("model", "")
        except ValueError:
            skipped.append((c, "core.json unreadable"))
            continue
        if model in HOLD_MODELS:
            if os.path.isfile(os.path.join(live, "cores", c, "hold", "steps.jsonl")):
                hold.append(c)
            else:
                skipped.append((c, "no hold/steps.jsonl"))
        elif os.path.isfile(os.path.join(live, "cores", c, day, "inputs.jsonl")):
            cores.append(c)
        else:
            skipped.append((c, "no inputs.jsonl for %s" % day))
    # the cut: --until, else 20:00 for a finished day, else the last minute every core recorded
    if a.until:
        until = int(a.until[:2]) * 60 + int(a.until[3:5])
    else:
        lasts = [last_minute(os.path.join(live, "cores", c, day, "inputs.jsonl")) for c in cores]
        lasts = [m for m in lasts if m is not None]
        done = cores and all(os.path.exists(os.path.join(live, "cores", c, day, "summary.json")) for c in cores)
        until = 1199 if done or not lasts else min(lasts)
    now_iso = datetime.datetime.fromtimestamp(et_ts(day, until + 3),
                                              tz=ZoneInfo("America/New_York")).strftime("%Y-%m-%dT%H:%M")
    edge = a.edge_dir
    if not edge:
        base = os.path.join(live, "backup", "edge_inputs_" + day.replace("-", ""))
        for x in ("at_0929", "before_open"):
            if os.path.isdir(os.path.join(base, x)):
                edge = os.path.join(base, x)
                break
    bins = [("new", a.new)] + ([("old", a.old)] if a.old else [])
    result = {"day": day, "until": "%02d:%02d" % (until // 60, until % 60), "now": now_iso, "edge_dir": edge or "",
              "scratch": out, "skipped": skipped, "runs": {}, "cores": {}}
    bad = False
    for label, b in bins:
        root = os.path.join(out, label)
        if os.path.exists(root):
            shutil.rmtree(root)
        build_root(root, live, day, cores, hold, edge, until)
        prefixes = [p for p in a.env_prefix if p]
        names = env_names(prefixes, new_map if label == "new" else old_map)
        rc, so, se = run_replay(os.path.realpath(b), root, now_iso, os.path.realpath(a.osa_data), a.ooa_data, live,
                                names)
        attempt = read_lines(os.path.join(root, "AI_CALL_ATTEMPT"))
        result["runs"][label] = {"binary": b, "rc": rc, "ai_call_attempts": attempt or [], "env_names": names,
                                 "errors": [l for l in se.splitlines() if l.strip()][:10]}
        if rc != 0 or attempt:
            bad = True
    differ = False
    for c in cores + hold:
        is_hold = c in hold
        rel = os.path.join(c, "hold", "journal.jsonl") if is_hold else os.path.join(c, day, "journal.jsonl")
        live_j = journal_until(read_lines(os.path.join(live, "cores", rel)), day, until, is_hold)
        row = {"kind": "hold" if is_hold else "day"}
        reps = {}
        for label, _ in bins:
            p = os.path.join(out, label, "hold" if is_hold else "cores", rel)
            # no journal on either side: the core wrote nothing that day (no order, no fill), the same
            reps[label] = journal_until(read_lines(p), day, until, is_hold) if os.path.exists(p) else (None if live_j else [])
            if reps[label] is None:
                row[label + "_vs_live"] = {"missing": "no journal written"}
                differ = True
                continue
            row[label + "_vs_live"] = compare(c, live_j, reps[label])
            row[label + "_vs_live"]["realized"] = [realized(live_j), realized(reps[label])]
        if a.old and reps.get("old") is not None and reps.get("new") is not None:
            row["new_vs_old"] = compare(c, reps["old"], reps["new"])
            if not row["new_vs_old"]["same"]:
                differ = True
        elif reps.get("new") is not None and not row["new_vs_live"].get("same"):
            differ = True
        result["cores"][c] = row
    with open(os.path.join(out, "day_diff.json"), "w") as f:
        json.dump(result, f, indent=1, sort_keys=True)
    if a.json:
        print(json.dumps(result, indent=1, sort_keys=True))
    else:
        print("day diff %s until %s (replayed at %s), scratch %s" % (day, result["until"], now_iso, out))
        print("edge inputs: %s" % (edge or "none found"))
        for label, r in result["runs"].items():
            print("%s: %s rc %d%s" % (label, r["binary"], r["rc"],
                                      "; AI CALL ATTEMPT: %d" % len(r["ai_call_attempts"]) if r["ai_call_attempts"] else "; no AI call attempted"))
            for e in r["errors"]:
                print("   " + e)
        for c, s in skipped:
            print("%-14s skipped: %s" % (c, s))
        for c, row in result["cores"].items():
            for k in ("new_vs_old", "new_vs_live", "old_vs_live"):
                if k not in row:
                    continue
                x = row[k]
                if "missing" in x:
                    print("%-14s %-11s %s" % (c, k, x["missing"]))
                    continue
                if x["same"]:
                    print("%-14s %-11s same (%d rows, %d fills)" % (c, k, x["rows"][0], x["fills"][0]))
                else:
                    print("%-14s %-11s DIFFERENT: rows %d -> %d, fills %d -> %d%s; first at line %d" %
                          (c, k, x["rows"][0], x["rows"][1], x["fills"][0], x["fills"][1],
                           "" if x["fills_same"] else " (fills differ)", x["first_line"]))
                    print("%-14s   was: %s" % ("", x["was"]))
                    print("%-14s   now: %s" % ("", x["now"]))
                    for f in x.get("fills_only_before", []):
                        print("%-14s   - %s" % ("", f))
                    for f in x.get("fills_only_after", []):
                        print("%-14s   + %s" % ("", f))
    return 2 if bad else (1 if differ else 0)


if __name__ == "__main__":
    sys.exit(main())

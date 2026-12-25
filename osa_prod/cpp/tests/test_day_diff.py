#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# CTest day_diff (CHANGELOG A499): `osa replay day` and automate/osa_day_diff.py.
#   test_day_diff.py REPO OSA
# A made-up day of a rules core and an AI core is written as the manager writes inputs.jsonl, played once by
# `osa replay day` into a "live" root, then compared by the script: the same binary gives the same journals and no AI
# call is tried; a changed live journal is found; a binary that runs the AI CLI is caught by the stub; `osa replay day`
# refuses a root that is not a scratch replay root.
import json
import os
import shutil
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo
import datetime

REPO, OSA = sys.argv[1], sys.argv[2]
sys.dont_write_bytecode = True
SCRIPT = os.path.join(REPO, "osa_prod", "automate", "osa_day_diff.py")
DAY = "2026-12-22"
fails = []


def check(ok, what):
    if not ok:
        fails.append(what)
        print("FAIL " + what)


def ts(minute):
    d = datetime.datetime.strptime(DAY, "%Y-%m-%d").replace(tzinfo=ZoneInfo("America/New_York"))
    return int((d + datetime.timedelta(minutes=minute)).timestamp())


def core_json(name, **changes):
    j = json.load(open(os.path.join(REPO, "cores", name, "core.json")))
    j["enabled"] = True
    j["run_mode"] = "virtual"
    j.update(changes)
    return j


def row(minute, sym, buy, stop, t1, t2):
    return {"time": ts(minute), "ticker": sym, "buy": buy, "add": 0, "stop": stop, "t1": t1, "t2": t2, "rr": 2.0,
            "score": 80, "direction": "long", "entry_style": "", "entry_state": "", "change": 12.0, "rvol": 4.0,
            "catalyst": None, "reference_price": None, "atr_pct": None, "atr14": None, "resistance": None,
            "session_high": None, "session_day": DAY, "exit_plan": ""}


def write_day(root, name, cfg):
    d = os.path.join(root, "cores", name)
    os.makedirs(os.path.join(d, DAY), exist_ok=True)
    json.dump(cfg, open(os.path.join(d, "core.json"), "w"), indent=1)
    recs = [{"type": "config_start", "core": cfg}]
    price = 10.0
    for m in range(570, 640):   # 09:30 .. 10:39: a steady climb, then a fall
        price = price * (1.004 if m < 610 else 0.993)
        px = lambda x: int(round(x * 10000))   # prices are in 1/10000 dollars (Px)
        bar = ["ABCD", ts(m), px(price * 0.998), px(price * 1.003), px(price * 0.996), px(price), 50000]
        rec = {"type": "minute", "m": m, "bars": [bar], "rows": []}
        if m == 575:
            rec["rows"] = [row(m, "ABCD", px(price * 1.001), px(price * 0.95), px(price * 1.08), px(price * 1.15))]
        recs.append(rec)
    with open(os.path.join(d, DAY, "inputs.jsonl"), "w") as f:
        for r in recs:
            f.write(json.dumps(r, separators=(",", ":")) + "\n")


def run(cmd, env=None):
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=900)


tmp = tempfile.mkdtemp(prefix="osa_day_diff_test_")
try:
    empty = os.path.join(tmp, "osa_data")
    os.makedirs(empty)
    # 1. refusals: a folder without REPLAY_ROOT; bad arguments
    r = run([OSA, "replay", "day", "--data", tmp, "--now", DAY + "T10:45"])
    check(r.returncode == 64, "a root without REPLAY_ROOT is refused (rc %d)" % r.returncode)
    r = run([OSA, "replay", "day", "--data", tmp])
    check(r.returncode != 0, "replay day without --now is refused")

    # 2. the "live" day: played once by osa replay day itself
    live = os.path.join(tmp, "live")
    os.makedirs(live)
    open(os.path.join(live, "REPLAY_ROOT"), "w").write("test\n")
    write_day(live, "public", core_json("public"))
    ai = core_json("ai_trader")
    ai["ai"]["backend"] = "live"   # the AI CLI path, as the live core runs (this tree's core ships with "recorded")
    write_day(live, "ai_trader", ai)
    stub = os.path.join(tmp, "stub")
    os.makedirs(stub)
    mark = os.path.join(tmp, "ai_cli_called")
    open(os.path.join(stub, "ai_cli"), "w").write("#!/bin/sh\necho called >> '%s'\nexit 97\n" % mark)
    os.chmod(os.path.join(stub, "ai_cli"), 0o755)
    env = {"PATH": stub + ":/usr/bin:/bin", "HOME": tmp, "OSA_AI_CLI": os.path.join(stub, "ai_cli"), "OSA_PROD_DATA": live, "TZ": "America/New_York",
           "OSA_LIVE_DATA": os.path.join(tmp, "nowhere")}
    r = run([OSA, "replay", "day", "--data", live, "--now", DAY + "T10:43", "--osa-data", empty], env)
    check(r.returncode == 0, "the live day plays (rc %d: %s)" % (r.returncode, r.stderr[-400:]))
    pj = os.path.join(live, "cores", "public", DAY, "journal.jsonl")
    check(os.path.exists(pj), "the rules core wrote its journal")
    fills = [l for l in open(pj)] if os.path.exists(pj) else []
    check(any('"type":"fill"' in l for l in fills), "the rules core traded the made-up day (a fill)")
    # the AI core's calls: the early minutes past the stale limit, the last ones refused by no_ai_calls (none recorded)
    dec = open(os.path.join(live, "cores", "ai_trader", DAY, "decisions.jsonl")).read()
    check("not asked: the minute was past" in dec, "the AI core's past minutes were not asked")
    check("osa replay day: no AI calls (A499): no AI CLI call" in dec, "the AI core's recent minutes were refused by no_ai_calls")
    check(not os.path.exists(mark), "no AI call while the live day played (no_ai_calls)")
    notes = [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")]
    check(any("recovered" in n.get("note", "") for n in notes), "the cores were replayed from inputs.jsonl")

    # 3. the script: the same binary, old and new, give the live journals
    out = os.path.join(tmp, "out")
    r = run([sys.executable, "-I", SCRIPT, "--day", DAY, "--new", OSA, "--old", OSA, "--live", live, "--until", "10:40",
             "--osa-data", empty, "--ooa-data", "", "--out", out, "--json"])
    check(r.returncode == 0, "same binary: rc 0 (rc %d: %s %s)" % (r.returncode, r.stdout[-600:], r.stderr[-400:]))
    res = json.loads(r.stdout) if r.stdout.startswith("{") else {}
    for c in ("public", "ai_trader"):
        row_ = res.get("cores", {}).get(c, {})
        check(row_.get("new_vs_live", {}).get("same") is True, c + ": the replay equals the live journal")
        check(row_.get("new_vs_old", {}).get("same") is True, c + ": new equals old")
    for label in ("new", "old"):
        check(res.get("runs", {}).get(label, {}).get("ai_call_attempts") == [], label + ": no AI call attempted")
    check(not os.path.exists(os.path.join(out, "new", "AI_CALL_ATTEMPT")), "the stub was never run")

    # 4. a live journal that differs is found, with its first line
    lines = open(pj).read().splitlines()
    fi = [i for i, l in enumerate(lines) if '"type":"fill"' in l]
    if fi:
        j = json.loads(lines[fi[0]])
        j["price"] = j.get("price", 0) + 1
        lines[fi[0]] = json.dumps(j, separators=(",", ":"), sort_keys=True)
        open(pj, "w").write("\n".join(lines) + "\n")
        r = run([sys.executable, "-I", SCRIPT, "--day", DAY, "--new", OSA, "--live", live, "--until", "10:40",
                 "--cores", "public", "--osa-data", empty, "--ooa-data", "", "--out", out])
        check(r.returncode == 1, "a changed live journal: rc 1 (rc %d)" % r.returncode)
        check("DIFFERENT" in r.stdout and "fills differ" in r.stdout and "first at line %d" % (fi[0] + 1) in r.stdout,
              "the difference is told with its first line: " + r.stdout[-500:])

    # 5. a binary that runs the AI CLI is caught by the stub
    fake = os.path.join(tmp, "fake_osa")
    open(fake, "w").write("#!/bin/sh\nai_cli -p hello >/dev/null 2>&1\nexit 0\n")
    os.chmod(fake, 0o755)
    r = run([sys.executable, "-I", SCRIPT, "--day", DAY, "--new", fake, "--live", live, "--until", "10:40",
             "--cores", "ai_trader", "--osa-data", empty, "--ooa-data", "", "--out", out])
    check(r.returncode == 2 and "AI CALL ATTEMPT" in r.stdout, "an AI CLI call is caught (rc %d: %s)" % (r.returncode, r.stdout[-300:]))

    # 5b. a renamed build (A499 for the rename): --env-prefix also sets the variables under its prefix; the own names stay
    envdump = os.path.join(tmp, "env_osa")
    open(envdump, "w").write("#!/bin/sh\nenv > \"$HOME/../ENV_SEEN\"\nexit 0\n")
    os.chmod(envdump, 0o755)
    r = run([sys.executable, "-I", SCRIPT, "--day", DAY, "--new", envdump, "--live", live, "--until", "10:40",
             "--cores", "public", "--osa-data", empty, "--ooa-data", "", "--env-prefix", "NEXT_", "--out", out])
    seen = open(os.path.join(out, "new", "ENV_SEEN")).read() if os.path.exists(os.path.join(out, "new", "ENV_SEEN")) else ""
    root_new = os.path.join(out, "new")
    check("NEXT_DATA=" + root_new in seen and "OSA_PROD_DATA=" + root_new in seen, "both prefixes name the scratch root")
    check("NEXT_LIVE_DATA=" + os.path.realpath(live) in seen and "NEXT_PIN_REPLAY=0" in seen, "the renamed guard variables")
    check(not any(k in seen for k in ("KEY=", "SECRET=", "TOKEN=")), "no key variable in the replay's environment")
    r = run([sys.executable, "-I", SCRIPT, "--day", DAY, "--new", OSA, "--live", live, "--env-prefix", "osa", "--out", out])
    check(r.returncode == 64, "a bad --env-prefix is refused")

    # 5c. the rename's exact case (--new-env): the renamed build's data root is NEXT_DATA and its OSA_DATA means
    # the old OSA's ~/osa_data; only the mapped names are set for the new binary, so OSA_DATA is never the scratch root
    osa_dir = os.path.join(tmp, "osa_data_dir")
    os.makedirs(osa_dir, exist_ok=True)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(os.path.join(live, "news", "items"), exist_ok=True)   # the halt source's file goes into the scratch root
    open(os.path.join(live, "news", "items", DAY + ".jsonl"), "w").write('{"kind": "news", "title": "x"}\n')
    r = run([sys.executable, "-I", SCRIPT, "--day", DAY, "--new", envdump, "--live", live, "--until", "10:40",
             "--cores", "public", "--osa-data", osa_dir, "--ooa-data", "", "--out", out,
             "--new-env", "NEXT_DATA=data", "--new-env", "NEXT_LIVE_DATA=live_data",
             "--new-env", "OSA_DATA=osa_data", "--new-env", "NEXT_PIN_REPLAY=pin_replay"])
    seen = open(os.path.join(out, "new", "ENV_SEEN")).read() if os.path.exists(os.path.join(out, "new", "ENV_SEEN")) else ""
    lines = dict(l.split("=", 1) for l in seen.splitlines() if "=" in l)
    check(lines.get("NEXT_DATA") == os.path.join(out, "new"), "NEXT_DATA is the scratch root: %s" % lines.get("NEXT_DATA"))
    check(lines.get("OSA_DATA") == os.path.realpath(osa_dir), "OSA_DATA is old_osa's data: %s" % lines.get("OSA_DATA"))
    check(lines.get("NEXT_LIVE_DATA") == os.path.realpath(live) and lines.get("NEXT_PIN_REPLAY") == "0", "the live guard and pin")
    check(not any(k in lines for k in ("OSA_PROD_DATA", "OSA_LIVE_DATA", "OSA_PIN_REPLAY")), "no own name for the mapped new binary")
    check(os.path.isfile(os.path.join(out, "new", "news", "items", DAY + ".jsonl")), "the day's news items are copied (halts)")
    for bad in (["--new-env", "OSA_DATA=bogus"], ["--new-env", "osa=data"], ["--new-env", "OSA_DATA=osa_data"]):
        r = run([sys.executable, "-I", SCRIPT, "--day", DAY, "--new", OSA, "--live", live, "--out", out] + bad)
        check(r.returncode == 64, "a bad --new-env is refused: %s" % bad)

    # 6. the script never writes into the live root
    r = run([sys.executable, "-I", SCRIPT, "--day", DAY, "--new", OSA, "--live", live, "--out", os.path.join(live, "x")])
    check(r.returncode == 64, "--out inside the live root is refused")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("day_diff: %d failures" % len(fails))
sys.exit(1 if fails else 0)

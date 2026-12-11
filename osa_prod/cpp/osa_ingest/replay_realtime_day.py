#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
# replay_realtime_day.py - 11/14/2026 (osa-realtime-extractor): replays one real day's news lines through the real
# writer (osa_ingest --once --ship-log, object notes on) into a throwaway realtime set, copied by gxrepl to a local
# copy that keeps its by_*.btx object by object (derived_apply = incremental, derived_extractor = osa_realtime) or
# by rebuild (derived_apply = rebuild: osa_ingest --rebuild-index), and checks after every --check-every chunks and
# at the end that the copy's five indexes are key for key the primary writer's own, and a rebuild's.
#
#   python3 replay_realtime_day.py --gxrepl-bin GXREPL_BUILD --ingest OSA_INGEST --news REAL_NEWS_JSONL
#                                  --day YYYY-MM-DD [--method incremental|rebuild] [--chunk 100] [--pause 1.0]
#                                  [--check-every 10] [--out DIR]
#
# Nothing real is written: the news file is read (a snapshot copy is taken first), every folder is under a
# temporary directory, the gxrepl pair talks on 127.0.0.1 with the test suite's throwaway certificates. Each
# --once is a writer restart (an open record: the copy verifies the stream), the realtime writer's worst case.
# Every process runs at nice 19 / ionice idle. Results: DIR/replay.json.

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "3plibs", "datareel", "utils", "gxrepl"))
import test_gxrepl as T                                      # noqa: E402

NICE = ["nice", "-n", "19", "ionice", "-c3"]


def run(cmd, env=None, timeout=1800):
    return subprocess.run(NICE + cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                          timeout=timeout)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gxrepl-bin", required=True, help="the folder with gxrepl (cpp/gxrepl_build) and osa_realtime_check")
    ap.add_argument("--ingest", required=True)
    ap.add_argument("--news", required=True)
    ap.add_argument("--day", required=True)
    ap.add_argument("--method", default="incremental")
    ap.add_argument("--chunk", type=int, default=100)
    ap.add_argument("--pause", type=float, default=1.0)
    ap.add_argument("--check-every", type=int, default=10)
    ap.add_argument("--max-lines", type=int, default=0)
    ap.add_argument("--out", default="")
    # 11/15/2026 (osa-perobject-74): faults while the day replays, each at its own chunk, spread over the day:
    # writer = kill -9 of osa_ingest --once in the middle of its run (its journal is recovered by the next run),
    # server = kill -9 of the copy's gxrepl serve, client = kill -9 of the workstation's gxrepl run,
    # scratch = the copy restarted with GXREPL_TEST_CRASH_IN_SCRATCH=1 (a GXREPL_TEST_HOOKS build of
    # cpp/gxrepl_build only): it dies with a batch's index pages staged, then restarts normally.
    ap.add_argument("--faults", default="", help="comma list of writer,server,client,scratch (each may repeat)")
    a = ap.parse_args()
    faults = [f for f in a.faults.split(",") if f]
    for f in faults:
        if f not in ("writer", "server", "client", "scratch"):
            raise SystemExit("unknown fault " + f)
    T.BIN = os.path.abspath(a.gxrepl_bin)
    T.TMP = tempfile.mkdtemp(prefix="osa_rt_replay_")
    T.make_pki(os.path.join(T.TMP, "pki"))
    ingest = os.path.abspath(a.ingest)
    check = os.path.join(T.BIN, "osa_realtime_check")
    lines = open(a.news, "rb").read().split(b"\n")          # the snapshot: read once
    lines = [l for l in lines if l.strip()]
    if a.max_lines:
        lines = lines[:a.max_lines]
    rebuild = f"{ingest} --rebuild-index {{dir}} --stamp-lsn {{lsn}}"
    srv = ["commit_block = commit.bin@8", "include = commit.bin, sources.json", "derived = by_*.btx",
           f"derived_rebuild = {rebuild}", "derived_delay = 2", "derived_busy_rebuild = 60"]
    if a.method == "incremental":
        srv += ["derived_apply = incremental", "derived_extractor = osa_realtime", "derived_source = events.gxd",
                "derived_count = by_time.btx"]
    cli = ["commit_block = commit.bin@8", "include = commit.bin, sources.json", "derived = by_*.btx",
           "verify_interval = 0", "full_verify_interval = 0"]
    env = T.Env("replay", {"rt": {"server": srv, "client": cli}})
    ws_old, aws = env.roots["rt"]
    data, var, db = (os.path.join(env.dir, x) for x in ("data", "var", "db"))
    ws = os.path.join(var, "osa_monitor", "realtime")
    os.makedirs(ws)
    with open(env.cli_conf) as f:
        c = f.read().replace(f"root = {ws_old}", f"root = {ws}")
    with open(env.cli_conf, "w") as f:
        f.write(c)
    for conf in (env.srv_conf, env.cli_conf):              # production's message size (4 MB), not the suite's
        with open(conf) as f:
            c = f.read().replace("max_message = 262144", "max_message = 4194304")
        with open(conf, "w") as f:
            f.write(c)
    news = os.path.join(db, "news", "store", a.day, "news.jsonl")       # $OSAdb/news/store (--db)
    os.makedirs(os.path.dirname(news))
    open(news, "wb").close()
    now = f"{a.day}T23:30:00Z"                                # 18:30 ET: the day is today, not archived
    # 11/15/2026: object notes by --ship-objects (the production flag), never the environment
    ienv = dict(os.environ, OSA_DATA=data, OSAdata=data, OSAvar=var, OSAdb=db)
    ienv.pop("GXDSHIP_OBJECTS", None)
    icmd = [ingest, "--once", "--now", now, "--data", data, "--var", var, "--db", db, "--no-publish",
            "--ship-log", ws, "--ship-log-derived", "by_*.btx"] + (["--ship-objects"] if a.method == "incremental" else [])
    out = {"day": a.day, "method": a.method, "lines": len(lines), "chunk": a.chunk, "checks": [], "started": time.strftime("%H:%M:%S")}

    def compare(tag):
        # the copy against the primary's own indexes, and against a rebuild of a copy of the copy
        end = time.time() + 600
        prim, copy = os.path.join(ws, a.day), os.path.join(aws, a.day)
        while time.time() < end:
            if not os.path.exists(os.path.join(copy, "commit.bin")):
                time.sleep(0.5)
                continue
            if T.gen_of(os.path.join(prim, "commit.bin")) == T.gen_of(os.path.join(copy, "commit.bin")) and \
               "INDEXES" not in T.torn(env).stdout:
                break
            time.sleep(0.5)
        r1 = run([check, copy, "--compare-only", prim])
        tmp = os.path.join(env.dir, "rebuilt", a.day)
        shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)
        os.makedirs(tmp)
        for f in ("events.gxd", "commit.bin"):
            shutil.copy2(os.path.join(copy, f), os.path.join(tmp, f))
        shutil.copy2(os.path.join(aws, "sources.json"), os.path.join(os.path.dirname(tmp), "sources.json"))
        rb = run([ingest, "--rebuild-index", tmp, "--stamp-lsn", "0"])
        r2 = run([check, copy, "--compare-only", tmp]) if rb.returncode == 0 else rb
        log = open(os.path.join(env.dir, "server.log")).read()
        res = {"at": tag, "copy_vs_primary": r1.returncode == 0, "copy_vs_rebuild": r2.returncode == 0,
               "rebuilds": log.count(": " + a.day + ": derived indexes rebuilt"),
               "rebuild_needed": log.count(": " + a.day + ": derived indexes: rebuild needed"),
               "detail": (r1.stdout + r2.stdout)[-1500:] if (r1.returncode or r2.returncode) else ""}
        out["checks"].append(res)
        print(f"  {tag}: {json.dumps({k: v for k, v in res.items() if k != 'detail'})}", flush=True)
        if res["detail"]:
            print(res["detail"], flush=True)

    env.start_server()
    env.start_client()
    t0 = time.time()
    nchunks = (len(lines) + a.chunk - 1) // a.chunk
    # each fault at its own chunk, evenly over the day (never the first chunk: the copy is stamped first)
    at = {max(2, (k + 1) * nchunks // (len(faults) + 1)): f for k, f in enumerate(faults)}
    out["faults"] = []

    def fault(kind, n):
        rec = {"chunk": n, "fault": kind}
        if kind == "server":
            env.server.kill(); env.server.wait(30)
            env.start_server()
        elif kind == "client":
            env.client.kill(); env.client.wait(30)
            env.start_client()
        out["faults"].append(rec)
        print(f"  fault {json.dumps(rec)}", flush=True)

    # 11/15/2026: the scratch fault needs batches to arrive while the hooked copy runs: it starts before a chunk's
    # writer run, and the copy's exit (9: killed with the batch's index pages staged) is checked after each later
    # chunk (up to 5), then the copy starts normally
    scratch = None

    def scratch_poll(n, final=False):
        nonlocal scratch
        if scratch is None:
            return
        end = time.time() + (120 if final or n - scratch["chunk"] >= 5 else 20)
        while time.time() < end and env.server.poll() is None:
            time.sleep(0.2)
        rc = env.server.poll()
        if rc is None and not final and n - scratch["chunk"] < 5:
            return
        scratch["exit"] = rc
        if rc is None:
            env.server.terminate(); env.server.wait(30)
        env.start_server()
        out["faults"].append(scratch)
        print(f"  fault {json.dumps(scratch)}", flush=True)
        scratch = None

    try:
        n = 0
        for i in range(0, len(lines), a.chunk):
            with open(news, "ab") as f:
                f.write(b"\n".join(lines[i:i + a.chunk]) + b"\n")
            kind = at.get(n + 1)
            if kind == "scratch":
                env.server.terminate(); env.server.wait(30)
                env.start_server(extra_env={"GXREPL_TEST_CRASH_IN_SCRATCH": "1"})
                scratch = {"chunk": n + 1, "fault": "scratch"}
            if kind == "writer":
                p = subprocess.Popen(NICE + icmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ienv)
                time.sleep(0.15)
                p.kill(); p.wait(60)
                out["faults"].append({"chunk": n + 1, "fault": "writer", "exit": p.returncode})
                print(f"  fault writer at chunk {n + 1}: exit {p.returncode}", flush=True)
            r = run(icmd, env=ienv)
            if r.returncode != 0:
                raise SystemExit("osa_ingest --once failed: " + r.stdout[-2000:])
            n += 1
            if kind in ("server", "client"):
                fault(kind, n)
            scratch_poll(n)
            if a.check_every and n % a.check_every == 0:
                compare(f"chunk {n} ({min(i + a.chunk, len(lines))} lines)")
            time.sleep(a.pause)
        scratch_poll(n, final=True)
        compare("end")
    finally:
        env.stop()
    out["secs"] = round(time.time() - t0, 1)
    # review 2: equal indexes are not enough: per-object must not have fallen back to rebuilds (one rebuild, the
    # first copy, at most; never "rebuild needed")
    last = out["checks"][-1] if out["checks"] else {}
    # 11/15/2026: each fault may cost the day one rebuild (DERIVED_APPLY_STATUS.md, "known costs"), never more, and
    # the breaker must stay off
    nf = len(faults)
    log = open(os.path.join(env.dir, "server.log")).read()
    out["breaker"] = "derived_apply back on rebuild" in log
    out["alerts"] = [l for l in log.splitlines() if "ALERT" in l][-10:]
    # 11/15/2026: a verify that repairs the day's events.gxd by files ("copied by files, not by the ship log": a verify
    # racing the next writer's commit) drops the stamps: one rebuild each, accepted (time, never correctness)
    out["by_files"] = log.count(": " + a.day + ": derived indexes: rebuild needed: copied by files")
    other_needed = last.get("rebuild_needed", 99) - out["by_files"]
    out["ok"] = all(c["copy_vs_primary"] and c["copy_vs_rebuild"] for c in out["checks"]) and bool(out["checks"]) and \
        (a.method != "incremental" or (last.get("rebuilds", 99) <= 1 + nf + out["by_files"] and other_needed <= nf
                                       and not out["breaker"])) and \
        all(f.get("exit") == 9 for f in out["faults"] if f["fault"] == "scratch")
    d = a.out or T.TMP
    os.makedirs(d, exist_ok=True)
    json.dump(out, open(os.path.join(d, "replay.json"), "w"), indent=1)
    print(f"replay {a.method}: {'OK' if out['ok'] else 'DIFFERENT'} in {out['secs']} s; {d}/replay.json; work {T.TMP}")
    if out["ok"] and not a.out:
        pass
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""make_inputs.py ROOT [zst|gz]: writes an invented replay archive scene under ROOT (no real data anywhere):

  ROOT/osa      a stock project data root: production and core run-input stamps (short_bias, ported; qzrogue, not
                ported; qzextra, ported through retention.json extra_cores), archived lists, ledgers, AI plan files
  ROOT/v2       the twin's data root: its own stamps (core v2 and v2_qz)
  ROOT/arc      the archive base: replay/retention.json, unpacked days for trim and pack, packed days for cap

Ages, with today 2026-12-15 15:00 US Eastern: 20261211 tier 1; 20260918 tier 2; 20251020 tier 3; 20261215 open.
The pack files of the packed days are named .t1.tar.<ext> / .t2.tar.<ext> (zst: the engine's names, gz: the twin's);
a dry run never opens them. Every file time is fixed (2026-12-11 12:00 UTC) except one stamp written "now", which
the runs pass must leave for later."""
import hashlib
import json
import os
import sys

OLD = 1797000000   # 2026-12-11 (UTC), a fixed past time


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def stamp_set(path, seed):
    """One run-input set: a few small invented files."""
    put(path + "/inputs.json", json.dumps({"run": seed, "tickers": ["QZAA", "QZBB"]}, sort_keys=True) + "\n")
    put(path + "/bars.jsonl", "".join('{"t":%d,"c":%d}\n' % (i, 1000 + i * 7 + len(seed)) for i in range(5)))
    put(path + "/screens/gainers.csv", "Ticker,Change\nQZAA,12.5\nQZBB,9.1\n")


def sums(path):
    names = []
    for dp, _, fns in os.walk(path):
        for n in fns:
            if n not in (".done", "SHA256SUMS"):
                names.append("./" + os.path.relpath(os.path.join(dp, n), path))
    lines = []
    for n in sorted(names):
        with open(os.path.join(path, n[2:]), "rb") as f:
            lines.append("%s  %s\n" % (hashlib.sha256(f.read()).hexdigest(), n))
    put(path + "/SHA256SUMS", "".join(lines))
    put(path + "/.done", "2026-12-11T12:00:00+00:00\n")


def archived_set(arc, day, core, st):
    p = "%s/replay/sip_run_inputs/%s/%s/%s" % (arc, day, core, st)
    stamp_set(p, core + st)
    sums(p)
    return p


def stamps(day, times):
    return ["%s_%s" % (day, t) for t in times]


def main(root, ext):
    osa, twin, arc = root + "/osa", root + "/v2", root + "/arc"
    # ---- sources for runs ----
    for st in stamps("20261214", ["093000", "094000", "095000"]):
        stamp_set("%s/var/osa_sip_run_cpp/driver/%s" % (osa, st), "p" + st)
        put("%s/screeners/sip/reports/archive/sip_daytrade_regular_%s.csv" % (osa, st), "Ticker,Score\nQZAA,81\n")
    for st in stamps("20261214", ["093500"]):
        stamp_set("%s/cores/short_bias/var/osa_sip_run_cpp/driver/%s" % (osa, st), "s" + st)
        stamp_set("%s/cores/qzrogue/var/osa_sip_run_cpp/driver/%s" % (osa, st), "r" + st)
    stamp_set("%s/var/osa_sip_run_cpp/driver/not_a_stamp" % osa, "x")
    for st in stamps("20261214", ["100000", "101000"]):
        stamp_set("%s/var/osa_sip_run_cpp/driver/%s" % (twin, st), "v" + st)
    stamp_set("%s/cores/qz/var/osa_sip_run_cpp/driver/20261214_100500" % twin, "q")
    # an already archived v2 stamp (.done in the archive, no .archived marker yet)
    stamp_set("%s/var/osa_sip_run_cpp/driver/20261211_150000" % twin, "v-old")
    # ---- ledgers and AI plans (decision times) ----
    put("%s/trading/webull/acct1/2026-12-11_decisions.jsonl" % osa,
        '{"event":"placed","time":"2026-12-11T10:05:30-05:00","symbol":"QZAA"}\n'
        '{"event":"heartbeat","time":"2026-12-11T10:40:00-05:00"}\n'
        '{"event":"flattened","time":"2026-12-11T15:55:00-05:00","symbol":"QZAA"}\n'
        '{"event":"placed","time":"2026-12-10T09:31:00-05:00"}\n')
    put("%s/cores/short_bias/agent/2026-12-11/trade_plan_20261211_101500.json" % osa, '{"plan":"QZBB"}\n')
    put("%s/trading/webull/acct1/2026-09-18_decisions.jsonl" % osa,
        '{"event":"placed","time":"2026-09-18T11:12:00-04:00"}\n')
    # ---- the archive ----
    put(arc + "/replay/retention.json", json.dumps({"schema": "replay_retention/1", "extra_cores": ["qzextra"],
                                                     "note": "synthetic"}, indent=1) + "\n")
    archived_set(arc, "20261211", "v2", "20261211_150000")
    t1 = ["093000", "093500", "094000", "095000", "100000", "100500", "101000", "101500", "102000", "103000",
          "110000", "113000", "120000", "155000"]
    for st in stamps("20261211", t1):
        archived_set(arc, "20261211", "production", st)
    for st in stamps("20261211", ["093000", "100000", "101000", "102000"]):
        archived_set(arc, "20261211", "short_bias", st)
        archived_set(arc, "20261211", "qzrogue", st)
        archived_set(arc, "20261211", "qzextra", st)
    for st in stamps("20260918", ["093000", "103000", "110500", "111500", "120000", "150000"]):
        archived_set(arc, "20260918", "production", st)
    for st in stamps("20260918", ["093000", "150000"]):
        archived_set(arc, "20260918", "qzrogue", st)
    for st in stamps("20251020", ["093000", "120000"]):
        archived_set(arc, "20251020", "production", st)
    for st in stamps("20261215", ["093000", "100000"]):
        archived_set(arc, "20261215", "production", st)
    # trimmed days, ready to pack (20261208 good; 20261209 one file changed after its sums)
    for day, tier in (("20261208", 1), ("20261209", 1)):
        for st in stamps(day, ["093000", "155000"]):
            archived_set(arc, day, "production", st)
        archived_set(arc, day, "v2", day + "_120000")
        put("%s/replay/sip_run_inputs/%s/.trimmed" % (arc, day), "tier=%d 2026-12-10T20:30:00-05:00\n" % tier)
    put("%s/replay/sip_run_inputs/20261209/production/20261209_093000/bars.jsonl" % arc, '{"t":0,"c":1}\n')
    # packed days for cap
    for rel in ("2026/12/10/sip_run_inputs/production.t1", "2026/09/01/sip_run_inputs/production.t1",
                "2026/09/01/sip_run_inputs/v2.t1", "2025/01/06/sip_run_inputs/production.t2",
                "2025/01/07/sip_run_inputs/production.t1"):
        put("%s/replay/%s.tar.%s" % (arc, rel, ext), "not opened by a dry run\n")
    for dp, dns, fns in os.walk(root):
        for n in dns + fns:
            os.utime(os.path.join(dp, n), (OLD, OLD), follow_symlinks=False)
    os.utime(root, (OLD, OLD))
    # one fresh stamp: the runs pass waits for it
    stamp_set("%s/var/osa_sip_run_cpp/driver/20261214_101500" % osa, "fresh")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "gz")

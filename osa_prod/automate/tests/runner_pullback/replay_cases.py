# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
# Case replay of runner_first_pullback (12/08). Fetch: bash -c 'source automate/drsecrets.sh news >/dev/null 2>&1; python3 -I fetch_bars.py BARS_DIR cases.txt'
# Run: python3 -I replay_cases.py cpp/bin/osa_trader_rules BARS_DIR cases.txt ['{"runner_fp_target_r": 1, "_gate": "none"}'] > rows.json
# cases.txt: day symbol previous_close first_core_eval(- = none) group(AH|PM), from the 12/08 premarket runs study
"""Replay of runner_first_pullback over the study cases: the C++ detector (osa_trader_rules runner.first_pullback /
first_pullback_levels) at every 5-minute trader cycle (HH:MM:10) on the 5-minute bars closed by then (aggregated from
Alpaca SIP 1-minute bars), then fills/exits on the 1-minute bars: buy limit fill within FILL_MIN minutes; exits = the
stop, Target 1 (runner_hod Target 1 mode), runner_time_stop_min, else the 11:00 data end."""
import json, subprocess, sys, os, math
RULES, BARS, CASES = sys.argv[1], sys.argv[2], sys.argv[3]
VARIANT = json.loads(sys.argv[4]) if len(sys.argv) > 4 else {}
RISK = VARIANT.pop("_risk", 250.0); MAXPOS = VARIANT.pop("_maxpos", 8250.0)
TIME_STOP = VARIANT.pop("_time_stop", 60); FILL_MIN = VARIANT.pop("_fill_min", 15)
GATE = VARIANT.pop("_gate", "eval")      # eval = not before OSA's first core evaluation; none = any cycle
MIN_GAIN = VARIANT.pop("_min_gain", 10.0)  # list_runner_min_gain_pct
END = VARIANT.pop("_end", "11:00")
S = {"runner_first_pullback": "shadow", "runner_buy_pad_pct": 0.2}
S.update(VARIANT)

def mins(t): return int(t[11:13]) * 60 + int(t[14:16])
def agg5(b1):
    out = {}
    for t, o, h, l, c, v in b1:
        m = mins(t); m5 = m - m % 5
        k = t[:11] + "%02d:%02d:00" % (m5 // 60, m5 % 60)
        if k not in out: out[k] = [k, o, h, l, c, v]
        else:
            r = out[k]; r[2] = max(r[2], h); r[3] = min(r[3], l); r[4] = c; r[5] += v
    return [out[k] for k in sorted(out)]

cases = [l.split() for l in open(CASES) if l.strip()]
calls, meta = [], []
for day, sym, ref, ev, grp in cases:
    ref = float(ref)
    b1 = json.load(open(os.path.join(BARS, f"{day}_{sym}.json")))
    b5 = agg5(b1)
    for m in range(4 * 60 + 5, mins(day + "T" + END + ":00") + 1, 5):     # cycle at m:10 sees bars starting <= m-5
        closed = [b for b in b5 if mins(b[0]) + 5 <= m]
        if not closed: continue
        sess = closed      # pre: 04:00 on; after 09:30 the carried list runner reads from 04:00 too
        calls.append({"fn": "runner.first_pullback", "args": {"bars": sess, "ref": ref, "settings": S}})
        meta.append((day, sym, m, closed[-1][4]))
p = subprocess.run([RULES], input="\n".join(json.dumps(c) for c in calls) + "\n", capture_output=True, text=True)
res = [json.loads(l) for l in p.stdout.splitlines()]
assert len(res) == len(calls), (len(res), len(calls), p.stderr[:500])
lv_calls, sig = [], []
for (day, sym, m, last), r in zip(meta, res):
    if not r["ok"]: print("ERR", day, sym, r); continue
    read, why = r["result"]
    if why: continue
    lv_calls.append({"fn": "runner.first_pullback_levels", "args": {"read": read, "settings": S}})
    sig.append((day, sym, m, read))
p = subprocess.run([RULES], input="\n".join(json.dumps(c) for c in lv_calls) + "\n", capture_output=True, text=True)
lres = [json.loads(l) for l in p.stdout.splitlines()]
signals = {}
for (day, sym, m, read), r in zip(sig, lres):
    lv, why = r["result"]
    signals.setdefault((day, sym), []).append((m, read, lv, why))

def hm(m): return "%02d:%02d" % (m // 60, m % 60)
rows = []
for day, sym, ref, ev, grp in cases:
    b1 = json.load(open(os.path.join(BARS, f"{day}_{sym}.json")))
    gate = None if (GATE == "none" or ev == "-") else mins(day + "T" + ev + ":00")
    row = {"day": day[5:], "sym": sym, "grp": grp, "eval": ev, "n_sig": 0}
    sl = signals.get((day, sym), [])
    row["n_sig"] = sum(1 for s in sl if not s[3])
    row["first_sig"] = hm(sl[0][0]) if sl else ""
    done = False
    for m, read, lv, why in sl:
        if gate is not None and m < gate: continue
        if why: row.setdefault("refused", why); continue
        # the list runner's session gain at that cycle
        if (read["last"] / float(ref) - 1) * 100 < MIN_GAIN: continue
        buy, stop, t1 = lv["Buy_Start"], lv["Stop_Exit"], lv["Sell_Target_1"]
        tcyc = m * 60 + 10
        fill = None
        for i, (t, o, h, l, c, v) in enumerate(b1):
            tm = mins(t) * 60
            if tm + 60 <= tcyc: continue      # bars that finished before the order
            if tm > tcyc + FILL_MIN * 60: break
            if l <= buy: fill = (i, t, min(o, buy) if tm >= tcyc else buy); break
        if not fill: row.setdefault("unfilled", hm(m)); continue
        i0, tf, px = fill
        shares = int(min(RISK / (px - stop) if px > stop else 0, MAXPOS / px))
        if shares <= 0: continue
        ex = None
        for j in range(i0, len(b1)):
            t, o, h, l, c, v = b1[j]
            if j == i0:      # the fill bar: only what happened after the fill is unknown; check the stop on its low pessimistically
                if l <= stop: ex = (t, min(o, stop) if o < px else stop, "stop"); break
                continue
            if l <= stop: ex = (t, min(o, stop), "stop"); break
            if h >= t1: ex = (t, max(o, t1), "target"); break
            if TIME_STOP and (mins(t) - mins(tf)) >= TIME_STOP: ex = (t, o, "time"); break
        if not ex:
            t, o, h, l, c, v = b1[-1]; ex = (t, c, "11:00")
        pnl = shares * (ex[1] - px)
        row.update({"sig": hm(m), "trig": read["trigger"], "run%": read["run_pct"], "pb%": read["pullback_pct"],
                    "entry_t": tf[11:16], "entry": round(px, 4), "stop": stop, "stop%": lv["Runner_FP_Stop_Pct"], "t1": t1,
                    "shares": shares, "exit_t": ex[0][11:16], "exit": round(ex[1], 4), "why": ex[2], "pnl": round(pnl, 2),
                    "R": round(pnl / RISK, 2), "pre": mins(tf) < 570})
        done = True
        break
    rows.append(row)
json.dump(rows, sys.stdout)

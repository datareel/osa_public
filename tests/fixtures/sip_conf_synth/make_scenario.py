# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes the synthetic scenario of the SIP confidence parity tests: python3 make_scenario.py OUT_DIR.

Everything is invented: the tickers (QW.. names with a digit), the day trade lists of four sessions days (pre-market,
day and after-hours lists in the archive, the current list), their 1-minute-ish bars (seeded random walks, one bar
each 5 minutes) and the stock project's validation files the seed reads (learning.jsonl, the validation CSVs, the
recorded session scores). The plans are chosen so the replays reach targets, stops, flat ends and no entries.

  OUT_DIR/osa       the stock project's data (read only: the seed)
  OUT_DIR/prod_root        the twin's data root ($OSA_PUBLIC_DATA; the lists under staging/osa_data)
  OUT_DIR/fx/bars   the bars (FixtureSource)

The expected files under ./expected come from the reference engine on this scenario (README.md there)."""
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.join(REPO, "python"))   # the package osa

from osa.calendar import market as mk  # noqa: E402

DAYS = ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]
SEED_DAYS = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
SETUPS = ["Full size", "Scale in", "Hold off", "Starter"]
RISKS = ["Low", "Medium", "High"]
HEAD = ("DT_Rank,Session_Day,Ticker,Company,Day_Trade_Score,Sessions,Collapse_Risk,Entry_Style,Buy_Start,Add_Price,"
        "Stop_Exit,Sell_Target_1,Sell_Target_2,Sell_Target_3,Sell_Target_4,Warnings,Earnings_Timing,Session_Phase")
SYMS = ["QW%s%d" % (c, n) for c in "ABCDEF" for n in (1, 2)]
# the steps the tests run (both engines): argv after the command name, with {fx}, {osa}
STEPS = [
    ["seed-outcomes", "--osa-data", "{osa}"],
    ["outcomes", "--day", "2026-12-11", "--bars", "{fx}", "--now", "1797012000"],          # 12/11 13:00 ET: live
    ["session_scores", "--day", "2026-12-11", "--bars", "{fx}", "--now", "1797012000"],
    ["validate", "--day", "2026-12-08", "--bars", "{fx}", "--now", "1797296401"],
    ["validate", "--day", "2026-12-09", "--bars", "{fx}", "--now", "1797296401"],
    ["validate", "--day", "2026-12-10", "--bars", "{fx}", "--now", "1797296401"],
    ["validate", "--day", "2026-12-11", "--bars", "{fx}", "--now", "1797296401"],
    ["session_scores", "--bars", "{fx}", "--now", "1797296401"],
    ["confidence", "--min-samples", "5", "--now", "1797296401"],
    ["confidence", "--min-samples", "6", "--lookback", "3", "--own-min", "10", "--now", "1797296401"],
]

def run_steps(out, cmd):
    """run STEPS on a scenario folder with an engine command (a list: argv before the step's command); returns
    {"step<N>": stdout} and leaves the files under out. The environment points every root into out."""
    import subprocess
    env = dict(os.environ)
    env.update({"OSA_PROD_DATA": out + "/prod_root", "OSA_PUBLIC_DATA": out + "/prod_root", "OSA_DATA": out + "/osa",
                "HOME": out + "/home", "TZ": "UTC"})
    got = {}
    for i, step in enumerate(STEPS):
        argv = [a.replace("{fx}", out + "/fx").replace("{osa}", out + "/osa") for a in step]
        p = subprocess.run(cmd + argv, env=env, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=300)
        got["step%d" % i] = "rc %d\n" % p.returncode + p.stdout.decode("utf-8", "replace")
    return got


def _p(x):
    return "%.2f" % x


def _iso(t):
    z = t // 86400
    s = t % 86400
    return "%sT%02d:%02d:%02dZ" % (mk.iso(mk.civil_from_days(z)), s // 3600, s // 60 % 60, s % 60)


def _bars(rng, day, start_px, plan):
    """bars every 5 minutes from 04:00 to 20:00 ET whose path follows the plan's fate in each session"""
    out = []
    px = start_px
    d = mk.parse_date(day)
    for phase, (m0, m1) in (("pre", (240, 570)), ("regular", (570, 960)), ("post", (960, 1200))):
        fate = plan[phase]
        n = (m1 - m0) // 5
        buy, stop, t = fate["buy"], fate["stop"], fate["targets"]
        if fate["fate"] == "target":
            path = [buy * 1.004, buy * 0.998] + [buy + (t[min(3, fate["hits"]) - 1] + 0.02 - buy) * k / 8.0
                                                for k in range(1, 9)]
        elif fate["fate"] == "stop":
            path = [buy * 1.004, buy * 0.997, buy * 0.99, stop * 0.995]
        elif fate["fate"] == "flat":
            path = [buy * 1.003, buy * 0.999, buy * 1.01, buy * 1.005]
        else:  # no entry: stays above the buy
            path = [buy * 1.03, buy * 1.04, buy * 1.025, buy * 1.05]
        for k in range(n):
            tgt = path[min(len(path) - 1, k * len(path) // n)]
            o = px
            c = tgt * (1 + rng.gauss(0, 0.0015))
            h = max(o, c) * (1 + abs(rng.gauss(0, 0.001)))
            lo = min(o, c) * (1 - abs(rng.gauss(0, 0.001)))
            if fate["fate"] == "none":
                lo = max(lo, buy * 1.002)
            out.append({"t": _iso(mk.from_et(d, m0 + 5 * k)), "o": round(o, 2), "h": round(max(h, o, c), 2),
                        "l": round(min(lo, o, c), 2), "c": round(c, 2), "v": float(rng.randint(500, 9000))})
            px = c
        px = path[-1]
    return out


def build(out):
    rng = random.Random(20261211)
    st = os.path.join(out, "prod_root", "staging", "osa_data")
    hist = os.path.join(st, "screeners/sip/reports/archive/history")
    osa = os.path.join(out, "osa")
    fx = os.path.join(out, "fx", "bars")
    for d in (hist, fx, os.path.join(osa, "screeners/sip/validation"),
              os.path.join(osa, "screeners/sip/reports/archive/history"), os.path.join(out, "home")):
        os.makedirs(d, exist_ok=True)
    bars = {s: [] for s in SYMS}
    fates = ["target", "target", "stop", "flat", "none", "target", "stop", "target"]
    for di, day in enumerate(DAYS):
        ymd = day.replace("-", "")
        plan = {}
        lists = {"pre": [], "regular": [], "post": []}
        for si, sym in enumerate(SYMS):
            base = 5 + 3 * si + di
            plan[sym] = {}
            for phase in ("pre", "regular", "post"):
                buy = round(base * (1 + 0.01 * (si % 3)), 2)
                stop = round(buy * 0.95, 2)
                targets = [round(buy * (1 + 0.02 * k), 2) for k in range(1, 5)]
                fate = fates[(si + di * 3 + len(phase)) % len(fates)]
                plan[sym][phase] = {"buy": buy, "stop": stop, "targets": targets, "fate": fate,
                                    "hits": 1 + (si + di) % 4}
                score = 30 + (si * 7 + di * 11 + len(phase) * 5) % 60
                row = [0, day, sym, sym + " Synthetic", "%.1f" % score,
                       ["Pre-market", "After hours; Pre-market", "Market hours"][si % 3], RISKS[(si + di) % 3],
                       SETUPS[(si + len(phase)) % 4], _p(buy), _p(buy * 0.97) if si % 2 else "", _p(stop)] + \
                    [_p(x) for x in targets] + \
                    ["gap risk; thin float" if (si + di) % 4 == 0 else "", "after close" if si == 5 else "",
                     phase]
                lists[phase].append(row)
            bars[sym] += _bars(rng, day, base * 1.02, plan[sym])
        for phase, stamp in (("pre", "070001"), ("regular", "092504"), ("post", "163001")):
            rows = sorted(lists[phase], key=lambda r: -float(r[4]))[:8]
            for k, r in enumerate(rows):
                r[0] = k + 1
            text = HEAD + "\n" + "".join(",".join(str(x) for x in r) + "\n" for r in rows)
            name = ("sip_daytrade_top10_%s_%s.csv" % (ymd, stamp) if phase == "regular" else
                    "sip_daytrade_top10_%s_%s_%s.csv" % (phase, ymd, stamp))
            with open(os.path.join(hist, name), "w", encoding="utf-8") as f:
                f.write(text)
        # a later day list (after 09:30) that the replay must not use (hindsight)
        with open(os.path.join(hist, "sip_daytrade_top10_%s_101500.csv" % ymd), "w", encoding="utf-8") as f:
            f.write(HEAD + "\n1,%s,QWZ9,Late,99.0,,Low,Full size,10.00,,9.00,11.00,12.00,13.00,14.00,,,regular\n" % day)
    for sym, b in bars.items():
        with open(os.path.join(fx, sym + ".json"), "w", encoding="utf-8") as f:
            f.write(json.dumps(b) + "\n")
    # the current list (the confidence picks)
    cur = [HEAD]
    for k, sym in enumerate(SYMS[:8]):
        cur.append(",".join(str(x) for x in [k + 1, "2026-12-14", sym, sym + " Synthetic", "%.1f" % (78 - 6 * k), "",
                                             RISKS[k % 3], SETUPS[k % 4], "10.00", "", "9.50", "10.20", "10.40",
                                             "10.60", "10.80", "", "", "post" if k == 7 else "regular"]))
    with open(os.path.join(st, "screeners/sip/reports/sip_daytrade_top10.csv"), "w", encoding="utf-8") as f:
        f.write("\n".join(cur) + "\n")
    # the stock project's validation files (the seed)
    val = os.path.join(osa, "screeners/sip/validation")
    learn, scores = [], {"days": {}}
    for di, day in enumerate(SEED_DAYS):
        ymd = day.replace("-", "")
        rows, vrows = [], ["DT_Rank,Ticker,Average_Entry,Stop_Exit"]
        for k in range(6):
            sym = SYMS[(k + di) % len(SYMS)]
            buy = 8 + k + di
            score = 25 + (k * 13 + di * 9) % 70
            rows.append([k + 1, day, sym, sym + " Synthetic", "%.1f" % score, "Pre-market", RISKS[k % 3],
                         SETUPS[(k + di) % 4], _p(buy), "", _p(buy * 0.95)] + [_p(buy * (1 + 0.02 * j))
                                                                               for j in range(1, 5)] + ["", "", "regular"])
            entered = (k + di) % 5 != 0
            win = (k * 3 + di) % 5 < 3
            net = (0.012 + 0.004 * k) if win else -(0.01 + 0.003 * di)
            learn.append(json.dumps({"session_day": day, "ticker": sym, "rank": k + 1,
                                     "features": {"Collapse_Risk": RISKS[k % 3], "Warning_Count": k % 3,
                                                  "Sessions": "Pre-market"},
                                     "outcome": ("Win" if win else "Loss (stopped)") if entered else "No entry",
                                     "net_pct": net if entered else None, "net_dollars": round(net * buy * 1000, 2)
                                     if entered else 0.0, "targets_hit": (1 + k % 3) if (entered and win) else 0,
                                     "stopped": entered and not win, "entered": entered, "why": "synthetic",
                                     "predicted_score": float(score), "shares": 1000}).replace(
                ', "Sessions"', ', "Earnings_Timing": NaN, "Sessions"' if k == 2 else ', "Sessions"'))
            vrows.append("%d,%s,%s,%s" % (k + 1, sym, _p(buy * 1.001), _p(buy * 0.95)))
        with open(os.path.join(osa, "screeners/sip/reports/archive/history",
                               "sip_daytrade_top10_%s_092000.csv" % ymd), "w", encoding="utf-8") as f:
            f.write(HEAD + "\n" + "".join(",".join(str(x) for x in r) + "\n" for r in rows))
        with open(os.path.join(val, "sip_validation_%s.csv" % day), "w", encoding="utf-8") as f:
            f.write("\n".join(vrows) + "\n")
        sess = {}
        for phase, lt in (("pre", "07:00"), ("post", "16:30"), ("night", "")):
            trades = []
            for k in range(3):
                ent = (k + di) % 4 != 3
                net = 0.02 - 0.015 * ((k + di + len(phase)) % 3)
                trades.append({"Rank": k + 1, "Ticker": SYMS[(k + 2 * di) % len(SYMS)],
                               "Outcome": "Win" if net > 0 else "Loss (stopped)", "Why": "synthetic",
                               "Entered": ent, "Net_Pct": net if ent else None,
                               "Net_Dollars": round(net * 10000, 2) if ent else 0.0,
                               "Targets_Hit": 1 if net > 0 and ent else 0, "Stopped": net < 0 and ent})
            sess[phase] = {"status": "no list" if phase == "night" else "final", "list_time": lt,
                           "picks": 0 if phase == "night" else 3, "missing": [],
                           "trades": [] if phase == "night" else trades, "updated": day + " 20:00"}
        sess["regular"] = {"status": "final", "list_time": "09:30", "picks": 6, "missing": [], "trades": []}
        scores["days"][day] = {"day": day, "sessions": sess}
    scores["days"]["2026-12-05"] = {"day": "2026-12-05", "sessions": {"pre": {"status": "live", "picks": 1,
                                                                              "trades": []}}}
    with open(os.path.join(val, "learning.jsonl"), "w", encoding="utf-8") as f:
        f.write("\n".join(learn) + "\n")
    with open(os.path.join(val, "sip_session_scores.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps(scores, indent=1) + "\n")
    return out


if __name__ == "__main__":
    print(build(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "scenario")))

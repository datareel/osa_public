# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes the synthetic inputs of the market data parity tests (python3 make_inputs.py, from this folder):
  in/        the input root: the SIP report lists (QZ.. tickers with a digit, not listings; one bad cell)
  prod_root/etc/    the market config (an invented index symbol)
  recorded/  saved provider answers and index.tsv ("<file>\\t<the twin's request name>"), made by running the twin's own
             replays (runs.json) against a synthesizer: every bar is invented (seeded, deterministic), the table is
             invented. A request asked twice gets the same answer.
The expected outputs under ./expected come from the reference engine on these inputs (make_goldens.sh)."""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "python"))   # the package osa

from osa.calendar import market as cal  # noqa: E402
from osa.data.market import cli as mcli  # noqa: E402
from osa.data.market.bars import day_iso, et_day, iso_utc, parse_t  # noqa: E402
from osa.data.news.source import Fetcher, Response, full_url  # noqa: E402

NOW1 = cal.from_et(cal.Date(2026, 12, 8), 600, 30)   # Tue 10:00:30 ET (a past day: file ages never make a run stale)
NOW2 = NOW1 + 90
RUNS = [
    ["replay", "feed", "--now", str(NOW1)],
    ["replay", "feed", "--now", str(NOW2), "--symbols", "QZE5"],
    ["replay", "history", "--now", str(NOW1), "--model", "tam", "--start-1d", "2026-09-01", "--start-60m", "12",
     "--symbols", "QZM1,QZM2,QZE5,QZZ9", "--out-file", "{out}/hold_tam_bars.json"],
    ["replay", "info-table", "--now", str(NOW1)],
]
NO_BARS = {"QZZ9"}   # a symbol the provider has nothing for (missing)
BASE = {"QZM1": 12.0, "QZM2": 3.4, "QZM3": 47.5, "QZE5": 128.0, "QZX1": 410.0}


def h(*parts):
    return int(hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12], 16)


def price(sym, t, k):
    b = BASE.get(sym, 20.0)
    x = b * (1 + ((h(sym, t, k) % 2001) - 1000) / 25000.0)
    nd = (2, 4, 3, 2)[h(sym, t, "nd") % 4]
    r = round(x, nd)
    return int(r) if h(sym, t, "int") % 17 == 0 else r   # now and then a whole number as the provider gives it


def bar(sym, t, vol):
    o, c = price(sym, t, "o"), price(sym, t, "c")
    hi = round(max(o, c) * 1.004, 4)
    lo = round(min(o, c) * 0.996, 4)
    v = vol + h(sym, t, "v") % vol
    return {"t": iso_utc(t), "o": o, "h": hi, "l": lo, "c": c, "v": v, "n": 1 + v // 37,
            "vw": round((o + c) / 2, 4)}


def bars_for(sym, tf, start, end):
    if sym in NO_BARS:
        return []
    out = []
    d0, d1 = et_day(start), et_day(end)
    for d in range(d0, d1 + 1):
        if not cal.is_trading_day(cal.civil_from_days(d)):
            continue
        if tf == "1Day":
            t = cal.from_et(cal.civil_from_days(d), 0)
            if start <= t < end or (start <= t and d == d1):
                out.append(bar(sym, t, 400000))
            continue
        step, lo, hi, keep = {"1Min": (60, 240, 1200, 7), "5Min": (300, 570, 960, 3), "30Min": (1800, 570, 960, 1),
                              "1Hour": (3600, 540, 960, 3)}[tf]
        for m in range(lo, hi, step // 60):
            t = cal.from_et(cal.civil_from_days(d), m)
            if t < start or t >= end:
                continue
            if keep > 1 and h(sym, t, "keep") % keep != 0:
                continue   # a sparse tape: most minutes have no trade
            out.append(bar(sym, t, 2000 if step < 3600 else 30000))
    return out


class Synth(Fetcher):
    def __init__(self, rec):
        self.rec, self.now, self.n, self.seen = rec, NOW1, 0, {}

    def save(self, r, body):
        url = full_url(r)
        if url in self.seen:
            return Response(200, self.seen[url])
        self.n += 1
        name = "%03d_%s.%s" % (self.n, r.label, "csv" if "finviz" in r.label else "json")
        with open(os.path.join(self.rec, name), "w") as f:
            f.write(body)
        with open(os.path.join(self.rec, "index.tsv"), "a") as f:
            f.write(name + "\t" + url + "\n")
        self.seen[url] = body
        return Response(200, body)

    def get(self, r):
        p = dict(r.params)
        if r.url.endswith("/v2/stocks/bars"):
            start = parse_t(p["start"])
            end = parse_t(p["end"]) if "end" in p else self.now
            syms = p["symbols"].split(",")
            allb = {s: bars_for(s, p["timeframe"], start, end) for s in syms}
            allb = {s: v for s, v in allb.items() if v}
            if p["timeframe"] == "1Day" and len(syms) > 1 and "end" not in p and "page_token" not in p \
                    and et_day(start) < et_day(self.now) - 60:
                # the long backfill comes in two pages
                first = syms[: len(syms) // 2]
                body = json.dumps({"bars": {s: v for s, v in allb.items() if s in first}, "next_page_token": "QZPAGE2",
                                   "currency": "USD"})
                return self.save(r, body)
            if p.get("page_token") == "QZPAGE2":
                first = syms[: len(syms) // 2]
                allb = {s: v for s, v in allb.items() if s not in first}
            return self.save(r, json.dumps({"bars": allb, "next_page_token": None, "currency": "USD"}))
        if r.url.endswith("/export"):
            rows = ['"Ticker","No.","Company","Sector","Industry","Country","Market Cap","Price","Change","Volume"']
            for i, s in enumerate(sorted(BASE), 1):
                rows.append('"%s","%d","%s Invented Co","Technology","Software","USA","%.2f","%.2f","%.2f%%","%d"' % (
                    s, i, s.title(), BASE[s] * 1e3, BASE[s], (h(s) % 400 - 200) / 100.0, 10000 + h(s, "v") % 900000))
            return self.save(r, "\r\n".join(rows) + "\r\n")
        return Response(0, "", "no synthetic answer")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def main():
    for d in ("in", "prod_root", "recorded"):
        shutil.rmtree(os.path.join(HERE, d), ignore_errors=True)
    rep = os.path.join(HERE, "in/screeners/sip/reports")
    write(os.path.join(rep, "sip_candidates.csv"), "﻿Rank,Ticker,Score\n1,QZM1,0.9\n2,\"qzm2 \",0.8\n3,QZZ9,0.1\n")
    write(os.path.join(rep, "sip_movers_pre.csv"), "Ticker,Gap\nQZM3,4.5\nQZM1,3.1\nBAD$X,1.0\n")
    write(os.path.join(HERE, "prod_root/etc/market.json"), json.dumps({
        "comment": "invented: one index symbol",
        "feed": {"index_symbols": ["QZX1"], "history_period": "3mo", "recent_days": 3, "prior_period": "3d", "htf_refresh_sec": 0},
        "quotes": {}}, indent=1) + "\n")
    rec = os.path.join(HERE, "recorded")
    os.makedirs(rec)
    open(os.path.join(rec, "index.tsv"), "w").close()
    with open(os.path.join(HERE, "runs.json"), "w") as f:
        json.dump(RUNS, f, indent=1)
        f.write("\n")
    # run the twin's replays with the synthesizer in place of the recorded answers
    synth = Synth(rec)
    tmp = tempfile.mkdtemp(prefix="market_synth_")
    try:
        prod_root = os.path.join(tmp, "prod_root")
        shutil.copytree(os.path.join(HERE, "prod_root"), prod_root)
        os.environ["OSA_PUBLIC_DATA"] = prod_root
        out = os.path.join(tmp, "out")

        class Rec(mcli.RecordedFetcher):
            def load(self, d):
                return True, ""

            def get(self, r):
                return synth.get(r)
        orig = mcli.RecordedFetcher
        mcli.RecordedFetcher = Rec
        try:
            for run in RUNS:
                synth.now = int(run[run.index("--now") + 1])
                argv = [a.replace("{out}", out) for a in run] + ["--recorded", rec, "--out", out,
                                                                   "--in", os.path.join(HERE, "in")]
                rc = mcli.main(argv, io.StringIO(), io.StringIO())
                print(" ".join(run[:2]), "rc", rc)
        finally:
            mcli.RecordedFetcher = orig
    finally:
        shutil.rmtree(tmp)
    print("%d answers in %s" % (synth.n, rec))


if __name__ == "__main__":
    main()

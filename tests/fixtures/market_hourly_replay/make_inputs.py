# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes the synthetic inputs of the hourly bar store, hourly volume picks and tech bars replay parity
(tests/test_market_hourly_parity.py; python3 make_inputs.py, from this folder):
  seed/      the output root the runs start from: quote snapshots, the asset list, splits.json and a SIP list
  recorded/  saved bars answers and index.tsv ("<file>\\t<the twin's request name>"), made by running the twin's own
             replays (runs.json) against a synthesizer: every bar is invented (seeded, deterministic). A request asked
             twice gets the same answer.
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
from osa.data.market.bars import et_day, iso_utc, parse_t  # noqa: E402
from osa.data.news.source import Fetcher, Response, full_url  # noqa: E402

D1, D2 = cal.Date(2026, 12, 22), cal.Date(2026, 12, 23)   # Tuesday, Wednesday
SYMS = ["QZH%d" % i for i in range(8)] + ["QZHF", "QZHW"]   # QZHF a fund, QZHW warrants
WAKE = {"QZH1": 12, "QZH2": 6, "QZH4": 40}                    # D2: the last hour far over its normal
RUNS = [
    ["replay", "hourly-bars", "--now", str(cal.from_et(D1, 20 * 60 + 10)), "--days", "20"],
    ["replay", "hourly-bars", "--now", str(cal.from_et(D2, 600))],
    ["replay", "hv-picks", "--now", str(cal.from_et(D2, 601, 30))],
    ["replay", "hv-picks", "--now", str(cal.from_et(D2, 602))],
    ["replay", "tech-bars", "--now", str(cal.from_et(D2, 605)), "--symbols", "QZH7,bad sym"],
    ["replay", "tech-bars", "--now", str(cal.from_et(D2, 610))],
]


def h(*parts):
    return int(hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12], 16)


def base(sym):
    return 3.0 + h(sym, "base") % 4000 / 100.0


def bar(sym, t, vol):
    b = base(sym)
    o = round(b * (1 + ((h(sym, t, "o") % 2001) - 1000) / 40000.0), (2, 4, 3)[h(sym, t, "nd") % 3])
    c = round(b * (1 + ((h(sym, t, "c") % 2001) - 1000) / 40000.0), 4)
    hi, lo = round(max(o, c) * 1.003, 4), round(min(o, c) * 0.997, 4)
    return {"t": iso_utc(t), "o": o, "h": hi, "l": lo, "c": c, "v": vol, "vw": round((o + c) / 2, 4)}


def bars_for(sym, tf, start, end):
    out = []
    for d in range(et_day(start), et_day(end) + 1):
        day = cal.civil_from_days(d)
        if not cal.is_trading_day(day):
            continue
        if tf == "1Day":
            t = cal.from_et(day, 0)
            if start <= t < end:
                out.append(bar(sym, t, 300000 + h(sym, t) % 900000))
            continue
        step, keep = {"1Min": (1, 3), "5Min": (5, 1), "15Min": (15, 2), "30Min": (30, 1), "1Hour": (60, 2)}[tf]
        if tf in ("5Min", "15Min", "1Hour") and d < et_day(end) - 5:
            continue   # the tech frames: their last days only (the 1m and 5m caps are still met)
        for m in range(240, 1200, step):
            t = cal.from_et(day, m)
            if t < start or t >= end or (keep > 1 and h(sym, t, "keep") % keep):
                continue
            busy = 4 if 570 <= m < 960 else 1
            v = (800 + h(sym, t, "v") % 2400) * busy * step // 30 + 1
            if day == D2 and sym in WAKE and m >= 480:
                v *= WAKE[sym]
            if h(sym, t, "zero") % 13 == 0:
                continue   # no trade in this bar
            out.append(bar(sym, t, v))
    return out


class Synth(Fetcher):
    def __init__(self, rec):
        self.rec, self.n, self.seen = rec, 0, {}

    def get(self, r):
        url = full_url(r)
        if url in self.seen:
            return Response(200, self.seen[url])
        p = dict(r.params)
        if not r.url.endswith("/v2/stocks/bars"):
            return Response(0, "", "no synthetic answer")
        start, end = parse_t(p["start"]), parse_t(p["end"])
        allb = {s: bars_for(s, p["timeframe"], start, end) for s in p["symbols"].split(",")}
        body = json.dumps({"bars": {s: v for s, v in allb.items() if v}, "next_page_token": None, "currency": "USD"})
        self.n += 1
        name = "%03d_%s.json" % (self.n, r.label)
        with open(os.path.join(self.rec, name), "w") as f:
            f.write(body)
        with open(os.path.join(self.rec, "index.tsv"), "a") as f:
            f.write(name + "\t" + url + "\n")
        self.seen[url] = body
        return Response(200, body)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def snapshot(day, prev_day):
    s = {"_source": "alpaca_sip"}
    for i, sym in enumerate(SYMS):
        b = base(sym)
        s[sym] = {"dailyBar": {"t": cal.iso(day) + "T05:00:00Z", "c": round(b * 1.002, 4), "v": 5000 * (i + 1)},
                  "latestTrade": {"p": round(b * 1.001, 4)},
                  "prevDailyBar": {"t": cal.iso(prev_day) + "T05:00:00Z", "c": round(b, 4), "v": 100000 * (10 - i)}}
    return s


def seed(root):
    write(root + "/var/osa_sip/cache/alpaca_assets.json", json.dumps(
        [{"symbol": s, "name": "QZ %s %s" % (s, "Bull 2X ETF" if s == "QZHF" else "Warrants" if s == "QZHW" else "Inc."),
          "exchange": "NASDAQ"} for s in SYMS]))
    write(root + "/market/snapshots/sip/%d.json" % cal.from_et(D1, 18 * 60), json.dumps(snapshot(D1, cal.Date(2026, 12, 21))))
    write(root + "/market/snapshots/sip/%d.json" % cal.from_et(D2, 597), json.dumps(snapshot(D2, D1)))
    write(root + "/market/splits.json", json.dumps({"schema": "splits/1", "splits": [
        {"symbol": "QZH2", "ex_date": "2026-12-23", "new_rate": 2, "old_rate": 1}], "dividends": []}))
    write(root + "/screeners/sip/reports/sip_daytrade_top10.csv", "Ticker,Score\nQZH6,1\nQZH1,2\n")


def main():
    for d in ("seed", "recorded"):
        shutil.rmtree(os.path.join(HERE, d), ignore_errors=True)
    seed(os.path.join(HERE, "seed"))
    rec = os.path.join(HERE, "recorded")
    os.makedirs(rec)
    open(os.path.join(rec, "index.tsv"), "w").close()
    with open(os.path.join(HERE, "runs.json"), "w") as f:
        json.dump(RUNS, f, indent=1)
        f.write("\n")
    synth = Synth(rec)
    tmp = tempfile.mkdtemp(prefix="market_hourly_replay_")
    try:
        prod_root = os.path.join(tmp, "prod_root")
        os.makedirs(prod_root)
        os.environ["OSA_PUBLIC_DATA"] = prod_root
        out = os.path.join(tmp, "out")
        shutil.copytree(os.path.join(HERE, "seed"), out)

        class Rec(mcli.RecordedFetcher):
            def load(self, d):
                return True, ""

            def get(self, r):
                return synth.get(r)
        orig = mcli.RecordedFetcher
        mcli.RecordedFetcher = Rec
        try:
            for run in RUNS:
                o = io.StringIO()
                rc = mcli.main(run + ["--recorded", rec, "--out", out], o, io.StringIO())
                print(" ".join(run[:2]), "rc", rc, o.getvalue().strip()[:160])
        finally:
            mcli.RecordedFetcher = orig
    finally:
        shutil.rmtree(tmp)
    print("%d answers in %s" % (synth.n, rec))


if __name__ == "__main__":
    main()

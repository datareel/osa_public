# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes the synthetic inputs of the TAM report replay parity test (python3 make_inputs.py, from this folder):
  in/         the input root: watch lists (profiles/*/watchlists) and a top 10 CSV of invented QZ.. tickers
  prod_root/         a data root where osa_prod owns the feeds (etc/providers.json as the repo's), with news store items
              (news/items/<day>.jsonl, invented headlines)
  prod_root_yfund/   the same with only the free quoteSummary reader in the fundamentals chain
  recorded/   saved answers and index.tsv ("<file>\\t<the twin's request name>"), made by running the twin's replays
              (runs.json) against a synthesizer: daily bars (seeded random walks with up, down and sideways runs),
              option chains, the profile table and quoteSummary answers, every value invented.
The expected outputs under ./expected come from the reference engine on these inputs (make_goldens.sh)."""
import copy
import hashlib
import io
import json
import math
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.join(REPO, "python"))   # the package osa

from osa.calendar import market as cal  # noqa: E402
from osa.data.market import cli as mcli  # noqa: E402
from osa.data.market.bars import iso_utc, parse_t  # noqa: E402
from osa.data.news.item import Item, to_line  # noqa: E402
from osa.data.news.source import Fetcher, Response, full_url  # noqa: E402

DAY = cal.Date(2026, 12, 8)
NOW = cal.from_et(DAY, 18 * 60 + 30)          # Tue 18:30 ET
# ticker: (bars, start price, the drift of each run [(bars, drift per bar)], noise)
STOCKS = {
    "QZTA": (320, 20.0, [(90, 0.004), (70, -0.005), (60, 0.0), (100, 0.006)], 0.012),
    "QZTB": (260, 55.0, [(100, -0.002), (80, 0.005), (80, -0.007)], 0.015),
    "QZTC": (240, 7.5, [(120, 0.001), (120, 0.0)], 0.02),
    "QZTD": (40, 3.0, [(40, 0.01)], 0.03),          # too few bars
    "QZTE": (210, 140.0, [(70, 0.003), (70, 0.002), (70, 0.008)], 0.01),
}
RUNS = [
    {"prod_root": "prod_root", "out": "out", "argv": ["replay", "tam-report", "--now", str(NOW), "--symbols", "QZTA,QZTB,QZTC,QZTD,QZTE,bad!"]},
    {"prod_root": "prod_root", "out": "out", "argv": ["replay", "tam-report", "--now", str(NOW + 1800), "--extra", "{in}/tam_top10.csv"]},
    {"prod_root": "prod_root_yfund", "out": "out_yfund", "argv": ["replay", "tam-report", "--now", str(NOW), "--symbols", "QZTA,QZTC,QZTZ"]},
]


def h(*parts):
    return int(hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12], 16)


def noise(*parts):
    return (h(*parts) % 20001) / 10000.0 - 1.0          # -1 .. 1


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def weekdays_back(n):
    out, d = [], cal.days_from_civil(DAY)
    while len(out) < n:
        if cal.weekday(cal.civil_from_days(d)) < 5:
            out.append(d)
        d -= 1
    return out[::-1]


def series(sym):
    n, p0, runs, nz = STOCKS[sym]
    days = weekdays_back(n)
    drift = []
    for k, d in runs:
        drift += [d] * k
    out, px = [], p0
    for i, d in enumerate(days):
        o = px
        px = round(px * math.exp(drift[i] + nz * noise(sym, i)), 4)
        hi = round(max(o, px) * (1 + abs(noise(sym, i, "h")) * nz / 2), 4)
        lo = round(min(o, px) * (1 - abs(noise(sym, i, "l")) * nz / 2), 4)
        v = 100000 + h(sym, i, "v") % 900000
        if sym == "QZTE" and i % 7 == 3:
            v += 0.5                                  # a fractional volume (read as a whole number)
        out.append({"t": iso_utc(cal.from_et(cal.civil_from_days(d), 0)), "o": round(o, 4), "h": hi, "l": lo, "c": px,
                    "v": v, "n": 100 + i, "vw": round((hi + lo + px) / 3, 4)})
    return out


def expirations():
    """Fridays after DAY, as Yahoo gives them (00:00 UTC)"""
    out, d = [], cal.days_from_civil(DAY) + 1
    while len(out) < 9:
        if cal.weekday(cal.civil_from_days(d)) == 4:
            out.append(d * 86400)
        d += 7 if out else 1
    return out


def chain(sym, exp):
    last = series(sym)[-1]["c"]
    calls, puts = [], []
    for k in range(-5, 6):
        strike = round(last * (1 + k * 0.05), 0 if last > 20 else 1)
        for side, rows in (("C", calls), ("P", puts)):
            key = (sym, exp, k, side)
            c = {"contractSymbol": "%s%s%s%08d" % (sym, cal.iso(cal.civil_from_days(exp // 86400)).replace("-", "")[2:], side,
                                                   int(strike * 1000)),
                 "strike": strike, "currency": "USD", "lastPrice": round(abs(last - strike) * 0.3 + 0.5, 2),
                 "change": round(noise(*key, "ch"), 2), "percentChange": round(noise(*key, "pc") * 10, 3),
                 "openInterest": h(*key, "oi") % 3000, "bid": round(abs(last - strike) * 0.28 + 0.4, 2),
                 "ask": round(abs(last - strike) * 0.32 + 0.6, 2), "contractSize": "REGULAR",
                 "expiration": exp, "lastTradeDate": NOW - h(*key, "t") % 90000,
                 "impliedVolatility": round(0.3 + abs(noise(*key, "iv")) * 0.5, 5), "inTheMoney": (strike < last) == (side == "C")}
            if not (sym == "QZTC" and exp != expirations()[0]):
                c["volume"] = h(*key, "vo") % (2500 if side == "C" else 900)
            if k == 4 and side == "P":
                del c["openInterest"]                 # a contract without open interest
            rows.append(c)
    return calls, puts


def options_answer(sym, date):
    if sym == "QZTB":
        return json.dumps({"optionChain": {"result": None, "error": {"code": "Not Found", "description": "No data found"}}})
    exps = expirations()
    exp = date or exps[0]
    calls, puts = chain(sym, exp)
    return json.dumps({"optionChain": {"result": [{"underlyingSymbol": sym, "expirationDates": exps, "strikes": [],
                                                   "hasMiniOptions": False, "quote": {"symbol": sym},
                                                   "options": [{"expirationDate": exp, "hasMiniOptions": False,
                                                                "calls": calls, "puts": puts}]}], "error": None}})


PROFILE = {   # Shares Float (millions), Short Float, Short Ratio, Earnings Date
    "QZTA": ("180.25", "22.40%", "6.10", "12/18/2026 4:30:00 PM"),
    "QZTB": ("55.00", "31.00%", "2.20", "11/02/2026 8:30:00 AM"),
    "QZTC": ("12.10", "-", "", "2027-01-20"),
    "QZTE": ("990.00", "1.10%", "0.80", ""),
}


def profile_table():
    head = ["No.", "Ticker", "Company", "Sector", "Industry", "Country", "Shares Float", "Short Float", "Short Ratio",
            "Earnings Date"]
    rows = [[i, t, t + " Invented Co", "Technology", "Semiconductors", "USA"] + list(PROFILE[t])
            for i, t in enumerate(sorted(PROFILE), 1)]
    return "﻿" + "\r\n".join(",".join('"%s"' % c for c in r) for r in [head] + rows) + "\r\n"


def summary_answer(sym):
    if sym == "QZTZ":
        return json.dumps({"quoteSummary": {"result": None, "error": {"code": "Not Found", "description": "No data found"}}})
    return json.dumps({"quoteSummary": {"result": [{
        "defaultKeyStatistics": {"sharesShort": {"raw": 9100000}, "sharesShortPriorMonth": {"raw": 8000000},
                                 "floatShares": {"raw": 50000000}, "shortRatio": {"raw": 5.5},
                                 "dateShortInterest": {"raw": cal.from_et(cal.Date(2026, 11, 14), 0)},
                                 "shortPercentOfFloat": {"raw": 0.182} if sym == "QZTA" else {}},
        "summaryDetail": {"averageVolume": {"raw": 1500000}},
        "calendarEvents": {"earnings": {"earningsDate": [{"raw": cal.from_et(cal.Date(2026, 12, 15), 0)}]}}}],
        "error": None}})


def news_items():
    out = []
    for k, (sym, title, age_h) in enumerate([
            ("QZTA", "QZTA Invented Co raises outlook after Q3 results", 30),
            ("QZTA", "Short sellers circle QZTA Invented Co", 80),
            ("QZTA", "QZTA Invented Co names new CEO", 200),          # older than 7 days
            ("QZTB", "QZTB Invented Co wins supply contract", 5),
            ("QZTA", "  ", 3)]):
        i = Item()
        i.id = "qz%04d" % k
        i.symbols = [sym]
        i.time = NOW - age_h * 3600
        i.title = title
        i.url = ""
        i.publisher = i.api = "synthetic"
        i.publishers, i.apis = ["synthetic"], ["synthetic"]
        i.fetched = NOW - age_h * 3600 + 60
        out.append(i)
    return out


class Synth(Fetcher):
    def __init__(self, rec):
        self.rec, self.n, self.seen = rec, 0, {}

    def save(self, r, body, ext="json"):
        url = full_url(r)
        if url in self.seen:
            return Response(200, self.seen[url])
        self.n += 1
        name = "%03d_%s.%s" % (self.n, r.label, ext)
        with open(os.path.join(self.rec, name), "w") as f:
            f.write(body)
        with open(os.path.join(self.rec, "index.tsv"), "a") as f:
            f.write(name + "\t" + url + "\n")
        self.seen[url] = body
        return Response(200, body)

    def get(self, r):
        p = dict(r.params)
        u = r.url
        if u.endswith("/v2/stocks/bars"):
            start = parse_t(p["start"])
            got = {}
            for s in p["symbols"].split(","):
                if s in STOCKS:
                    got[s] = [b for b in series(s) if parse_t(b["t"]) >= start]
            if "QZTA" in got and not p.get("page_token"):     # two pages
                half = len(got["QZTA"]) // 2
                got["QZTA"] = got["QZTA"][:half]
                return self.save(r, json.dumps({"bars": got, "next_page_token": "QZpage2"}))
            if p.get("page_token"):
                got["QZTA"] = got["QZTA"][len(got["QZTA"]) // 2:]
            return self.save(r, json.dumps({"bars": got, "next_page_token": None}))
        if u.endswith("/getcrumb"):
            return self.save(r, "QZcrumb7\n", "txt")
        if "/v7/finance/options/" in u:
            return self.save(r, options_answer(u.rsplit("/", 1)[1], int(p.get("date", "0"))))
        if u.endswith("/export"):
            return self.save(r, profile_table(), "csv")
        if "/quoteSummary/" in u:
            return self.save(r, summary_answer(u.rsplit("/", 1)[1]))
        return Response(0, "", "no synthetic answer")


def main():
    for d in ("in", "prod_root", "prod_root_yfund", "recorded"):
        shutil.rmtree(os.path.join(HERE, d), ignore_errors=True)
    write(os.path.join(HERE, "in/profiles/qz/watchlists/swing.txt"), "# NAME: Swing\nqzta, QZTE # two\n\nQZTA\n")
    write(os.path.join(HERE, "in/profiles/qz/watchlists/off.txt"), "# PROC:NO\nQZTB\n")
    write(os.path.join(HERE, "in/tam_top10.csv"), "Ticker,Score\nQZTC,9\n\"QZTE\",8\n")
    with open(os.path.join(REPO, "etc/providers.json")) as f:
        prov = json.load(f)
    owner = json.dumps({"schema": "feeds_owner/1", "owner": "osa"}) + "\n"
    lines = {}
    for i in news_items():
        lines.setdefault(cal.iso(cal.to_et(i.time).date), []).append(to_line(i))
    for d, only in (("osa", None), ("prod_root_yfund", ("yfinance",))):
        p = copy.deepcopy(prov)
        if only:
            svc = p["services"]["fundamentals"]
            svc["chain"] = [c for c in svc["chain"] if c["name"] in only]
        write(os.path.join(HERE, d, "etc/providers.json"), json.dumps(p, indent=1) + "\n")
        write(os.path.join(HERE, d, "etc/feeds_owner.json"), owner)
        for day, ls in lines.items():
            write(os.path.join(HERE, d, "news/items", day + ".jsonl"), "\n".join(ls) + "\n")
    rec = os.path.join(HERE, "recorded")
    os.makedirs(rec)
    open(os.path.join(rec, "index.tsv"), "w").close()
    with open(os.path.join(HERE, "runs.json"), "w") as f:
        json.dump(RUNS, f, indent=1)
        f.write("\n")
    synth = Synth(rec)
    tmp = tempfile.mkdtemp(prefix="tam_report_synth_")
    try:
        for d in ("prod_root", "prod_root_yfund"):
            shutil.copytree(os.path.join(HERE, d), os.path.join(tmp, d))

        class Rec(mcli.RecordedFetcher):
            def load(self, d):
                return True, ""

            def get(self, r):
                return synth.get(r)
        orig = mcli.RecordedFetcher
        mcli.RecordedFetcher = Rec
        os.environ.pop("OSA_PUBLIC_OOA_DATA", None)
        try:
            for run in RUNS:
                argv = [a.replace("{in}", os.path.join(HERE, "in")) for a in run["argv"]]
                os.environ["OSA_PUBLIC_DATA"] = os.path.join(tmp, run["prod_root"])
                o, e = io.StringIO(), io.StringIO()
                rc = mcli.main(argv + ["--recorded", rec, "--out", os.path.join(tmp, run["out"]), "--in",
                                       os.path.join(HERE, "in")], o, e)
                print(" ".join(argv[:2]), run["prod_root"], "rc", rc, e.getvalue().strip(), o.getvalue()[:300])
        finally:
            mcli.RecordedFetcher = orig
    finally:
        shutil.rmtree(tmp)
    print("%d answers in %s" % (synth.n, rec))


if __name__ == "__main__":
    main()

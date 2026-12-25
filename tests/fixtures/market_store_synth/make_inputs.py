# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes the synthetic inputs of the osa_market reader parity test (python3 make_inputs.py, from this folder):
  data/market/feed/<day>/bars.jsonl   invented daily ("k": "d") and 5 minute ("k": "m") bars of QZ.. tickers (not
                                      listings), in both JSON spacings, with final and provisional bars, a provisional
                                      line after a final one, lines that are not bars, and a last line still being
                                      written (no newline); a folder that is not a day and a day without a feed file
  data/market/feed/writer.json        the feed's beat
  tickers.txt                         a --tickers-file
  runs.json                           the reader's command lines (the data folder is given as {data}, the inputs as {here})
The expected outputs under ./expected come from the reference engine's osa_market on these inputs (make_goldens.sh)."""
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "python"))   # the package osa

from osa.calendar import market as cal  # noqa: E402

RUNS = [
    ["--export", "--data", "{data}"],
    ["--export", "--tickers", " QZMA, QZMB ,QZMA,QZNO,", "--bars", "2", "--data", "{data}"],
    ["--export", "--tickers-file", "{here}/tickers.txt", "--since", "2026-12-07", "--data={data}"],
    ["--export=yes", "--since=2026-12-08", "--var", "ignored", "--no-sync", "--data", "{data}"],
    ["--dump", "QZMA", "--data", "{data}"],
    ["--dump", "QZMB", "--since", "2026-12-08", "--data", "{data}"],
    ["--dump", "QZMA", "--minute", "2026-12-08", "--data", "{data}"],
    ["--dump", "QZMC", "--minute", "2026-12-08", "--data", "{data}"],
    ["--dump", "QZNO", "--minute", "2026-12-08", "--data", "{data}"],
    ["--dump", "QZMA", "--minute", "2026-12-01", "--data", "{data}"],
    ["--dump", "QZMA", "--minute", "not-a-day", "--data", "{data}"],
    ["--dump", "QZMA", "--data", "{here}/no_such_folder"],
    ["--follow", "--data", "{data}"],
    ["--stats"],
    [],
    ["-h"],
    ["--bogus"],
]


def d(day, s, o, c, v, f, spaced=True):
    j = {"k": "d", "s": s, "d": day, "o": o, "h": max(o, c) + 0.25, "l": min(o, c) - 0.125, "c": c, "v": v, "f": f}
    return json.dumps(j) if spaced else json.dumps(j, separators=(",", ":"))


def m(day, minute, s, px, v, f=1, spaced=False):
    ts = cal.from_et(cal.parse_date(day), minute)
    j = {"k": "m", "s": s, "ts": ts, "o": px, "h": px + 0.01, "l": px - 0.02, "c": px + 0.005, "v": v, "f": f}
    return json.dumps(j) if spaced else json.dumps(j, separators=(",", ":"))


FILES = {
    "2026-12-04": [
        d("2026-12-03", "QZMA", 10.0, 10.5, 1500000, 1),
        d("2026-12-04", "QZMA", 10.5, 10.25, 1400000, 0),
        d("2026-12-04", "QZMB", 3.1, 3.3333, 9000000.5, 1, False),
        d("2026-12-04", "QZMA", 10.5, 10.75, 1450000, 1),
        "not json at all",
        '{"k": "d", "s": "QZMA", "d": "2026-12-02", "o": NaN, "h": 1, "l": 1, "c": 1}',
        '{"k": "d", "s": "QZTOOLONGTICKER1", "d": "2026-12-02", "o": 1, "h": 1, "l": 1, "c": 1, "f": 1}',
        '{"k": "d", "s": "QZMB", "d": "2026-13-02", "o": 1, "h": 1, "l": 1, "c": 1, "f": 1}',
        '{"k": "d", "s": "QZMB", "d": "2026-12-01", "o": 1, "h": 1, "l": 1, "c": 1}',
        '{"k": "d", "s": "QZMC", "d": "2026-12-04", "o": 7, "h": 7.5, "l": 6.75, "c": 7.25, "v": "many", "f": 1}',
    ],
    "2026-12-07": [
        d("2026-12-04", "QZMA", 10.5, 10.6, 1450001, 0),          # provisional after final: ignored
        d("2026-12-07", "QZMA", 10.75, 11.0, 800000, 0, False),
        d("2026-12-07", "QZMB", 3.3, 3.05, 12000000, 0),
        d("2026-12-07", "QZMB", 3.3, 3.0, 12500000, 1),
        m("2026-12-07", 9 * 60 + 30, "QZMA", 10.8, 12000),
        m("2026-12-08", 9 * 60 + 30, "QZMA", 11.0, 9000),     # a later day's bar in an earlier file: not read
    ],
    "2026-12-08": [
        d("2026-12-07", "QZMA", 10.75, 11.125, 950000, 1),
        d("2026-12-08", "QZMA", 11.125, 11.5, 300000, 0),
        d("2026-12-08", "QZMC", 7.25, 7.0, 0, 0, False),
        m("2026-12-08", 9 * 60 + 30, "QZMA", 11.1, 15000),
        m("2026-12-08", 9 * 60 + 35, "QZMA", 11.2, 9000, 0, True),
        m("2026-12-08", 9 * 60 + 35, "QZMA", 11.25, 9500, 1),
        m("2026-12-08", 9 * 60 + 35, "QZMA", 11.3, 9600, 0),       # provisional after final: ignored
        m("2026-12-08", 9 * 60 + 40, "QZMB", 3.0, 70000),
        m("2026-12-08", 3 * 60 + 55, "QZMA", 10.9, 100),           # 03:55 ET: still the day
        '{"k":"m","s":"QZMA","ts":"soon","o":1,"h":1,"l":1,"c":1}',
        d("2026-12-08", "QZMA", 11.125, 11.75, 310000, 0)[:-1],   # still being written (no newline)
    ],
    "2026-12-09": [
        m("2026-12-08", 15 * 60 + 55, "QZMA", 11.6, 30000),        # a late write of day 12-08
        m("2026-12-09", 0, "QZMA", 11.7, 10),                      # midnight ET: the next day
        d("2026-12-08", "QZMA", 11.125, 11.625, 1200000, 1),
    ],
}


def main():
    shutil.rmtree(os.path.join(HERE, "data"), ignore_errors=True)
    feed = os.path.join(HERE, "data/market/feed")
    for day, lines in FILES.items():
        os.makedirs(os.path.join(feed, day))
        with open(os.path.join(feed, day, "bars.jsonl"), "w") as f:
            f.write("\n".join(lines) + ("" if day == "2026-12-08" else "\n"))
    os.makedirs(os.path.join(feed, "2026-12-10"))                  # a day without a feed file
    os.makedirs(os.path.join(feed, "notes"))
    with open(os.path.join(feed, "notes/bars.jsonl"), "w") as f:
        f.write(d("2026-12-04", "QZMA", 1, 1, 1, 1) + "\n")
    with open(os.path.join(feed, "writer.json"), "w") as f:
        json.dump({"heartbeat_us": 1796742030123456, "last_bar_us": 1796742000000000, "writer_pid": 4242}, f)
    with open(os.path.join(HERE, "tickers.txt"), "w") as f:
        f.write("QZMB\n  QZMA , QZMC\r\n\nQZNO")
    with open(os.path.join(HERE, "runs.json"), "w") as f:
        json.dump(RUNS, f, indent=1)
        f.write("\n")


if __name__ == "__main__":
    main()

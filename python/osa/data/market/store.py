# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The osa_market-compatible reader (an OTT contract): the two read modes answered straight from the market feed files
(market/feed/<YYYY-MM-DD>/bars.jsonl); there is no bar store and no writer mode.

  python3 -m osa.data.market.store --export [--tickers A,B | --tickers-file F] [--bars N] [--since YYYY-MM-DD] [--data DIR]
      a head line {"heartbeat_us", "last_bar_us", "records", "store": "daily", "writer_pid"} then one line per
      ticker {"bars": [[YYYY-MM-DD, o, h, l, c, v, final 1|0], ...], "t": TICKER}
  python3 -m osa.data.market.store --dump TICKER [--minute DAY] [--since YYYY-MM-DD] [--data DIR]
      "TICKER YYYY-MM-DD[ HH:MM] o %.4f h %.4f l %.4f c %.4f v %.0f[ (provisional)]" per bar (US Eastern)

The fold: every feed file in day order, every line in file order, the last line of a bar wins except that a
provisional bar never replaces a final one. Only the files that can hold a wanted bar are read (a daily bar of day D is
in files of day >= D; a 5 minute bar of day D in files of D to D + 10). The head's heartbeat comes from
market/feed/writer.json (the feed's beat after every poll), else the newest feed file's time; records counts the daily
bars read. The data folder: --data, else $OSA_PUBLIC_DATA (the twin never guesses a path)."""
import json
import math
import os
import re
import sys

from osa.calendar import market as cal
from osa.core import json_io

_WS = " \t\n\v\f\r"


class StoreBar:
    __slots__ = ("t", "o", "h", "l", "c", "v", "final")

    def __init__(self):
        self.t, self.o, self.h, self.l, self.c, self.v, self.final = 0, 0.0, 0.0, 0.0, 0.0, 0.0, False


def ymd_int(d):
    """'YYYY-MM-DD' -> YYYYMMDD, 0 when not a date"""
    if not isinstance(d, str) or len(d) < 10:
        return 0
    x = cal.parse_date(d[:10])
    return x.y * 10000 + x.m * 100 + x.d if x is not None else 0


def ymd_str(v):
    return "%04d-%02d-%02d" % (v // 10000, v // 100 % 100, v % 100)


def _no_constant(_c):
    raise ValueError("not JSON")


def _loads(text):
    try:
        return json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return None


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _jnum(j, k):
    v = j.get(k)
    return float(v) if _is_num(v) else math.nan


def _jstr(j, k):
    v = j.get(k)
    return v if isinstance(v, str) else ""


def parse_bar(line, k):
    """one feed line as the store's writer reads it -> (symbol, StoreBar), None when not a bar of kind k"""
    j = _loads(line)
    if not isinstance(j, dict) or _jstr(j, "k") != k:
        return None
    sym = _jstr(j, "s")
    b = StoreBar()
    b.o, b.h, b.l, b.c, b.v = (_jnum(j, x) for x in ("o", "h", "l", "c", "v"))
    if not sym or len(sym.encode("utf-8", "surrogatepass")) > 15 or not all(math.isfinite(x) for x in (b.o, b.h, b.l, b.c)):
        return None
    if not math.isfinite(b.v):
        b.v = 0.0
    f = j.get("f", 0)
    b.final = (int(f) if isinstance(f, (int, float)) else 0) != 0
    if k == "d":
        b.t = ymd_int(_jstr(j, "d"))
        return (sym, b) if b.t != 0 else None
    ts = j.get("ts")
    if not _is_num(ts):
        return None
    b.t = int(ts)
    return sym, b


def upsert(s, b):
    """the store's upsert: a provisional bar never replaces a final one, else the later line wins"""
    old = s.get(b.t)
    if old is not None and old.final and not b.final:
        return
    s[b.t] = b


def each_line(path, needles):
    """every whole line of a feed file (a last line without its newline is still being written: left for next time);
    with needles, only the lines holding one of them"""
    text = json_io.read_text(path)
    if text is None:
        return
    end = text.rfind("\n")
    if end < 0:
        return
    for line in text[:end].split("\n"):
        if not needles or any(n in line for n in needles):
            yield line


def has_kind(line, k):
    return ('"k": "%s"' % k) in line or ('"k":"%s"' % k) in line


_TS = re.compile(r"[ \t\n\v\f\r]*([+-]?\d+)")


def quick_ts(line):
    """the "ts" number of a line without parsing it all; None when there is none"""
    p = line.find('"ts":')
    if p < 0:
        return None
    m = _TS.match(line, p + 5)
    return int(m.group(1)) if m else None


def store_days(data):
    """the feed day folders of data (market/feed/<YYYY-MM-DD>/bars.jsonl), sorted"""
    base = os.path.join(data, "market/feed")
    try:
        names = os.listdir(base)
    except OSError:
        return []
    return sorted(n for n in names if os.path.isdir(os.path.join(base, n)) and ymd_int(n)
                  and os.path.exists(os.path.join(base, n, "bars.jsonl")))


def fold_daily(data, tickers, since):
    """daily bars of tickers (empty: every ticker) with day >= since (YYYYMMDD, 0: all) -> (series by ticker, records)"""
    out = {}
    quoted = ['"' + t + '"' for t in sorted(tickers)]
    for day in store_days(data):
        if since and ymd_int(day) < since:
            continue
        for line in each_line(os.path.join(data, "market/feed", day, "bars.jsonl"), quoted):
            if not has_kind(line, "d"):
                continue
            got = parse_bar(line, "d")
            if got is None:
                continue
            sym, b = got
            if (tickers and sym not in tickers) or b.t < since:
                continue
            upsert(out.setdefault(sym, {}), b)
    return out, sum(len(s) for s in out.values())


def fold_minute(data, ticker, day):
    """the 5 minute bars of ticker on ET day (YYYY-MM-DD) -> (series, any 5 minute bar of any ticker on that day)"""
    out, there = {}, False
    d = cal.parse_date(day)
    if d is None:
        return out, there
    dn = cal.days_from_civil(d)
    lo, hi = cal.from_et(d, 0), cal.from_et(cal.civil_from_days(dn + 1), 0)
    last = cal.iso(cal.civil_from_days(dn + 10))
    files = [f for f in store_days(data) if day <= f <= last]
    for pas in (0, 1):
        if there:
            break
        for f in files:
            for line in each_line(os.path.join(data, "market/feed", f, "bars.jsonl"), ['"' + ticker + '"'] if pas == 0 else []):
                ts = quick_ts(line) if has_kind(line, "m") else None
                if ts is None or ts < lo or ts >= hi:
                    continue
                got = parse_bar(line, "m")
                if got is None:
                    continue
                there = True
                if pas == 0 and got[0] == ticker:
                    upsert(out, got[1])
    return out, there


def split_list(s):
    out = []
    for t in s.split(","):
        t = t.strip(_WS)
        if t:
            out.append(t)
    return out


def _int_of(w, k):
    v = w.get(k, 0)
    return int(v) if isinstance(v, (int, float)) else 0


def beat_of(data):
    """the feed's beat: market/feed/writer.json, else the newest feed file's time -> (heartbeat_us, last_bar_us, pid)"""
    w, _ = json_io.read_json(os.path.join(data, "market/feed/writer.json"))
    if isinstance(w, dict):
        return _int_of(w, "heartbeat_us"), _int_of(w, "last_bar_us"), _int_of(w, "writer_pid")
    hb = 0
    for d in store_days(data):
        try:
            hb = max(hb, int(os.stat(os.path.join(data, "market/feed", d, "bars.jsonl")).st_mtime) * 1000000)
        except OSError:
            pass
    return hb, hb, 0


def _dump(v):
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def _atol(t):
    m = re.match(r"[ \t\n\v\f\r]*([+-]?\d+)", t)
    return int(m.group(1)) if m else 0


USAGE = ("osa_market --dump TICKER [--minute DAY] [--since YYYY-MM-DD]\n"
         "           | --export [--tickers A,B | --tickers-file F] [--bars N] [--since YYYY-MM-DD]\n"
         "           [--data DIR]\n"
         "osa_prod's reader of the market feed files (market/feed/<day>/bars.jsonl), osa_market's read modes\n")


def main(argv, out=None, err=None):
    """argv without the program name; returns the exit code"""
    out = out or sys.stdout
    err = err or sys.stderr
    mode = data = ticker = minute_day = tickers_csv = tickers_file = ""
    bars, since = 0, 0
    i = 0
    while i < len(argv):
        a = argv[i]

        def val():
            nonlocal i
            if "=" in a:
                return a[a.index("=") + 1:]
            if i + 1 < len(argv):
                i += 1
                return argv[i]
            return ""
        name = a.split("=", 1)[0]
        if name in ("--follow", "--once", "--rebuild", "--stats", "--export"):
            mode = name[2:]
        elif name == "--dump":
            mode, ticker = "dump", val()
        elif name == "--minute":
            minute_day = val()
        elif name == "--since":
            since = ymd_int(val())
        elif name == "--tickers":
            tickers_csv = val()
        elif name == "--tickers-file":
            tickers_file = val()
        elif name == "--bars":
            bars = max(_atol(val()), 0)
        elif name == "--data":
            data = val()
        elif name == "--var":
            val()   # the store's folder: osa_prod keeps no store
        elif name == "--no-sync":
            pass
        elif name in ("-h", "--help"):
            mode = "help"
        else:
            err.write("osa_market: unknown argument " + a + "\n")
            return 64
        i += 1
    if mode in ("", "help"):
        out.write(USAGE)
        return 64 if mode == "" else 0
    if mode not in ("export", "dump"):
        err.write("osa_market: --" + mode + " is gone: osa_prod keeps no bar store (the market feed writes market/feed, docs/market_data.md)\n")
        return 2
    data = data or json_io.data_root()
    if not data:
        err.write("osa_market: no data folder: give --data DIR or set $OSA_PUBLIC_DATA\n")
        return 2
    if not store_days(data):
        err.write("osa_market: no store in " + data + "/market/feed\n")
        return 1
    if mode == "export":
        t = split_list(tickers_csv)
        if tickers_file:
            text = json_io.read_text(tickers_file)
            for line in (text or "").split("\n"):
                t += split_list(line)
        everything, records = fold_daily(data, set(t), since)
        if not t:
            t = sorted(everything)
        hb, lb, pid = beat_of(data)
        out.write(_dump({"store": "daily", "records": records, "heartbeat_us": hb, "last_bar_us": lb,
                         "writer_pid": pid}) + "\n")
        for tk in t:
            rows = [everything.get(tk, {})[k] for k in sorted(everything.get(tk, {}))]
            start = len(rows) - bars if bars and len(rows) > bars else 0
            a = [[ymd_str(b.t), b.o, b.h, b.l, b.c, b.v, 1 if b.final else 0] for b in rows[start:]]
            out.write(_dump({"t": tk, "bars": a}) + "\n")
        return 0
    m = bool(minute_day)
    if m:
        s, there = fold_minute(data, ticker, minute_day)
        if not there:
            err.write("osa_market: no store in " + data + "/var/osa_market/minute/" + minute_day + "\n")
            return 1
    else:
        s = fold_daily(data, {ticker}, since)[0].get(ticker, {})
    for k in sorted(s):
        b = s[k]
        if m:
            et = cal.to_et(b.t)
            t = cal.iso(et.date) + " " + cal.hhmm(et.minute)
        else:
            t = ymd_str(b.t)
        out.write("%s %s o %.4f h %.4f l %.4f c %.4f v %.0f%s\n" % (ticker, t, b.o, b.h, b.l, b.c, b.v,
                                                                    "" if b.final else " (provisional)"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

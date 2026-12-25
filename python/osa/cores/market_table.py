# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The whole US market in small files an AI core can read, and the list of stocks a screener picked (CHANGELOG A469,
docs/ai_cores.md "The market table"), the twin of cpp/src/cores/market_table.*. Made from files the stock project's
collectors already write: no request is sent.

$OSA_PUBLIC_DATA/market/table: all.csv (by symbol) and the same rows by change, dollar volume and gap (largest
first). The first line of each file: "# market_table/1 <ET time of the snapshot> rows=<n> screener=<ET time | none>"."""
import calendar as _pycal
import math
import os
import re
import threading

from osa.calendar import market as cal
from osa.core.json_io import append_jsonl, atomic_write, dump1, read_json, read_text
from osa.core.types import px

NAN = float("nan")

COLUMNS = ("symbol,name,last,change_pct,gap_pct,open,high,low,volume,dollar_volume,prev_close,prev_volume,bid,ask,"
           "sector,industry,market_cap,float,short_pct_float,avg_volume,rel_volume,borrow")


class _Table:
    def __init__(self):
        self.lock = threading.Lock()
        self.source = ""
        self.written_to = ""
        self.time = 0
        self.last = {}   # symbol -> (price Px, time)


_T = _Table()


def _reset_for_tests():
    global _T
    _T = _Table()


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _num(o, k):
    """A price or a volume (0 or less: not known)."""
    v = o.get(k)
    if not _isnum(v):
        return NAN
    v = float(v)
    return v if math.isfinite(v) and v > 0 else NAN


def _part(o, k):
    v = o.get(k)
    return v if isinstance(v, dict) else {}


_UTC = re.compile(r"^\s*([+-]?\d+)-([+-]?\d+)-([+-]?\d+)T([+-]?\d+):([+-]?\d+):([+-]?\d+)")


def _utc_time(o):
    """"2026-12-23T18:03:00.007Z" -> UTC seconds (0: not known)."""
    s = o.get("t")
    if not isinstance(s, str):
        return 0
    m = _UTC.match(s)
    if not m:
        return 0
    y, mo, d, h, mi, se = (int(x) for x in m.groups())
    try:
        return int(_pycal.timegm((y, mo, d, h, mi, se, 0, 0, 0)))
    except (ValueError, OverflowError):
        return 0


def _cell(v, places):
    if not math.isfinite(v):
        return ""
    s = "%.*f" % (places, v)
    if places > 0:
        s = s.rstrip("0")
        if s.endswith("."):
            s = s[:-1]
    return "0" if s == "-0" else s


def _quoted(s):
    if not any(c in s for c in ',"\r\n'):
        return s
    out = '"'
    for c in s:
        if c in "\r\n":
            c = " "
        if c == '"':
            out += '"'
        out += c
    return out + '"'


def _cells(line):
    v = [""]
    inq = False
    i = 0
    while i < len(line):
        c = line[i]
        if c == '"':
            if inq and i + 1 < len(line) and line[i + 1] == '"':
                i += 1
                v[-1] += line[i]
            else:
                inq = not inq
        elif c == "," and not inq:
            v.append("")
        elif c != "\r":
            v[-1] += c
        i += 1
    return v


def _universe(osa_data, now):
    """(rows by ticker, stamp): the screener's newest list of its universe at or before now
    (sip_universe_<YYYYMMDD_HHMMSS>.csv, ET)."""
    out = {}
    until = cal.et_iso(now).replace("-", "").replace(":", "").replace("T", "_")
    prefix = "sip_universe_"
    d = os.path.join(osa_data, "screeners", "sip", "reports", "archive")
    best = ""
    try:
        names = os.listdir(d)
    except OSError:
        names = []
    for n in names:
        if len(n) != len(prefix) + 19 or not n.startswith(prefix) or not n.endswith(".csv"):
            continue
        at = n[len(prefix):len(prefix) + 15]
        if at <= until and at > best:
            best = at
    if not best:
        return out, ""
    text = read_text(os.path.join(d, prefix + best + ".csv"))
    if text is None:
        return out, ""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return out, ""
    head = _cells(lines[0])
    for line in lines[1:]:
        v = _cells(line)
        if len(v) != len(head):
            continue   # a line cut short
        r = dict(zip(head, v))
        if r.get("Ticker"):
            out[r["Ticker"]] = r
    stamp = best[0:4] + "-" + best[4:6] + "-" + best[6:8] + "T" + best[9:11] + ":" + best[11:13] + ":" + best[13:15]
    return out, stamp


def _strtod_all(s):
    t = s.lstrip(" \t\n\r\f\v")
    if not t or "_" in t:
        return NAN
    try:
        v = float(t)
    except ValueError:
        return NAN
    return v if math.isfinite(v) else NAN


def _number_of(r, k):
    v = r.get(k, "")
    return NAN if not v else _strtod_all(v)


def _text_of(r, k):
    v = r.get(k)
    return "" if v is None or v == "nan" else _quoted(v)


def _make_row(symbol, s, name, u, borrow, day):
    """(row dict, (last price Px, time) or None)."""
    trade, quote, bar, prev = _part(s, "latestTrade"), _part(s, "latestQuote"), _part(s, "dailyBar"), _part(s, "prevDailyBar")
    bar_t = _utc_time(bar)
    today = bar_t > 0 and cal.to_et(bar_t).date == day   # else the last bar is of an earlier day: the previous one
    before = prev if today else bar
    now = bar if today else {}
    last = None
    p = _num(trade, "p")
    if math.isfinite(p) and p < 1e6:
        last = (px(p), _utc_time(trade))
    if not math.isfinite(p):
        p = _num(now, "c")
    close, open_, vol, vw = _num(before, "c"), _num(now, "o"), _num(now, "v"), _num(now, "vw")
    change = (p / close - 1) * 100 if math.isfinite(p) and math.isfinite(close) else NAN
    gap = (open_ / close - 1) * 100 if math.isfinite(open_) and math.isfinite(close) else NAN
    dv = vol * (vw if math.isfinite(vw) else p)
    parts = [_quoted(symbol), _quoted(name)]
    for v, pl in ((p, 4), (change, 2), (gap, 2), (open_, 4), (_num(now, "h"), 4), (_num(now, "l"), 4), (vol, 0),
                  (dv, 0), (close, 4), (_num(before, "v"), 0), (_num(quote, "bp"), 4), (_num(quote, "ap"), 4)):
        parts.append(_cell(v, pl))
    parts += [_text_of(u, "Sector"), _text_of(u, "Industry")]
    for v, pl in ((_number_of(u, "Market_Cap"), 0), (_number_of(u, "Float"), 0), (_number_of(u, "Short_Float") * 100, 2),
                  (_number_of(u, "Avg_Volume"), 0), (_number_of(u, "Rel_Volume"), 2)):
        parts.append(_cell(v, pl))
    parts.append(borrow)
    return {"symbol": symbol, "text": ",".join(parts), "change": change, "gap": gap, "dollar_volume": dv}, last


def universe_themes(osa_data, now):
    """A493: each stock's theme from the screener's newest universe list at or before now: "fund" (an exchange
    traded fund), else its sector in small letters; a stock without one is not in it."""
    out = {}

    def small(r, k):
        s = r.get(k, "").lower()
        return "" if s in ("nan", "none", "-") else s
    uni, _ = _universe(osa_data, now)
    for sym, r in uni.items():
        theme = "fund" if small(r, "Industry") == "exchange traded fund" else small(r, "Sector")
        if theme:
            out[sym] = theme
    return out


def borrow_list(osa_data):
    """Whether a stock's shares can be borrowed, as the asset list kept once a day says
    (var/osa_sip/cache/alpaca_assets.json, A470): "easy", "hard", "no", or "" when the list does not say."""
    out = {}
    if not osa_data:
        return out
    lst, _ = read_json(os.path.join(osa_data, "var", "osa_sip", "cache", "alpaca_assets.json"))
    if not isinstance(lst, list):
        return out
    for a in lst:
        if not isinstance(a, dict) or not isinstance(a.get("symbol"), str):
            continue
        s, e = a.get("shortable"), a.get("easy_to_borrow")
        if not isinstance(s, bool):
            continue
        out[a["symbol"]] = "no" if not s else (("easy" if e else "hard") if isinstance(e, bool) else "")
    return out


def market_table_dir(prod_data):
    return os.path.join(prod_data, "market", "table")


def refresh_market_table(osa_data, prod_data, now):
    """Written from the newest snapshot at or before now; nothing is done while that snapshot is the one written
    last. (ok, why): not ok when there is no snapshot that can be read; the files stay as they are."""
    def fail(s):
        return False, s
    t = _T
    with t.lock:
        if not osa_data or not prod_data:
            return fail("no data folder")
        d = os.path.join(osa_data, "market", "snapshots")
        times = []
        try:
            names = os.listdir(os.path.join(d, "sip"))
        except OSError:
            names = []
        for fn in names:
            stem, ext = os.path.splitext(fn)
            if ext != ".json" or not stem or len(stem) > 12 or not (stem.isascii() and stem.isdigit()):
                continue
            at = int(stem)
            if at <= now:
                times.append(at)
        times.sort(reverse=True)
        if not times:
            return fail("no market snapshot in " + os.path.join(d, "sip"))
        err = ""
        for at in times[:3]:   # the newest one that can be read
            f = os.path.join(d, "sip", "%d.json" % at)
            if t.source == f and t.written_to == prod_data:
                return True, ""
            allj, e = read_json(f)
            if allj is None:
                err = e
                continue
            if not isinstance(allj, dict) or not allj:
                err = f + ": no stocks"
                continue
            names_j, _ = read_json(os.path.join(d, "assets.json"))
            if not isinstance(names_j, dict):
                names_j = {}
            uni, stamp = _universe(osa_data, now)
            borrow = borrow_list(osa_data)
            day = cal.to_et(at).date
            rows, last = [], {}
            for sym in sorted(allj):   # nlohmann's object order: by key
                v = allj[sym]
                if not isinstance(v, dict):
                    continue
                nm = names_j.get(sym)
                r, l = _make_row(sym, v, nm if isinstance(nm, str) else "", uni.get(sym, {}), borrow.get(sym, ""), day)
                rows.append(r)
                if l and l[0] > 0:
                    last[sym] = l
            head = ("# market_table/1 %s rows=%d screener=%s\n" % (cal.et_iso(at), len(rows), stamp or "none")
                    + COLUMNS + "\n")

            werr = []

            def write(name, key):
                if key is None:
                    v = sorted(rows, key=lambda r: r["symbol"])
                else:   # largest first, not known last (stable)
                    v = sorted(rows, key=lambda r: (0, -r[key]) if math.isfinite(r[key]) else (1, 0))
                ok, w = atomic_write(os.path.join(market_table_dir(prod_data), name),
                                     head + "".join(r["text"] + "\n" for r in v))
                if not ok:
                    werr.append(w)
                return ok
            if not (write("all.csv", None) and write("by_change.csv", "change")
                    and write("by_dollar_volume.csv", "dollar_volume") and write("by_gap.csv", "gap")):
                return False, werr[0] if werr else "cannot write the table"
            t.source, t.written_to, t.time, t.last = f, prod_data, at, last
            return True, ""
        return fail(err)


def market_table_time():
    """The snapshot time of the last refresh in this process (0: none)."""
    with _T.lock:
        return _T.time


def table_price(symbol):
    """(last trade Px, its time) of the last refresh (0, 0: not known). A first price for planning, never a fill."""
    with _T.lock:
        return _T.last.get(symbol, (0, 0))


def _good_symbol(sym):
    return (bool(sym) and len(sym.encode("utf-8")) <= 12 and sym[0].isascii() and sym[0].isalpha()
            and all(c.isascii() and (c.isalnum() or c in ".-") for c in sym))


def clean_screen_picks(picks):
    """(picks, left_out): symbols, or {"symbol" (or "ticker"), "side", "score", "reason"}; one without a valid symbol
    is left out alone; the first of two entries of a stock is kept."""
    out, left, seen = [], 0, set()
    if isinstance(picks, list):
        for p in picks:
            if isinstance(p, str):
                s = p
            elif isinstance(p, dict):
                s = p["symbol"] if "symbol" in p else p.get("ticker")
            else:
                s = None
            sym = "".join(c.upper() if c.isascii() else c for c in s) if isinstance(s, str) else ""
            good = _good_symbol(sym)
            if not good or sym in seen:
                left += 0 if good else 1
                continue
            seen.add(sym)
            x = {"symbol": sym}
            if isinstance(p, dict):
                if p.get("side") in ("long", "short"):
                    x["side"] = p["side"]
                if _isnum(p.get("score")):
                    x["score"] = p["score"]
                if isinstance(p.get("reason"), str):
                    x["reason"] = p["reason"]
            out.append(x)
    return out, left


def write_screen(prod_data, screener, now, table_time, picks, reason):
    """screen/1 to $OSA_PUBLIC_DATA/screeners/<screener>/screen.json (whole) and <day>.jsonl. (ok, why)."""
    day = cal.iso(cal.to_et(now).date)
    rec = {"schema": "screen/1", "screener": screener, "day": day, "time": cal.et_iso(now),
           "table_time": cal.et_iso(table_time) if table_time > 0 else None, "picks": clean_screen_picks(picks)[0],
           "why": reason}
    d = os.path.join(prod_data, "screeners", screener)
    ok, why = append_jsonl(os.path.join(d, day + ".jsonl"), rec)
    if not ok:
        return ok, why
    return atomic_write(os.path.join(d, "screen.json"), dump1(rec) + "\n")

# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP quote poll: the day trade picks (the input root's screeners/sip/reports/sip_daytrade_top10.csv and today's
_pre / _regular / _post lists, read only), one table export per exchange (NASDAQ, NYSE, AMEX) narrowed to the picks'
price band (the broad table when the band misses a pick), and one tick per pick appended to the output root's
screeners/sip/quotes/<ET day>.csv:
  Time,Ticker,Price,Volume
  2026-12-14T04:00:02.616739-05:00,QZAA,350.8,59660256.0
(Price round(x, 4), Volume a Python float); day files kept keep_days."""
import math
import os

from osa.calendar import market as cal
from osa.core import json_io

from . import sources
from .feed import csv_rows
from .pnum import NAN, default_na, keep_na, pandas_xstrtod, parse_number, py_float, trim
from .pyjson import py_repr


class Pick:
    def __init__(self, ticker="", has_price=False, price=0.0):
        self.ticker, self.has_price, self.price = ticker, has_price, price


class QuotesReport:
    def __init__(self):
        self.rc = 0
        self.picks = self.wrote = self.requests = 0
        self.note = ""
        self.missing = ""


class _Table:
    def __init__(self, cols=None, rows=None):
        self.cols, self.rows = list(cols or []), list(rows or [])

    def col(self, c):
        return self.cols.index(c) if c in self.cols else -1

    def cell(self, r, c):
        return self.rows[r][c] if 0 <= c < len(self.rows[r]) else ""


def _upper(s):
    return "".join(ch.upper() if "a" <= ch <= "z" else ch for ch in s)


def _numeric_column(t, c, is_na):
    for r in range(len(t.rows)):
        v = t.cell(r, c)
        if not is_na(v) and math.isnan(pandas_xstrtod(v)):
            return False
    return True


def round4(x):
    return x if not math.isfinite(x) else float("%.4f" % x)


def _csv_field(s):
    if not any(c in s for c in ',"\r\n'):
        return s
    return '"' + s.replace('"', '""') + '"'


def market_iso(now, usec):
    """pandas' Timestamp(now).tz_localize('America/New_York').isoformat()"""
    et = cal.to_et(now)
    s = "%sT%02d:%02d:%02d" % (cal.iso(et.date), et.minute // 60, et.minute % 60, et.second)
    if usec:
        s += ".%06d" % usec
    off = cal.et_offset(now) // 60
    return s + "%s%02d:%02d" % ("-" if off < 0 else "+", abs(off) // 60, abs(off) % 60)


def read_picks(reports, day):
    out, seen = [], set()
    for name in ("sip_daytrade_top10.csv", "sip_daytrade_top10_pre.csv", "sip_daytrade_top10_regular.csv",
                 "sip_daytrade_top10_post.csv"):
        text = json_io.read_text(os.path.join(reports, name))
        if text is None:
            continue
        rows = csv_rows(text)
        if not rows:
            continue
        t = _Table(rows[0], rows[1:])
        if any(len(r) > len(t.cols) for r in t.rows):
            continue
        tc = t.col("Ticker")
        if tc < 0:
            continue
        if name != "sip_daytrade_top10.csv":
            sc = t.col("Session_Day")
            today = False
            for r in range(len(t.rows)):
                if sc < 0 or today:
                    break
                v = t.cell(r, sc)
                today = ("nan" if default_na(v) else v)[:10] == day
            if not today:
                continue
        pc = -1
        for c in ("Reference_Price", "Intraday_Last", "Close"):
            pc = t.col(c)
            if pc >= 0:
                break
        pnum = pc >= 0 and _numeric_column(t, pc, default_na)
        for r in range(len(t.rows)):
            tv = t.cell(r, tc)
            p = Pick(_upper(trim("nan" if default_na(tv) else tv)))
            if pc >= 0:
                v = t.cell(r, pc)
                if not default_na(v):
                    if pnum:
                        p.price, p.has_price = pandas_xstrtod(v), True
                    else:
                        x = py_float(v)
                        if x is not None:
                            p.price, p.has_price = x, True
            if p.ticker and p.ticker not in seen:
                seen.add(p.ticker)
                out.append(p)
    return out


def _export_one(f, exchange, filters, retries, rep):
    """-> (table or None, why)"""
    r = sources.table_request(111, filters, "", "")
    why = ""
    for _ in range(retries + 1):
        resp = f.get(r)
        rep.requests += 1
        if resp.status != 200:
            why = exchange + ": " + ("HTTP %d" % resp.status if resp.status else resp.error)
            if resp.status == 0 and resp.error == "no recorded answer":
                return None, why
            continue
        if not trim(resp.body):
            return _Table(["Ticker"]), ""
        rows = csv_rows(resp.body)
        if not rows or "Ticker" not in rows[0]:
            return None, exchange + ": no table in the export (check the token, subscription or filters)"
        t = _Table(rows[0], rows[1:])
        if any(len(x) > len(t.cols) for x in t.rows):
            return None, exchange + ": the export is not a CSV table (a row has more fields than the header)"
        return t, ""
    return None, why


def _export_table(f, cfg, price_filter, rep, pause):
    """-> (rows [(ticker, price, volume)] or None, why): every exchange or none"""
    rows = []
    for i, ex in enumerate(("NASDAQ", "NYSE", "AMEX")):
        if i and pause:
            pause()
        filters = sources.exchange_filter(ex)
        if cfg.avg_volume_filter:
            filters += "," + cfg.avg_volume_filter
        filters += ",geo_usa"
        if price_filter:
            filters += "," + price_filter
        t, why = _export_one(f, ex, filters, cfg.retries, rep)
        if t is None:
            return None, why
        tc, pc, vc = t.col("Ticker"), t.col("Price"), t.col("Volume")
        pn = pc >= 0 and _numeric_column(t, pc, keep_na)
        vn = vc >= 0 and _numeric_column(t, vc, keep_na)

        def number(v, numeric):
            if not trim(v):
                return NAN
            return pandas_xstrtod(v) if numeric else parse_number(v)
        for r in range(len(t.rows)):
            tk = t.cell(r, tc)
            rows.append((_upper(tk or "nan"), number(t.cell(r, pc), pn) if pc >= 0 else NAN,
                         number(t.cell(r, vc), vn) if vc >= 0 else NAN))
    return rows, ""


def _prune(d, keep):
    try:
        files = sorted(os.path.join(d, n) for n in os.listdir(d) if n.endswith(".csv") and len(n) >= 4)
    except OSError:
        return
    if keep <= 0:
        return
    for p in files[:max(0, len(files) - keep)]:
        if json_io.write_allowed(p):
            try:
                os.remove(p)
            except OSError:
                pass


def quotes_poll(f, cfg, in_root, out_root, now, usec, pause=None):
    rep = QuotesReport()
    et = cal.to_et(now)
    day = cal.iso(et.date)
    top = read_picks(os.path.join(in_root, "screeners/sip/reports"), day)
    rep.picks = len(top)
    if not top:
        rep.note = "no day trade top 10 on file yet, nothing to poll"
        return rep
    tickers = {p.ticker for p in top}
    prices = [p.price for p in top if p.has_price and p.price != 0.0]
    df, have, why = [], False, ""
    if prices:
        lo, hi = min(prices), max(prices)
        pf = "sh_price_%.2fto%.2f" % (max(0.01, lo * (1 - cfg.band_pad)), hi * (1 + cfg.band_pad))
        rows, why = _export_table(f, cfg, pf, rep, pause)
        if rows is not None:
            df, have = rows, True
        else:
            rep.note = "narrowed download failed (" + why + "); the broad table next"
    got = {r[0] for r in df} if have else set()
    if any(t not in got for t in tickers):
        rows, why = _export_table(f, cfg, "", rep, pause)
        if rows is not None:
            df, have = rows, True
        else:
            rep.note = "broad download failed: " + why
    if not have or not df:
        return rep
    stamp, body, wrote = market_iso(now, usec), [], set()
    for tk, price, vol in df:
        if tk not in tickers:
            continue
        if price == price and price > 0:
            body.append(stamp + "," + _csv_field(tk) + "," + py_repr(round4(price)) + "," +
                        py_repr(0.0 if vol != vol else vol) + "\n")
            wrote.add(tk)
            rep.wrote += 1
    if not rep.wrote:
        rep.note = "none of the top 10 were in the table"
        return rep
    d = os.path.join(out_root, "screeners/sip/quotes")
    path = os.path.join(d, day + ".csv")
    ok = json_io.write_allowed(path)
    if ok:
        os.makedirs(d, exist_ok=True)
        text = ("" if os.path.exists(path) else "Time,Ticker,Price,Volume\n") + "".join(body)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o644)
            try:
                data = text.encode("utf-8", "surrogateescape")
                ok = os.write(fd, data) == len(data)
            finally:
                os.close(fd)
        except OSError:
            ok = False
    if not ok:
        rep.rc = 3
        rep.note = "the append to " + path + " failed"
        return rep
    _prune(d, cfg.keep_days)
    rep.missing = ", ".join(t for t in sorted(tickers) if t not in wrote)
    rep.note = "wrote %d of %d top-10 ticks at %02d:%02d" % (rep.wrote, len(tickers), et.minute // 60, et.minute % 60)
    return rep

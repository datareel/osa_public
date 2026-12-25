# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""facts: `news facts`, the nightly facts cache: news/facts/facts.json, {"updated": T, "symbols": {SYM: {...}}}, the
record keys in this order (total_cash, operating_cash_flow, float_shares, short_float, market_cap, avg_volume,
shares_outstanding, sector, industry, employees, price, high_52w, runway_months, _from, _as_of, employees_as_of / employees_from,
float_from / float_as_of), written as Python json.dumps writes it.

The symbols are the SIP gainers of the last N sessions first, then the symbols the cache already has (not the ones
the float fill alone put there), then the news watch list; large companies (market cap >= --runway-max-cap) are left
out and the list is cut to --max. A symbol read in the last --fresh-hours is kept as it is. For the others: the FAM
fundamentals cache when it is younger than 72 h, else the provider chain `fundamentals` (etc/providers.json, status
`fundamentals_facts`): finviz_elite answers from the table file the market data service keeps
(var/osa_market_reader/finviz_info.csv, younger than --table-max-age-hours: a file, no request); the backup has no
reader here, so a failed table is a FAIL with an alert. Then the float fill: float_shares from the newest profile
table file, then a record's shares_outstanding (marked as such).

  news facts [--live] [--now T] [--symbols A,B] [--max N] [--fresh-hours H] [--gainer-days N] [--runway-max-cap C]
             [--fam-max-age-hours H] [--table-max-age-hours H] [--profile-max-age-hours H] [--float-fill 0|1]
             [--out DIR] [--in DIR]

A run needs the feeds owner osa_prod (else exit 2, status HELD), and --out DIR (this twin enables no job). Files are read
from the output root first, then from the reference data ($OSA_PUBLIC_OSA_DATA or --in, read only). Exit: 0 written,
1 not written, 2 refused, 3 another run holds the lock, 64 bad options."""
import fcntl
import json
import math
import os
import sys
import time as _time

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.output_root import output_allowed, read_output_root
from osa.data import provider_chain as pc


def _mtime(p):
    try:
        return float(int(os.stat(p).st_mtime))
    except OSError:
        return -1.0


def _pick(o, rel):
    for r in (o.out, o.inp):
        if r and os.path.exists(r + "/" + rel):
            return r + "/" + rel
    return ""


def _strip(s):
    return s.strip(" \t\r\n")


def _upper(s):
    return "".join(c.upper() if "a" <= c <= "z" else c for c in s)


def _truthy(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return bool(v)


def _get(o, k):
    return o.get(k) if isinstance(o, dict) else None


def _fnum(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _read_oj(p):
    if not p:
        return None
    t = json_io.read_text(p)
    if t is None:
        return None
    try:
        return json.loads(t)
    except ValueError:
        return None


def _split_csv(l):
    out, cur, q, i = [], [], False, 0
    while i < len(l):
        c = l[i]
        if q:
            if c == '"':
                if i + 1 < len(l) and l[i + 1] == '"':
                    cur.append('"')
                    i += 1
                else:
                    q = False
            else:
                cur.append(c)
        elif c == '"':
            q = True
        elif c == ",":
            out.append("".join(cur))
            cur = []
        elif c != "\r":
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


def _csv_rows(text):
    rows = []
    for n, l in enumerate(text.split("\n")):
        if n == 0 and l.startswith("﻿"):
            l = l[1:]
        if not _strip(l):
            continue
        rows.append(_split_csv(l))
    return rows


def parse_number(t):
    """the table's number text: '1,234' '12.5%' (0.125) '1.2M' '-' (none: nan)"""
    o = "".join(c for c in _strip(t) if c not in ",$")
    if o in ("", "-", "--", "N/A", "NA", "nan", "NaN", "None"):
        return math.nan
    scale = 1.0
    if o.endswith("%"):
        o, scale = o[:-1], 0.01
    elif o[-1] in "KMBT":
        scale = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[o[-1]]
        o = o[:-1]
    if not o or "_" in o or o.strip() != o:
        return math.nan
    try:
        v = float(o)
    except ValueError:
        return math.nan
    return v * scale


def _cround(x):
    """C round(): half away from zero"""
    return math.copysign(math.floor(abs(x) + 0.5), x)


def _round_n(v, nd):
    m = 10.0 ** nd
    return _cround(v * m) / m


def _runway(total_cash, ocf):
    if not _truthy(total_cash) or ocf is None or _fnum(ocf) >= 0:
        return None
    return round(_fnum(total_cash) / (-_fnum(ocf) / 12.0), 1)


INFO_KEYS = [("totalCash", "total_cash"), ("operatingCashflow", "operating_cash_flow"), ("floatShares", "float_shares"),
             ("shortPercentOfFloat", "short_float"), ("marketCap", "market_cap"), ("averageVolume", "avg_volume"),
             ("sharesOutstanding", "shares_outstanding"), ("sector", "sector"), ("industry", "industry"),
             ("fullTimeEmployees", "employees"), ("currentPrice", "price"), ("fiftyTwoWeekHigh", "high_52w")]


def _record_of_info(info):
    out = {}
    if not isinstance(info, dict):
        return out
    for a, b in INFO_KEYS:
        if info.get(a) is not None:
            out[b] = info[a]
    if out:
        out["runway_months"] = _runway(out.get("total_cash"), out.get("operating_cash_flow"))
    return out


def _employees_dated(rec, source, now):
    if rec.get("employees") is not None:
        rec["employees_as_of"] = now
        rec["employees_from"] = source


def _float_fill_source(rec):
    return rec.get("float_from") in ("finviz_profile", "shares_outstanding")


def _fill_only(rec):
    return isinstance(rec, dict) and "_from" not in rec and "float_from" in rec


_FAM_KEYS = [("Cash_Runway_Months", "runway_months"), ("Total_Cash", "total_cash"),
             ("Operating_Cash_Flow", "operating_cash_flow"), ("Float_Shares", "float_shares"),
             ("Short_Percent_Of_Float", "short_float"), ("Market_Cap", "market_cap"), ("Employees", "employees")]


def _fam_fundamentals(path):
    doc = _read_oj(path)
    row = _get(doc, "row")
    out = {}
    if not isinstance(row, dict):
        return out
    for a, b in _FAM_KEYS:
        if row.get(a) is not None:
            out[b] = row[a]
    return out


def _local_day(t):
    return _time.strftime("%Y-%m-%d", _time.localtime(t))


def _recent_gainers(o, days):
    out = []
    if days <= 0:
        return out
    root = _pick(o, "screeners/sip/gainers/history")
    today = _local_day(o.now)
    if not root:
        return out
    try:
        names = os.listdir(root)
    except OSError:
        return out
    dirs = sorted((n for n in names if len(n) == 10 and n[4] == "-" and n[7] == "-" and n <= today and
                   os.path.isdir(root + "/" + n)), reverse=True)[:days]
    seen = set()
    for d in dirs:
        try:
            files = sorted(n for n in os.listdir(root + "/" + d) if len(n) > 5 and n.endswith(".json") and n[0] != ".")
        except OSError:
            continue
        for n in files:
            doc = _read_oj(root + "/" + d + "/" + n)
            rows = _get(doc, "rows")
            if not isinstance(rows, list):
                continue
            for r in rows:
                t = _get(r, "Ticker")
                if not isinstance(t, str):
                    continue
                s = _upper(_strip(t))
                if s and s not in seen:
                    seen.add(s)
                    out.append(s)
    return out


def _newest_in(d, prefix, suffix):
    best, bt = "", -1.0
    try:
        names = os.listdir(d)
    except OSError:
        return best
    for n in names:
        if len(n) < len(prefix) + len(suffix) or not n.startswith(prefix) or not n.endswith(suffix) or n[0] == ".":
            continue
        t = _mtime(d + "/" + n)
        if t > bt:
            bt, best = t, d + "/" + n
    return best


def _float_fill(o, cache, now):
    st = {"profile": "", "profile_rows": 0, "finviz_new": 0, "finviz_updated": 0, "outstanding": 0}
    d = _pick(o, "var/stock_market_data")
    path = _newest_in(d, "finvizelite_profile_stock_table_", ".csv") if d else ""
    pt = _mtime(path) if path else 0.0
    text = json_io.read_text(path) if path and (o.profile_max_age_h <= 0 or now - pt < o.profile_max_age_h * 3600) else None
    if text is not None:
        st["profile"] = os.path.basename(path)
        rows = _csv_rows(text)
        col = {}
        if rows:
            for c, h in enumerate(rows[0]):
                col[h] = c
        if "Ticker" in col and "Shares Float" in col:
            ct, cf = col["Ticker"], col["Shares Float"]
            for row in rows[1:]:
                if ct >= len(row) or cf >= len(row):
                    continue
                sym = _upper(_strip(row[ct]))
                if not sym or sym[0] == "^":
                    continue
                v = parse_number(row[cf])
                if math.isnan(v) or not v > 0:
                    continue
                st["profile_rows"] += 1
                if not isinstance(cache.get(sym), dict):
                    cache[sym] = {}
                rec = cache[sym]
                cur = rec.get("float_shares")
                if _truthy(cur) and not _float_fill_source(rec):
                    continue
                fresh = not _truthy(cur)
                rec["float_shares"] = v
                rec["float_from"] = "finviz_profile"
                rec["float_as_of"] = pt
                st["finviz_new" if fresh else "finviz_updated"] += 1
    for rec in cache.values():
        if not isinstance(rec, dict):
            continue
        if _truthy(rec.get("float_shares")):
            if "float_from" not in rec and isinstance(rec.get("_from"), str):
                rec["float_from"] = rec["_from"]
            continue
        so = rec.get("shares_outstanding")
        if not _truthy(so) or not _fnum(so) > 0:
            continue
        rec["float_shares"] = _fnum(so)
        rec["float_from"] = "shares_outstanding"
        rec["float_as_of"] = rec["_as_of"] if _truthy(rec.get("_as_of")) else now
        st["outstanding"] += 1
    return st


class _Table:
    def __init__(self):
        self.header = []
        self.rows = {}


def _load_table(o, t):
    p = _pick(o, "var/osa_market_reader/finviz_info.csv")
    if not p:
        return False, "no Finviz Elite table (var/osa_market_reader/finviz_info.csv)"
    age = float(o.now) - _mtime(p)
    if age > o.table_max_age_h * 3600:
        return False, "the Finviz Elite table is %d h old (over %d h)" % (int(age / 3600), int(o.table_max_age_h))
    text = json_io.read_text(p)
    if text is None:
        return False, "cannot read " + p
    rows = _csv_rows(text)
    if not rows or not rows[0] or rows[0][0] != "Ticker":
        return False, "no table in " + p + " (its first line is not the Ticker header)"
    t.header = rows[0]
    for r in rows[1:]:
        if r:
            t.rows[_upper(_strip(r[0]))] = r
    return True, ""


def finviz_info(header, row):
    """a table row as the info keys (sector, industry, marketCap, ...)"""
    r = {}
    for i in range(min(len(header), len(row))):
        r[header[i]] = row[i]
    o = {}

    def text(k, c):
        v = _strip(r.get(c, ""))
        if v and v != "-":
            o[k] = v

    def num(c, scale):
        if c not in r:
            return None
        v = parse_number(r[c])
        return None if math.isnan(v) else v * scale

    def count(k, c, scale):
        v = num(c, scale)
        if v is not None:
            o[k] = int(_cround(v))

    def real(k, c):
        v = num(c, 1.0)
        if v is not None:
            o[k] = _round_n(v, 6)

    text("sector", "Sector")
    text("industry", "Industry")
    count("marketCap", "Market Cap", 1e6)
    count("sharesOutstanding", "Shares Outstanding", 1e6)
    count("floatShares", "Shares Float", 1e6)
    real("shortPercentOfFloat", "Short Float")
    count("averageVolume", "Average Volume", 1e3)
    count("fullTimeEmployees", "Employees", 1)
    # osa_prod: the last price and the 52-week high (the range's upper end), for the news hot list's price check and the
    # readers that want the distance to the high; the table is the market reader's, minutes old when it is read
    real("currentPrice", "Price")
    rng = _strip(r.get("52-Week Range", "")) if "52-Week Range" in r else ""
    dash = rng.find(" - ")
    if dash >= 0:
        hi = parse_number(rng[dash + 3:])
        if not math.isnan(hi):
            o["fiftyTwoWeekHigh"] = _round_n(hi, 6)
    cash, sh = num("Cash/sh", 1.0), num("Shares Outstanding", 1e6)
    if cash is not None and sh is not None:
        o["totalCash"] = int(_cround(cash * sh))
    return o


def table_facts(out, inp, symbols, now, max_age_h=72.0):
    """osa_prod (medium 7): the facts of these symbols from the Finviz Elite table only (no request: the market reader's
    file, out first, then in; not older than max_age_h): ({SYM: record} for the symbols it lists, why)."""
    o = FactsOptions(out, inp, now)
    o.table_max_age_h = max_age_h
    t = _Table()
    ok, why = _load_table(o, t)
    res = {}
    if not ok:
        return res, why
    for s0 in symbols:
        s = _upper(_strip(s0))
        row = t.rows.get(s)
        if row is None:
            continue
        rec = _record_of_info(finviz_info(t.header, row))
        if not rec:
            continue
        rec["_from"] = "finviz_table"
        rec["_as_of"] = float(now)
        res[s] = rec
    return res, ""


class FactsOptions:
    def __init__(self, out="", inp="", now=0):
        self.out = out
        self.inp = inp
        self.symbols = []
        self.max_symbols = 1500
        self.gainer_days = 10
        self.fresh_hours = 20.0
        self.runway_max_cap = 2e9
        self.fam_max_age_h = 72.0
        self.table_max_age_h = 72.0
        self.profile_max_age_h = 96.0
        self.float_fill = True
        self.now = now


class FactsStats:
    def __init__(self):
        self.symbols = self.gainers = self.large = self.fresh = self.fam = self.read = self.failed = 0
        self.provider = self.level = ""
        self.held = self.written = False
        self.with_float = self.cached = 0
        self.float_fill = None
        self.error = ""


def build_facts(prod_data, repo_dir, o):
    st = FactsStats()
    now = float(o.now)
    cfgs, errs = pc.load_providers_file(pc.providers_path(prod_data, repo_dir))
    if cfgs is None:
        st.error = "etc/providers.json refused: " + (errs[0] if errs else "?")
        return st
    cfg = cfgs.services["fundamentals"]
    cfg.service = "fundamentals_facts"
    chain = pc.ProviderChain(cfg, prod_data)
    if not pc.read_feeds_owner(prod_data).osa():
        r = chain.run(o.now, lambda p: pc.Attempt(False, "not asked"))
        st.held = True
        st.level = pc.level_name(r.level)
        st.error = pc.FEEDS_HELD
        return st
    fdir = o.out + "/news/facts"
    path = fdir + "/facts.json"
    json_io._check(fdir)
    os.makedirs(fdir, exist_ok=True)
    try:
        lock = os.open(fdir + "/facts.lock", os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC, 0o666)
    except OSError:
        lock = -1
    try:
        if lock < 0:
            raise OSError
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        if lock >= 0:
            os.close(lock)
        st.error = "another facts run is running (news/facts/facts.lock)"
        return st
    try:
        return _build(st, chain, o, now, path)
    finally:
        os.close(lock)


def _build(st, chain, o, now, path):
    cache = {}
    doc = _read_oj(_pick(o, "news/facts/facts.json"))
    if isinstance(doc, dict) and isinstance(doc.get("symbols"), dict):
        cache = doc["symbols"]
    gainers = []
    if not o.symbols:
        gainers = _recent_gainers(o, o.gainer_days)
        symbols = list(gainers)
        symbols += [k for k, v in cache.items() if not _fill_only(v)]
        w = _read_oj(_pick(o, "news/watch.json"))
        if isinstance(w, dict) and isinstance(w.get("symbols"), dict):
            symbols += list(w["symbols"])
    else:
        symbols = list(o.symbols)
    st.gainers = len(gainers)
    table = _Table()
    table_ok, table_why = _load_table(o, table)
    syms, seen = [], set()
    for s0 in symbols:
        if not s0 or s0[0] == "^":
            continue
        s = _upper(s0)
        if s not in seen:
            seen.add(s)
            syms.append(s)
    if o.runway_max_cap != 0:
        small = []
        for s in syms:
            cap = _get(cache.get(s), "market_cap")
            if cap is None and table_ok and s in table.rows:
                info = finviz_info(table.header, table.rows[s])
                if "marketCap" in info:
                    cap = float(info["marketCap"])
            if cap is not None and _fnum(cap) >= o.runway_max_cap:
                st.large += 1
            else:
                small.append(s)
        syms = small
    if 0 <= o.max_symbols < len(syms):
        syms = syms[:o.max_symbols]
    st.symbols = len(syms)
    stale = []
    for s in syms:
        asof = _get(cache.get(s), "_as_of")
        a = _fnum(asof) if _truthy(asof) else 0.0
        if o.fresh_hours == 0 or now - a >= o.fresh_hours * 3600:
            stale.append(s)
    st.fresh = len(syms) - len(stale)
    to_read = []
    famd = _pick(o, "var/osa_fam/fundamentals")
    for s in stale:
        fam = famd + "/" + s + ".json" if famd else ""
        mt = _mtime(fam) if fam else -1.0
        if mt >= 0 and now - mt < o.fam_max_age_h * 3600:
            rec = _fam_fundamentals(fam)
            if rec:
                nrec = cache[s] if isinstance(cache.get(s), dict) else {}
                _employees_dated(rec, "fam", now)
                nrec.update(rec)
                if rec.get("float_shares") is not None:
                    nrec["float_from"] = "fam"
                    nrec["float_as_of"] = now
                nrec["_from"] = "fam"
                nrec["_as_of"] = now
                cache[s] = nrec
                st.fam += 1
                continue
        to_read.append(s)
    if to_read:
        def fetch(p):
            if p.name != "finviz_elite":
                return pc.Attempt(False, "no reader for provider " + p.name + " in this build")
            if not table_ok:
                return pc.Attempt(False, table_why)
            for s in to_read:
                row = table.rows.get(s)
                rec = {} if row is None else _record_of_info(finviz_info(table.header, row))
                if not rec:
                    st.failed += 1
                    continue
                nrec = cache[s] if isinstance(cache.get(s), dict) else {}
                _employees_dated(rec, "yahoo", now)
                nrec.update(rec)
                if rec.get("float_shares") is not None:
                    nrec["float_from"] = "yahoo"   # the reference project's name for its info read, kept for its readers
                    nrec["float_as_of"] = now
                nrec["_from"] = "yahoo"
                nrec["_as_of"] = now
                nrec["source"] = p.name
                cache[s] = nrec
                st.read += 1
            return pc.Attempt(True, "")
        r = chain.run(o.now, fetch)
        st.provider = r.provider
        st.level = pc.level_name(r.level)
        if not r.ok:
            st.failed = len(to_read)
    else:
        st.level = "PASS"
    if o.float_fill:
        st.float_fill = _float_fill(o, cache, now)
        st.with_float = sum(1 for v in cache.values() if _truthy(_get(v, "float_shares")))
        st.cached = len(cache)
    ok, why = json_io.atomic_write(path, json.dumps({"updated": now, "symbols": cache}))
    if not ok:
        st.error = "cannot write " + path + ": " + why
        return st
    st.written = True
    return st


USAGE = ("usage: news facts [--live] [--now T] [--symbols A,B] [--max N] [--fresh-hours H] [--gainer-days N]\n"
         "                  [--runway-max-cap C] [--fam-max-age-hours H] [--table-max-age-hours H]\n"
         "                  [--profile-max-age-hours H] [--float-fill 0|1] [--out DIR] [--in DIR]\n")
_VALUED = ("--now", "--symbols", "--max", "--fresh-hours", "--gainer-days", "--runway-max-cap", "--fam-max-age-hours",
           "--table-max-age-hours", "--profile-max-age-hours", "--float-fill", "--out", "--in")


def _number(s):
    try:
        if not s or s != s.strip() or "_" in s:
            return None
        return float(s)
    except ValueError:
        return None


def facts_main(argv, repo_dir, out=None, err=None):
    out = out or sys.stdout
    err = err or sys.stderr
    prod_root = json_io.data_root()
    if not prod_root:
        err.write("news facts: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 2
    o = FactsOptions(now=int(_time.time()), inp=os.environ.get("OSA_PUBLIC_OSA_DATA", ""))
    live = out_given = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--live":
            live = True
        elif a in _VALUED:
            if i + 1 >= len(argv):
                err.write(USAGE)
                return 64
            i += 1
            s = argv[i]
            if a == "--symbols":
                o.symbols += [_strip(w) for w in s.split(",") if _strip(w)]
            elif a == "--out":
                o.out, out_given = s, True
            elif a == "--in":
                o.inp = s
            elif a == "--now":
                d = _number(s)
                t = cal.parse_time(s) if d is None else None
                if d is not None:
                    o.now = int(d)
                elif t is not None:
                    o.now = t
                else:
                    err.write(USAGE)
                    return 64
            else:
                d = _number(s)
                if d is None or d < 0:
                    err.write(USAGE)
                    return 64
                if a == "--max":
                    o.max_symbols = int(d)
                elif a == "--fresh-hours":
                    o.fresh_hours = d
                elif a == "--gainer-days":
                    o.gainer_days = int(d)
                elif a == "--runway-max-cap":
                    o.runway_max_cap = d
                elif a == "--fam-max-age-hours":
                    o.fam_max_age_h = d
                elif a == "--table-max-age-hours":
                    o.table_max_age_h = d
                elif a == "--profile-max-age-hours":
                    o.profile_max_age_h = d
                elif a == "--float-fill":
                    o.float_fill = d != 0
        else:
            err.write(USAGE)
            return 64
        i += 1
    if not out_given:
        err.write("news facts is disabled: this twin enables no job (--live" + (" given" if live else "") +
                  "); use --out DIR for a test\n")
        return 2
    home = os.environ.get("HOME", "")
    if (not output_allowed(prod_root, o.out, o.inp) or not output_allowed(prod_root, o.out, os.environ.get("OSA_PUBLIC_OSA_DATA", "")) or
            (home and not output_allowed(prod_root, o.out, home + "/osa_data"))):
        err.write("news facts: refused: " + o.out + " is the reference project's data and it was not handed over\n")
        return 2
    st = build_facts(prod_root, repo_dir, o)
    if st.held:
        err.write("news facts refused: " + pc.FEEDS_HELD + " (status " + st.level + ")\n")
        return 2
    out.write(json_io.dumps({"symbols": st.symbols, "gainers": st.gainers, "large": st.large, "fresh": st.fresh,
                             "fam": st.fam, "read": st.read, "failed": st.failed, "provider": st.provider,
                             "level": st.level, "with_float": st.with_float, "cached": st.cached,
                             "float_fill": st.float_fill, "written": st.written, "error": st.error}) + "\n")
    if "another facts run" in st.error:
        return 3
    return 0 if st.written else 1

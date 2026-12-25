# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""gather: the SIP run inputs, what the engine assembles before each SIP plan run, into
<output root>/var/osa_sip_run_cpp/driver/<stamp>/:

  screens/out/   universe.csv, gainers.csv (+ _dtypes.json), screens.json, alpaca_scan.json (screens.py)
  inputs/        meta.json (stamp, now, phase, tickers, the settings), universe / gainers copied, news_hot.json,
                 picks.json, inputs.json (each analyzed symbol's profile and news fields), bars.jsonl (the daily
                 bars, then the intraday bars the lists ask for), bar_sources.json, bar_naive.json,
                 bar_errors.json, corrections.json ({}: the twin applies no regression corrections), needs_profile.json

`osa_services sip run --latest` reads that folder. The bars come through a function the caller gives (bars(BarsQuery) ->
BarsResult: the saved answers of a replay); nothing here reads the network. Left out, as in the reference engine:
the direct news fetch, the quote store's bars, the macro record, the employees / crowdfunding records."""
import functools
import json
import math
import os
import re
import shutil

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.news.item import about_by_text
from osa.data.news.store import Store
from osa.data.sip import base as sipb
from osa.data.sip.run import RunOptions, run_plan
from osa.data.sip.select import _pick_cmp, select

from . import screens as scr
from .bars import DAILY, MINUTE, day_iso, period_first_day
from .fetch import BarsQuery
from .screener import latest_table

INFO_FIELDS = ("floatShares", "sharesShort", "shortPercentOfFloat", "shortRatio", "marketCap", "longName", "shortName",
               "sector", "industry")
NEWS_KEYS = ("news_count", "tagged_news_count", "latest_news", "news_tags", "news_newest_ns", "news_naive",
             "news_sources", "news_rating")


def pystrip(s):
    return s.strip(" \t\n\r\f\v")


def _upper(s):
    return scr.upper(s)


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def sval(j, k, d=""):
    v = j.get(k) if isinstance(j, dict) else None
    return v if isinstance(v, str) else d


def nval(j, k, d):
    v = j.get(k) if isinstance(j, dict) else None
    return float(v) if _isnum(v) else d


def _has(lst, t):
    return isinstance(lst, list) and any(isinstance(x, str) and x == t for x in lst)


def _jdump(v):
    """nlohmann's compact dump of a JSON value (keys in insertion order)"""
    import json
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def _read_json(path):
    if not path:
        return None
    text = json_io.read_text(path)
    if text is None:
        return None
    import json
    try:
        return json.loads(text)
    except ValueError:
        return None


class _Missing:
    pass


MISSING = _Missing()


class Roots:
    """where the gather reads: the output root first, then the input root (read only; "" = none); prod_data: the news"""

    def __init__(self, out_root="", osa_data="", prod_data=""):
        self.out_root, self.osa_data, self.prod_data = out_root, osa_data, prod_data

    def first(self, rel):
        for r in (self.out_root, self.osa_data):
            if r and os.path.exists(r + "/" + rel):
                return r + "/" + rel
        return ""


class RunClock:
    def __init__(self, now):
        self.now = now
        self.now_iso = cal.et_iso(now)
        d = self.now_iso
        self.stamp = d[0:4] + d[5:7] + d[8:10] + "_" + d[11:13] + d[14:16] + d[17:19]
        self.phase = sipb.session_phase(self.now_iso)


def run_clock(now):
    return RunClock(now)


def effective_record(path, now):
    """{file, generated, age_hours, selected, error} of an effective list file"""
    rec = {"file": path, "generated": "", "age_hours": None, "selected": [], "error": ""}
    text = json_io.read_text(path) if path else None
    if text is None:
        rec["error"] = ("unreadable: cannot read " + path) if (path and os.path.exists(path)) else "missing"
        return rec
    import json
    try:
        doc = json.loads(text)
    except ValueError:
        rec["error"] = "unreadable: not JSON"
        return rec
    if not isinstance(doc, dict) or not isinstance(doc.get("selected"), list):
        rec["error"] = "bad file"
        return rec
    ep, ok = 0.0, False
    if "generated_epoch" in doc:
        g = doc["generated_epoch"]
        if _isnum(g):
            ep = float(g)
            ok = math.isfinite(ep)
        elif isinstance(g, str):
            s = pystrip(g)
            m = re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|[+-]?(?:inf|infinity|nan)", s, re.I)
            if s and m:
                ep = float(s)
                ok = math.isfinite(ep)
    if not ok:
        rec["error"] = "bad file"
        return rec
    rec["selected"] = [_upper(pystrip(t)) for t in doc["selected"] if isinstance(t, str) and pystrip(t)]
    g = doc.get("generated", MISSING)
    rec["generated"] = "" if g is MISSING else (g if isinstance(g, str) else _jdump(g))
    rec["age_hours"] = round((float(now) - ep) / 3600.0 * 1000.0) / 1000.0
    return rec


def _sip_params(st):
    mp = st.get("model_params")
    if isinstance(mp, dict) and isinstance(mp.get("sip"), dict):
        return mp["sip"]
    return {}


def _effective_fresh(rec, max_age):
    return (isinstance(rec, dict) and bool(rec) and not sval(rec, "error") and _isnum(rec.get("age_hours")) and
            rec["age_hours"] <= max_age)


def _fresh_list(rec, max_age, allow, deny):
    src, out = [], []
    if _effective_fresh(rec, max_age):
        src += [t for t in rec["selected"] if isinstance(t, str)]
    if isinstance(allow, list):
        src += [t for t in allow if isinstance(t, str)]
    for t in src:
        if t not in out and not _has(deny, t):
            out.append(t)
    return out


def run_tickers(st):
    """the tickers every run analyzes: the fresh day trade ETFs and the premium names (+ allowlists - denylists)"""
    out = []

    def add(v):
        for t in v:
            if t not in out:
                out.append(t)
    sip = _sip_params(st)

    def lst(k):
        return sip[k] if k in sip else []
    etf = st.get("etf_effective", {}) if "etf_effective" in st else {}
    a = sip.get("etf_add_to_run")
    if not isinstance(a, bool) or a:
        add(_fresh_list(etf, nval(sip, "etf_max_age_hours", 30), lst("etf_allowlist"), lst("etf_denylist")))
    prem = st.get("premium_effective", {}) if "premium_effective" in st else {}
    spots, reserved = nval(sip, "premium_spots", 3.0), nval(sip, "premium_spots_reserved", 0.0)
    a = sip.get("premium_add_to_run")
    if (not isinstance(a, bool) or a) and (spots > 0 or reserved > 0):
        add(_fresh_list(prem, nval(sip, "premium_max_age_hours", 30), lst("premium_allowlist"), lst("premium_denylist")))
    return out


class Screens:
    def __init__(self):
        self.universe = scr.DFrame()
        self.gainers = scr.DFrame()
        self.log = []
        self.failed = 0
        self.asked = 0
        self.finviz = False



class ExportTally:
    """the Finviz exports the rate limiter held back or gave up on (a response's rate_limited)"""

    def __init__(self):
        self.rate_limited = 0
        self.last_limited = ""
        self.retried = 0   # exports sent again after a failure that was not a 429 (the engine's live ExportRetry)


def screens_usable(s):
    """the reference rule (its SIP driver's post phase): a failed table is logged and the run goes on; the screens
    fail only when every asked export failed or the universe is empty. True for a partial answer that is usable."""
    return s.failed == 0 or (s.failed < s.asked and bool(s.universe.rows))


def exports_error(s, tally):
    """the screens chain's error of a Finviz attempt ("4 of 10 exports failed", "(3 rate limited: ...)" added)"""
    e = "%d of %d exports failed" % (s.failed, s.asked)
    if tally.rate_limited:
        e += " (%d rate limited: %s)" % (tally.rate_limited, tally.last_limited)
    return e

def compose_screens(S, phase, ex, yahoo_quotes, table_dir, out_root, now, scan):
    """the screens of the run: the universe (saved tables or the screener chain's file) and the gainers (the export
    through ex, else the free day_gainers quotes, else none), the gainers scan merged"""
    r = Screens()
    n = scr.Counter()
    ph = phase or "regular"
    shared_mv = shared_g = scr.DFrame()
    shared = False
    if ex is not None and ph != "post" and not S.flag("separate_finviz_exports", False):
        mg = scr.movers_and_gainers(S, ex, r.log, n)
        if mg is not None:
            shared, (shared_mv, shared_g) = True, mg
    r.universe = scr.DFrame(["Ticker", "Pre_Score"])
    if S.text("source", "auto") != "none":
        got = False
        try:
            fr = scr.finviz_universe(S, table_dir, now, r.log)
            mv = shared_mv.copy() if shared else scr.finviz_movers(S, ex, r.log, n) if ex is not None else scr.DFrame()
            if mv.rows:
                have = {scr.cstr(x, "Ticker") for x in fr.rows}
                for c in mv.cols:
                    fr.add_col(c)
                before = len(have)
                for x in mv.rows:
                    t = scr.cstr(x, "Ticker")
                    if t not in have:
                        have.add(t)
                        fr.rows.append(dict(x))
                r.log.append("movers screen added %d new ticker(s) to the Finviz universe" % (len(have) - before))
            r.log.append("Finviz list: %d stocks" % len(fr.rows))
            got = True
        except (scr.ScreenError, ValueError) as e:
            r.log.append("WARNING " + str(e) + ", trying the screener chain's universe")
            try:
                m = S.num("finviz_max_age", 4)
                fr = scr.chain_universe(out_root, m if m > 4 else 4, now, r.log)
                got = True
            except (scr.ScreenError, ValueError) as e2:
                r.log.append("ERROR " + str(e2))
        if got:
            r.universe = scr.prescreen(fr, S)
    if ex is not None:
        if shared:
            r.gainers = shared_g.copy()
        elif ph == "post":
            r.gainers = scr.afterhours_gainers(S, ex, r.log, n)
        else:
            r.gainers = scr.finviz_gainers(S, ex, r.log, n)
    elif yahoo_quotes is not None:
        r.gainers = scr.yahoo_gainers(yahoo_quotes, S)
        r.log.append("Yahoo day_gainers (the backup): %d gainers" % len(r.gainers.rows))
    r.failed, r.asked = n.failed, n.asked
    r.finviz = ex is not None and r.failed == 0
    if S.flag("alpaca_gainers", False) and isinstance(scan, dict):
        al = scr.alpaca_rows(scan, S)
        r.gainers = scr.merge_alpaca(r.gainers, al)
        r.log.append("alpaca gainers: %d rows from the gainers scan" % len(al.rows))
    return r


# ---- the pieces ----
def bar_line(b, sym, period, interval, minute, yahoo):
    """one bars.jsonl line"""
    def f(v):
        return None if v != v else float(v)
    line = {"k": "m" if minute else "d", "s": sym}
    if minute:
        line["ts"] = int(b.t)
    else:
        line["d"] = day_iso(b.day)
    line["o"], line["h"], line["l"], line["c"] = f(b.o), f(b.h), f(b.l), f(b.c)
    # the fetcher's lines: int(x['v']) as a float; the free backup's lines: the volume as given
    v = float(b.v)
    line["v"] = None if v != v else (v if yahoo else float(int(v)))
    line["f"] = 1
    line["p"] = period
    line["i"] = interval
    return sipb.py_dumps(line)


_FULL = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{1,2}):(\d{1,2})\s+([AaPp][Mm])")
_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")


def earnings_epoch(text):
    """'11/5/2026 4:30:00 PM' (US Eastern) -> UTC seconds; None when not a time"""
    t = pystrip(text)
    if not t or t in ("-", "nan"):
        return None
    h = mi = s = 0
    m = _FULL.fullmatch(t)
    if m:
        mo, d, y, h12, mi, s = (int(x) for x in m.groups()[:6])
        if h12 < 1 or h12 > 12 or mi > 59 or s > 61:
            return None
        h = h12 % 12 + (12 if m.group(7)[0] in "Pp" else 0)
    else:
        m = _DATE.fullmatch(t)
        if not m:
            return None
        mo, d, y = (int(x) for x in m.groups())
    if mo < 1 or mo > 12 or d < 1 or d > 31:
        return None
    return int(cal.from_et(cal.Date(y, mo, d), h * 60 + mi, s))


def info_row(row):
    """profile_source.info_row: a profile table row (column -> text) as the info record"""
    def get(k):
        return row.get(k, "")
    out = {}
    company = pystrip(get("Company"))
    if company:
        out["longName"] = company
        out["shortName"] = company
    for k, c in (("sector", "Sector"), ("industry", "Industry")):
        v = pystrip(get(c))
        if v:
            out[k] = v
    for k, c in (("marketCap", "Market Cap"), ("floatShares", "Shares Float"), ("shortPercentOfFloat", "Short Float"),
                 ("shortRatio", "Short Ratio")):
        if not row.get(c):
            continue
        v = scr.parse_number(row[c])
        if v == v:
            out[k] = v
    e = earnings_epoch(get("Earnings Date"))
    if e is not None:
        out["earningsTimestamp"] = e
    if out:
        out["profileSource"] = "finviz"
    return out


def load_profile(path):
    """(symbol -> info record, why)"""
    info = {}
    text = json_io.read_text(path)
    if text is None:
        return info, "cannot read " + path
    if text.startswith("﻿"):
        text = text[1:]
    rows = scr.csv_rows(text)
    if not rows:
        return info, "empty table"
    head = rows[0]
    tick = -1
    for i, c in enumerate(head):
        if c == "Ticker":
            tick = i
    if tick < 0:
        return info, "no Ticker column"
    for rec in rows[1:]:
        sym = _upper(pystrip(rec[tick] if tick < len(rec) else ""))
        if not sym or sym in info:   # the first row of a ticker wins
            continue
        row = {}
        for i, c in enumerate(head):
            if c not in row:
                row[c] = rec[i] if i < len(rec) else ""
        info[sym] = info_row(row)
    return info, ""


_TAGS = [(name, re.compile(p, re.I)) for name, p in (
    ("Earnings", r"earnings|quarter|q[1-4]\b|revenue|eps|results|profit"),
    ("Guidance", r"guidance|outlook|forecast|raises|lowers|cuts"),
    ("Analyst", r"upgrade|downgrade|price target|initiat|overweight|underweight|outperform|neutral rating"),
    ("M&A", r"acqui|merger|buyout|takeover|deal to buy|to be bought"),
    ("Regulatory", r"fda|sec\b|approval|antitrust|regulator|probe|investigation|ftc|doj"),
    ("Legal", r"lawsuit|sues|settle|court|verdict"),
    ("Capital", r"offering|buyback|repurchase|dividend|split|debt|notes due"),
    ("Product", r"launch|unveil|release|partnership|contract|order"),
    ("Management", r"\bceo\b|\bcfo\b|resign|appoint|steps down|executive"),
    ("Short squeeze", r"short squeeze|short sellers?|short interest|squeez"))]


def tag_headline(title):
    out = [name for name, rx in _TAGS if rx.search(title)]
    return ", ".join(out) if out else "General"


def news_seen_by(fetched, now):
    """true when a news item first seen (fetched) at `fetched` had arrived by `now` (0 = not known: kept)"""
    return fetched <= 0 or fetched <= now


_HALT = re.compile(
    r"trading (?:halt|pause)|\b(?:trading|shares|stock) (?:was |were |is |are )?halted\b|circuit[- ]breaker|"
    r"volatility (?:pause|halt)|\bLULD\b|\bLUDP\b|"
    r"\bresum(?:e|es|ed|ing)\b[^.;]{0,20}\btrad(?:e|es|ed|ing)\b|resumption of trading", re.I)


def is_halt_notice(title, apis):
    if any(pystrip(a) == "nasdaq_halts" for a in apis.split(",")) if apis else False:
        return True
    return bool(_HALT.search(title))


def _bkey(s):
    return s.encode("utf-8", "surrogateescape")


def _jtext(x):
    return x if isinstance(x, str) else _jdump(x)


SCORES = {"explode": 3, "up_lot": 2, "up_little": 1, "down_little": -1, "down_lot": -2, "dumped": -3}


def news_fields(items, now_ns, news_days, naive):
    """a symbol's news fields from its items (the store's items, newest first): news_count ... news_rating, "tie\""""
    rows = []
    now_s = now_ns // 1000000000
    for i in items:
        ts = i.get("ts")
        if not _isnum(ts):
            continue
        t = int(ts)
        title = pystrip(sval(i, "title"))
        if not title:
            continue
        now_w, t_w = now_ns, t * 1000000000
        if naive:
            now_w += cal.et_offset(now_s) * 1000000000
            t_w += cal.et_offset(t) * 1000000000
        dd = (now_w - t_w) // 86400000000000
        if dd > news_days:
            continue
        tg = [_jtext(x) for x in i["tags"]] if isinstance(i.get("tags"), list) else []
        tags = ", ".join(tg) if tg else tag_headline(title)
        apis = ", ".join(_jtext(x) for x in i["apis"]) if isinstance(i.get("apis"), list) else ""
        rows.append({"t": t, "k": t + cal.et_offset(t) if naive else t, "tags": tags, "detail": title, "apis": apis,
                     "rating": sval(i, "rating")})
    rows.sort(key=lambda r: r["k"])
    if not rows:
        return {"news_count": 0, "tagged_news_count": 0, "latest_news": "", "news_tags": "", "news_newest_ns": None,
                "news_naive": False, "news_sources": "", "news_rating": "", "tie": False}
    tie, tagged = False, 0
    tagset, apiset = set(), set()
    for r in rows:
        if r["tags"] != "General":
            tagged += 1
        if r["tags"]:
            for t in r["tags"].split(","):
                tagset.add(pystrip(t))
        for a in (r["apis"].split(",") if r["apis"] else []):
            a = pystrip(a)
            if a:
                apiset.add(a)
    last = rows[-1]
    out = {"news_count": len(rows), "tagged_news_count": tagged, "latest_news": last["detail"]}
    for r in rows:
        if r["k"] == last["k"] and r["detail"] != last["detail"]:
            tie = True
    out["news_tags"] = ", ".join(sorted(tagset, key=_bkey))
    tmax = last["t"]
    out["news_newest_ns"] = (tmax + cal.et_offset(tmax)) * 1000000000 if naive else tmax * 1000000000
    out["news_naive"] = naive
    out["news_sources"] = ", ".join(sorted(apiset, key=_bkey))
    best, besta, bestt = "", -1, 0
    for r in rows:
        sc = SCORES.get(r["rating"])
        if sc is None:
            continue
        if sc > 0 and is_halt_notice(r["detail"], r["apis"]):
            continue
        a = abs(sc)
        if a > besta:
            besta, best, bestt = a, r["rating"], r["k"]
        elif a == besta and r["k"] == bestt and r["rating"] != best:
            tie = True
    out["news_rating"] = best
    out["tie"] = tie
    return out


def about_symbol(item, sym):
    """news_source.about: 1 about the symbol, 0 a mention only, -1 no subjects"""
    subs = item.get("subjects")
    if not isinstance(subs, list):
        return -1
    u = _upper(sym)
    for x in subs:
        if _upper(x if isinstance(x, str) else _jdump(x)) == u:
            return 1
    return 0


def about_items(news, sym, counts):
    """a symbol's items about it (or with no subjects), the mentions counted: counts [ctx, about, none] updated"""
    items = []
    for i in news.get(_upper(sym), []):
        a = about_symbol(i, sym)
        if a == 0:
            counts[0] += 1
            continue
        counts[1 if a == 1 else 2] += 1
        items.append(i)
    return items


def news_about(prod_data, now, symbols, news_days):
    """A257: the gather's news step alone: the store's items of the last 7 days for `symbols` at `now`:
    {"news_symbols", "about", "context", "no_subjects", "symbols": {sym: news_fields + news_context_count}}"""
    news = news_index(prod_data, now, 7)
    about = context = none = news_symbols = 0
    per = {}
    now_ns = int(now) * 1000000000
    for sym in symbols:
        counts = [0, 0, 0]
        items = about_items(news, sym, counts)
        context += counts[0]
        about += counts[1]
        none += counts[2]
        if items:
            news_symbols += 1
        nf = news_fields(items, now_ns, news_days, False)
        nf["news_context_count"] = counts[0]
        per[sym] = nf
    return {"news_symbols": news_symbols, "about": about, "context": context, "no_subjects": none, "symbols": per}


def news_index(prod_data, now, days):
    """the news store's items of the last `days` days by symbol, newest first. An item first seen (fetched) after `now`
    is left out: a gather run again for a past time sees only what had arrived by then."""
    by = {}
    if not prod_data:
        return by
    store = Store(prod_data)
    allit = []
    for d in range(days + 1, -1, -1):
        allit += store.day_items(cal.et_iso(now - d * 86400)[:10])
    start = math.floor(float(now) - days * 86400.0)
    seen = set()
    for i in allit:
        key = i.id + "|" + str(i.time)
        if i.time < start or not news_seen_by(i.fetched, now) or key in seen:
            continue
        seen.add(key)
        o = {"ts": i.time, "title": i.title, "tags": list(i.tags), "apis": list(i.apis), "rating": i.rating}
        if isinstance(i.subjects, list):
            o["subjects"] = i.subjects
            # A257: osa_prod's store writes "subjects": [] on every item, which about_symbol read as "a mention only" of
            # every symbol; an item with no subjects gets them from its symbols and title (news about_by_text)
            if not i.subjects:
                o["subjects"] = [x for x in i.symbols if about_by_text(i.symbols, i.title, x)]
        for s in sorted(set(i.symbols), key=_bkey):
            by.setdefault(_upper(s), []).append(o)
    for k in by:
        by[k].sort(key=lambda o: -o["ts"])
    return by


def read_hot(path, max_age_min, now):
    """the hot list's entries fresh at now (max_age_min < 0: all)"""
    doc = _read_json(path)
    out = []
    if not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
        return out
    for e in doc["items"]:
        pub, fa = sval(e, "published"), sval(e, "fresh_at")
        fresh = max(pub, fa, key=_bkey)
        if max_age_min >= 0:
            ts = cal.parse_time(fresh)
            if ts is None:
                continue
            age = float(now - ts)
            if age > max_age_min * 60 or (age < 0 and fa == fresh):
                continue
        out.append(e)
    return out


def prune_driver_runs(driver_dir, keep, archive_root):
    """the driver folder's retention: the newest `keep` runs stay; an older run is removed only when it was copied into
    the replay archive (its .archived marker) while the archive is on (<archive_root>/replay is a folder).
    archive_root "" = the archive is off: every run past the newest `keep` goes. Returns the removed folders."""
    try:
        names = os.listdir(driver_dir)
    except OSError:
        return []
    runs = sorted(os.path.join(driver_dir, n) for n in names
                  if len(n) == 15 and os.path.isdir(os.path.join(driver_dir, n)))
    archive_on = bool(archive_root) and os.path.isdir(archive_root + "/replay")
    gone = []
    for i in range(0, max(0, len(runs) - keep)):
        if archive_on and not os.path.exists(runs[i] + "/.archived"):
            continue
        if not json_io.write_allowed(runs[i]):
            continue
        try:
            shutil.rmtree(runs[i])
            gone.append(runs[i])
        except OSError:
            pass
    return gone


def replay_archive_root():
    """$OSA_PUBLIC_ARCHIVE ("" = the archive is off; the twin never guesses a path)"""
    return os.environ.get("OSA_PUBLIC_ARCHIVE", "")


class Options:
    def __init__(self):
        self.roots = Roots()
        self.clock = None
        self.settings = {}
        self.tickers = []
        self.dir = ""
        self.universe_csv = self.universe_dtypes = self.gainers_csv = self.gainers_dtypes = ""
        self.hot_file = self.picks_file = ""
        self.profile_table = ""
        self.regime_file = ""   # the day's market regime ($OSA_PROD_DATA/regime/<day>.json): the report page's badge
        self.hv_picks = None    # the newest hourly volume picks (hv_picks/1), None when none: their stocks get bars
        self.table_dir = ""


class Result:
    def __init__(self):
        self.ok = False
        self.error = ""
        self.inputs = ""
        self.summary = {}
        self.pool = []


def _write(path, text):
    ok, why = json_io.atomic_write(path, text)
    return "" if ok else "cannot write " + path + ": " + why


def _first_err(*pairs):
    for path, text in pairs:
        e = _write(path, text)
        if e:
            return e
    return ""


def _is_yahoo(bars):
    r = bars[0].rec
    return not isinstance(r, dict) or "vw" not in r


def _start(period, now, dflt):
    first = period_first_day(period, now)
    return now - dflt if first < 0 else cal.from_et(cal.civil_from_days(first), 0)


def gather(o, bars):
    """the inputs folder up to the bar pool -> Result"""
    g = Result()
    s = g.summary
    g.inputs = o.dir + "/inputs"
    st = o.settings
    c = o.clock
    now_ns = int(c.now) * 1000000000

    def sflag(k, d):
        v = st.get(k)
        return v if isinstance(v, bool) else d
    settings = dict(st)
    settings.pop("finviz_auth", None)
    meta = {"stamp": c.stamp, "now": c.now_iso, "now_ns": now_ns,
            "now_wall_ns": now_ns + cal.et_offset(c.now) * 1000000000, "phase": c.phase, "tickers": list(o.tickers),
            "settings": settings}
    if isinstance(settings.get("market_regime"), dict) and settings["market_regime"]:
        meta["market_regime"] = settings["market_regime"]
    elif o.regime_file:   # A445: the engine's record had it, the twin's was always empty, so the page showed no badge
        rg = _read_json(o.regime_file)
        if isinstance(rg, dict) and rg.get("schema") == "regime/1":
            dd = rg.get("drawdown_pct", 0.0)
            meta["market_regime"] = {"state": sval(rg, "regime"), "drawdown_pct": dd if _isnum(dd) else 0.0,
                                     "last_date": sval(rg, "asof")}
    err = _first_err((g.inputs + "/universe.csv", o.universe_csv), (g.inputs + "/universe_dtypes.json", o.universe_dtypes),
                     (g.inputs + "/gainers.csv", o.gainers_csv), (g.inputs + "/gainers_dtypes.json", o.gainers_dtypes))
    if err:
        g.error = err
        return g

    # the news hot list and the hot picks
    hot = []
    hot_file = o.hot_file or o.roots.first("news/hot/hot_list.json")
    if sflag("news_hot", True) and hot_file:
        h = _read_json(hot_file) if (o.hot_file and hot_file.endswith(".json") and len(hot_file) > 5) else None
        if isinstance(h, list):
            hot = h   # a recorded entries list
        else:
            hot = read_hot(hot_file, nval(st, "news_hot_max_age_min", 240), c.now)
    s["hot"] = len(hot)
    s["hot_from"] = hot_file
    picks = []
    doc = _read_json(o.picks_file or o.roots.first("picks/active.json"))
    if isinstance(doc, list):
        picks = doc   # recorded entries
    elif isinstance(doc, dict) and isinstance(doc.get("picks"), list):
        act = [p for p in doc["picks"] if isinstance(p, dict) and _bkey(sval(p, "expires_at")) > _bkey(c.now_iso)]
        picks = sorted(act, key=functools.cmp_to_key(_pick_cmp))
    s["picks"] = len(picks)

    # select
    inp = sipb.RunInputs()
    inp.meta = meta
    inp.settings = meta["settings"]
    inp.now, inp.stamp, inp.phase = c.now_iso, c.stamp, c.phase
    u, why = sipb.read_csv(g.inputs + "/universe.csv")
    if u is None:
        g.error = why
        return g
    gn, why = sipb.read_csv(g.inputs + "/gainers.csv")
    if gn is None:
        g.error = why
        return g
    inp.universe, inp.gainers = u, gn
    inp.news_hot, inp.picks = hot, picks
    sel = select(inp)
    # the hourly volume picks' stocks (a core with sel_universe hourly_volume lists from them): their bars with the
    # rest; no other core's list changes
    hv = o.hv_picks
    if isinstance(hv, dict) and isinstance(hv.get("picks"), list):
        have, added = set(sel.symbols), 0
        for p in hv["picks"]:
            t = sval(p, "symbol") if isinstance(p, dict) else ""
            if not t or t in have:
                continue
            have.add(t)
            sel.symbols.append(t)
            added += 1
        err = _write(g.inputs + "/hv_picks.json", json.dumps(hv, separators=(",", ":"), ensure_ascii=False) + "\n")
        if err:
            g.error = err
            return g
        s["hv_picks"] = {"at": sval(hv, "at"), "picks": len(hv["picks"]), "added": added}
    s["symbols"] = len(sel.symbols)

    # the daily bars: the quotes chain (the paid bars, then the free backup for the ones it lacks)
    history = sval(st, "history", "1y")
    q = BarsQuery(symbols=sel.symbols, timeframe="1Day", frame=DAILY, now=c.now)
    q.start = _start(history, c.now, 366 * 86400)
    br = bars(q)
    lines, ylines = [], []
    sources, naive, errors, daily, ysyms = {}, {}, {}, {}, []
    for sym in sel.symbols:
        bl = br.bars.get(sym)
        key = sym + "|" + history + "|1d"
        if not bl:
            errors[sym] = {history + "|1d|0": "no daily bars (Alpaca SIP and Yahoo)"}
            continue
        yahoo = _is_yahoo(bl)
        dst = ylines if yahoo else lines
        for b in bl:
            dst.append(bar_line(b, sym, history, "1d", False, yahoo) + "\n")
        daily[sym] = len(bl)
        if yahoo:
            ysyms.append(sym)
        else:
            sources[key] = "alpaca_sip"
            naive[key] = True   # the paid daily frames are naive
    for sym in ysyms:   # the backup's lines go after the paid ones
        sources[sym + "|" + history + "|1d"] = "yahoo"
        naive[sym + "|" + history + "|1d"] = False
    text = "".join(lines + ylines)
    s["bar_lines"] = text.count("\n")
    s["bars_by_source"] = {k: br.by_source[k] for k in sorted(br.by_source, key=_bkey)}
    if br.error:
        s["bars_error"] = br.error

    # the profile table (the paid table the market_screener job saves)
    # A259 (H9): a table up to finviz_max_age hours old is fresh; when there is none, the newest up to finviz_stale_ok
    # hours (default 1.5) is used with a WARN (profile_status "stale"); none at all: "missing"
    ptable, pstatus = o.profile_table, "ok"
    if not ptable:
        d = o.table_dir or o.roots.first("var/stock_market_data")
        fresh_h = nval(st, "finviz_max_age", 0.5)
        stale_h = max(fresh_h, nval(st, "finviz_stale_ok", 1.5))
        ptable = latest_table(d, "profile", fresh_h, c.now) if d else ""
        if not ptable and d:
            ptable = latest_table(d, "profile", stale_h, c.now)
            pstatus = "missing" if not ptable else "stale"
        elif not ptable:
            pstatus = "missing"
    if ptable:
        prof, pwhy = load_profile(ptable)
    else:
        prof, pwhy = {}, "no profile table in the last %d minutes" % int(nval(st, "finviz_stale_ok", 1.5) * 60)
    if pwhy and pstatus == "ok":
        pstatus = "missing"   # unreadable
    s["profile_table"] = ptable
    s["profile_status"] = pstatus
    m = re.search(r"_(\d+)\.csv$", os.path.basename(ptable))
    if m:
        s["profile_age_min"] = int((c.now - int(m.group(1))) / 60)
    if pwhy:
        s["profile_why"] = pwhy

    # the news store's items
    news_days = int(nval(st, "news_days", 3))
    news = news_index(o.roots.prod_data, c.now, 7)
    min_bars = int(nval(st, "min_bars", 60))
    inputs, no_profile, no_bars, short_bars = {}, [], [], []
    news_symbols = ties = about = context = none = 0
    all_stocks = o.roots.first("all_stocks")
    for sym in sel.symbols:
        key = sym + "|" + history + "|1d"
        if key not in sources:
            no_bars.append(sym)
            continue
        failed = daily[sym] < min_bars
        if failed:
            short_bars.append(sym)
        info = {}
        if not failed:
            info = prof.get(_upper(sym), {})
            if not any(k in info and info[k] is not None for k in INFO_FIELDS):
                no_profile.append(sym)
        e = {k: info[k] for k in INFO_FIELDS if k in info and info[k] is not None}
        items, ctx = [], 0
        if not failed:
            counts = [0, 0, 0]
            items = about_items(news, sym, counts)
            ctx = counts[0]
            about += counts[1]
            none += counts[2]
        context += ctx
        nv = naive[key] if isinstance(naive.get(key), bool) else True
        nf = news_fields(items, now_ns, news_days, nv)
        if items:
            news_symbols += 1
        if nf.get("tie") is True:
            ties += 1
        for k in NEWS_KEYS:
            e[k] = nf[k]
        e["news_context_count"] = ctx
        et = info.get("earningsTimestamp", MISSING)
        if et is not MISSING and et is not None and not (_isnum(et) and et == 0):
            e["earnings_ts"] = et
        elif "earningsTimestampStart" in info:
            e["earnings_ts"] = info["earningsTimestampStart"]
        else:
            e["earnings_ts"] = None
        name = sym.replace("^", "IDX_")
        e["tam_report"] = ("all_stocks/" + name + "/" + name + ".html"
                           if all_stocks and os.path.exists(all_stocks + "/" + name + "/" + name + ".html") else "")
        inputs[sym] = e
    s["entries"] = len(inputs)
    s["no_profile"] = no_profile
    checked = len(sel.symbols) - len(no_bars) - len(short_bars)   # A259: the profile's coverage
    without = len(no_profile)
    s["profile_coverage"] = {"checked": checked, "with": checked - without, "without": without,
                             "pct": math.floor(1000.0 * (checked - without) / checked + 0.5) / 10.0 if checked > 0 else 0.0}
    s["no_daily_bars"] = no_bars
    s["short_daily_bars"] = short_bars
    s["news_symbols"] = news_symbols
    s["news_ties"] = ties
    s["news_subjects"] = {"about": about, "context": context, "no_subjects": none}
    s["corrections"] = "none (osa_prod applies no regression corrections)"
    err = _first_err((g.inputs + "/inputs.json", sipb.py_dumps(inputs) + "\n"),
                     (g.inputs + "/meta.json", sipb.py_dumps(meta, 1) + "\n"),
                     (g.inputs + "/news_hot.json", sipb.py_dumps(hot) + "\n"),
                     (g.inputs + "/picks.json", sipb.py_dumps(picks) + "\n"),
                     (g.inputs + "/corrections.json", "{}\n"),
                     (g.inputs + "/bar_sources.json", sipb.py_dumps(sources) + "\n"),
                     (g.inputs + "/bar_naive.json", sipb.py_dumps(naive) + "\n"),
                     (g.inputs + "/bars.jsonl", text),
                     (g.inputs + "/bar_errors.json", sipb.py_dumps(errors, 1) + "\n"),
                     (g.inputs + "/needs_profile.json", "[]\n"))
    if err:
        g.error = err
        return g
    s["stamp"] = c.stamp
    s["phase"] = c.phase
    g.ok = True
    return g


def pool(o, bars, r):
    """the bar pool: the lists' intraday requests (the plan's pool stage), their bars appended to bars.jsonl"""
    req = []
    ro = RunOptions(inputs=r.inputs, data_root=o.dir + "/pool", archive=False, now_utc=o.clock.now, pool_requests=req)
    pr = run_plan(ro)
    if pr.rc != 0:
        r.error = "the pool stage failed: " + pr.error
        return False
    # the hourly volume picks' 5 minute bars (the inputs' hv_picks.json)
    hv = _read_json(r.inputs + "/hv_picks.json")
    if isinstance(hv, dict) and isinstance(hv.get("picks"), list):
        have = set(req)
        for p in hv["picks"]:
            t = sval(p, "symbol") if isinstance(p, dict) else ""
            if t and t not in have:
                have.add(t)
                req.append(t)
    r.pool = list(req)
    r.summary["pool_requested"] = len(req)
    if not req:
        return True
    st = o.settings
    period, interval = sval(st, "intraday_period", "5d"), sval(st, "intraday_interval", "5m")
    q = BarsQuery(symbols=req, timeframe="5Min", frame=MINUTE, lo=240, hi=1200, now=o.clock.now)
    q.start = _start(period, o.clock.now, 7 * 86400)
    br = bars(q)
    lines = json_io.read_text(r.inputs + "/bars.jsonl") or ""
    srcs = _read_json(r.inputs + "/bar_sources.json")
    if not isinstance(srcs, dict):
        srcs = {}
    more, ylines, ykeys, answered = [], [], [], 0
    for sym in req:
        bl = br.bars.get(sym)
        if not bl:
            continue
        yahoo = _is_yahoo(bl)
        dst = ylines if yahoo else more
        for b in bl:
            dst.append(bar_line(b, sym, period, interval, True, yahoo) + "\n")
        key = sym + "|" + period + "|" + interval
        if yahoo:
            ykeys.append(key)
        elif key not in srcs:
            srcs[key] = "alpaca_sip"
        answered += 1
    for k in ykeys:
        if k not in srcs:
            srcs[k] = "yahoo"
    r.summary["pool_answered"] = answered
    err = _first_err((r.inputs + "/bars.jsonl", lines + "".join(more + ylines)),
                     (r.inputs + "/bar_sources.json", sipb.py_dumps(srcs) + "\n"))
    if err:
        r.error = err
        return False
    return True

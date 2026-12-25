# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""watch: the news watch list builder (the engine's news_watch.h, CHANGELOG A111, A236). The per-symbol and batch news
sources ask about these symbols, best tier first.

Written to <data root>/news/watch_input.json ({"schema": "news_watch_input/1", "updated", "root", "symbols": {SYM:
{"tier", "sources"}}, "counts", "sources_used", "skipped"}) by `news check` each run and `news watch`; a poll whose file
is missing or older than WATCH_MAX_AGE_SEC builds it first.

The groups (a symbol keeps its best tier and every group that named it), read from the output root:
  0 trader          today's trade ledgers: trading/<api>/<mode>/<day>[_short].jsonl and cores/<core>/trading/...
  0 1-min movers    today's fires of the 1-minute trigger (news/hot/pm_triggers.jsonl) and news/hot/runners.json
  1 SIP lists       screeners/sip/reports/sip_daytrade_top10_{pre,regular,post}.csv, sip_daytrade_top10.csv, and the
                    own day list of each enabled SIP core (cores/<osa_core>/screeners/sip/reports/...)
  2 SIP movers      sip_movers_{pre,regular,post}.csv, the first 25 of each
  3 TAM/FAM         screeners/<tam|fam>/reports/<m>_summary.json top10, <m>_plans.json active, and
                    profiles/<user>/watchlists/*.txt
  4 SIP candidates  sip_candidates.csv
  5 named by feeds  symbols the market wide sources named in the last named_keep_hours, newest first, at most
                    max_named not already in a group above
A236: a list file written more than max_trading_days trading days before now is skipped, and so is a required one
that is missing; each skip is in "skipped" and raised once a day as a warn alert."""
import json
import os
import re

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.news.alert import raise_alert
from osa.data.news.item import et_day, from_line, strip, upper
from osa.data.news.source import MARKET_WIDE

WATCH_MAX_AGE_SEC = 600   # a poll rebuilds a watch_input.json older than this (news check runs each minute)
_SYM = re.compile(r"[A-Z][A-Z0-9.\-]{0,9}\Z")
_SPLIT = re.compile(r"[\s,]+")


class WatchSettings:
    def __init__(self):
        self.named_keep_hours = 24
        self.max_named = 400
        self.movers_per_file = 25
        self.max_trading_days = 2   # A236


def _ok(raw):
    s = upper(strip(raw))
    return s if s and _SYM.match(s) else ""


def _csv_rows(text):
    rows, row, cell = [], [], []
    q = any_ = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        any_ = True
        if q:
            if c == '"' and i + 1 < n and text[i + 1] == '"':
                i += 1
                cell.append(text[i])
            elif c == '"':
                q = False
            else:
                cell.append(c)
        elif c == '"':
            q = True
        elif c == ",":
            row.append("".join(cell))
            cell = []
        elif c in "\r\n":
            if c == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 1
            row.append("".join(cell))
            rows.append(row)
            row, cell = [], []
            any_ = False
        else:
            cell.append(c)
        i += 1
    if any_:
        row.append("".join(cell))
        rows.append(row)
    return rows


def _csv_tickers(path, limit=0):
    text = json_io.read_text(path)
    out = []
    if text is None:
        return out
    rows = _csv_rows(text)
    if not rows:
        return out
    col = alt = -1
    for c, h in enumerate(rows[0]):
        if h == "Ticker":
            col = c
        if h == "Symbol":
            alt = c
    for r in rows[1:]:
        t = r[col] if 0 <= col < len(r) else ""
        if not t and 0 <= alt < len(r):
            t = r[alt]
        s = _ok(t)
        if s:
            out.append(s)
    return out[:limit] if limit else out


def _dir_names(d):
    try:
        return sorted(n for n in os.listdir(d) if n and n[0] != ".")
    except OSError:
        return []


def _add_unique(v, s):
    if s and s not in v:
        v.append(s)


def watch_trading_days(frm, to):
    """A236: the trading days after `frm` up to and including `to` (0 when to <= frm)"""
    n = 0
    a, b = cal.days_from_civil(frm), cal.days_from_civil(to)
    z = a + 1
    while z <= b and n <= 1000:
        if cal.is_trading_day(cal.civil_from_days(z)):
            n += 1
        z += 1
    return n


class _Guard:
    def __init__(self, root, now, max_days):
        self.root, self.now, self.max_days = root, now, max_days
        self.skipped, self.used = [], []

    def ok(self, rel, required):
        try:
            mtime = int(os.stat(self.root + "/" + rel).st_mtime)
        except OSError:
            if required:
                self.skipped.append({"source": rel, "why": "missing"})
            return False
        frm, to = cal.to_et(mtime).date, cal.to_et(self.now).date
        age = watch_trading_days(frm, to)
        if age > self.max_days:
            self.skipped.append({"source": rel, "why": "stale", "modified": cal.iso(frm), "trading_days": age})
            return False
        self.used.append(rel)
        return True

    def csv(self, rel, required, limit=0):
        return _csv_tickers(self.root + "/" + rel, limit) if self.ok(rel, required) else []


def _enabled_sip_osa_cores(prod_data):
    """(the osa_core of each enabled osa_prod SIP core, known: some core.json exists)"""
    from osa.settings.settings import is_hold_model, load_core_config
    out, known = set(), False
    for n in _dir_names(prod_data + "/cores"):
        p = prod_data + "/cores/" + n + "/core.json"
        if not os.path.isfile(p):
            continue
        known = True
        j, _ = json_io.read_json(p)
        if j is None:
            continue
        cfg, errs = load_core_config(j)
        if cfg is None or errs or not cfg.enabled or is_hold_model(cfg.model) or not cfg.osa_core:
            continue
        out.add(cfg.osa_core)
    return out, known


def _ledger_dir(trading, day, out):
    for api in _dir_names(trading):
        for mode in _dir_names(trading + "/" + api):
            for suffix in (".jsonl", "_short.jsonl"):
                text = json_io.read_text(trading + "/" + api + "/" + mode + "/" + day + suffix) or ""
                for line in text.split("\n"):
                    if '"ticker"' not in line:
                        continue
                    try:
                        j = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(j, dict):
                        continue
                    t = j.get("ticker") if "ticker" in j else None
                    if "ticker" not in j and isinstance(j.get("intent"), dict) and "ticker" in j["intent"]:
                        t = j["intent"]["ticker"]
                    if isinstance(t, str):
                        _add_unique(out, _ok(t))


def _ledger_tickers(root, day):
    out = []
    _ledger_dir(root + "/trading", day, out)
    for core in _dir_names(root + "/cores"):
        _ledger_dir(root + "/cores/" + core + "/trading", day, out)
    return out


def _mover_tickers(root, day, g):
    from osa.data.news.hot import fired_from
    out = []
    for k in fired_from(root + "/news/hot/pm_triggers.jsonl", day):   # today's lines only
        _add_unique(out, _ok(k))
    if g.ok("news/hot/runners.json", False):
        r, _ = json_io.read_json(root + "/news/hot/runners.json")
        if isinstance(r, dict) and isinstance(r.get("runners"), list):
            for x in r["runners"]:
                if isinstance(x, dict) and isinstance(x.get("Ticker"), str):
                    _add_unique(out, _ok(x["Ticker"]))
    return out


def _watchlist_file(path):
    out = []
    for line in (json_io.read_text(path) or "").split("\n"):
        line = line.split("#", 1)[0]
        for w in _SPLIT.split(line):
            _add_unique(out, _ok(w))
    return out


def _hold_tickers(root, g):
    out = []
    for m in ("tam", "fam"):
        rel = "screeners/" + m + "/reports/"
        reports = root + "/" + rel
        if g.ok(rel + m + "_summary.json", True):
            doc, _ = json_io.read_json(reports + m + "_summary.json")
            if isinstance(doc, dict) and isinstance(doc.get("top10"), list):
                for t in doc["top10"]:
                    if isinstance(t, str):
                        _add_unique(out, _ok(t))
        if g.ok(rel + m + "_plans.json", True):
            doc, _ = json_io.read_json(reports + m + "_plans.json")
            if isinstance(doc, dict) and "active" in doc:
                act = doc["active"]
                if isinstance(act, dict):
                    for k in act:
                        _add_unique(out, _ok(k))
                elif isinstance(act, list):
                    for t in act:
                        if isinstance(t, str):
                            _add_unique(out, _ok(t))
    for p in _dir_names(root + "/profiles"):
        for f in _dir_names(root + "/profiles/" + p + "/watchlists"):
            if len(f) > 4 and f.endswith(".txt"):
                for s in _watchlist_file(root + "/profiles/" + p + "/watchlists/" + f):
                    _add_unique(out, s)
    return out


def _named_tickers(prod_data, now, since):
    """the symbols the market wide sources named since `since`, newest first"""
    from osa.data.news.sources import make_source, source_names
    wide = set()
    for n in source_names():
        src = make_source(n)
        if src is not None and src.kind() == MARKET_WIDE:
            wide.add(n)
    when = {}
    for day in sorted({et_day(since), et_day(now)}):
        for line in (json_io.read_text(prod_data + "/news/items/" + day + ".jsonl") or "").split("\n"):
            a = line.find('"api":"')
            if a < 0:
                continue
            b = line.find('"', a + 7)
            if b < 0 or line[a + 7:b] not in wide:
                continue
            it = from_line(line)
            if it is None or it.time < since:
                continue
            t = max(it.time, it.fetched)
            for s in it.symbols:
                x = _ok(s)
                if x and t > when.get(x, 0):
                    when[x] = t
    v = sorted(((t, s) for s, t in sorted(when.items())), key=lambda p: -p[0])
    return [s for _, s in v]


def build_watch(out_root, prod_data, now, s=None):
    """the watch list at now: {"schema", "updated", "root", "symbols", "counts", "sources_used", "skipped"}"""
    s = s or WatchSettings()
    day = et_day(now)
    sip = "screeners/sip/reports/"
    g = _Guard(out_root, now, s.max_trading_days)
    groups = [(0, "trader", _ledger_tickers(out_root, day)), (0, "1-min movers", _mover_tickers(out_root, day, g))]
    lists, movers = [], []
    for f in ("sip_daytrade_top10_pre.csv", "sip_daytrade_top10_regular.csv", "sip_daytrade_top10_post.csv",
              "sip_daytrade_top10.csv"):
        for t in g.csv(sip + f, True):
            _add_unique(lists, t)
    enabled, known = _enabled_sip_osa_cores(prod_data)
    core_names = sorted(enabled) if known else _dir_names(out_root + "/cores")
    for core in core_names:
        for t in g.csv("cores/" + core + "/" + sip + "sip_daytrade_top10.csv", known):
            _add_unique(lists, t)
    groups.append((1, "SIP lists", lists))
    for f in ("sip_movers_pre.csv", "sip_movers_regular.csv", "sip_movers_post.csv"):
        for t in g.csv(sip + f, True, max(0, s.movers_per_file)):
            _add_unique(movers, t)
    groups.append((2, "SIP movers", movers))
    groups.append((3, "TAM/FAM", _hold_tickers(out_root, g)))
    groups.append((4, "SIP candidates", g.csv(sip + "sip_candidates.csv", True)))
    syms, counts = {}, {}

    def add(tier, name, sym):
        rec = syms.setdefault(sym, {"tier": tier, "sources": []})
        rec["tier"] = min(rec["tier"], tier)
        if name not in rec["sources"]:
            rec["sources"].append(name)
    for tier, name, v in groups:
        counts[name] = len(v)
        for sym in v:
            add(tier, name, sym)
    named = 0
    for sym in _named_tickers(prod_data, now, now - s.named_keep_hours * 3600):
        if sym in syms:
            add(5, "named by feeds", sym)
            continue
        if named >= s.max_named:
            continue
        named += 1
        add(5, "named by feeds", sym)
    counts["named by feeds"] = named
    return {"schema": "news_watch_input/1", "updated": float(now), "root": out_root, "symbols": syms, "counts": counts,
            "sources_used": g.used, "skipped": g.skipped}


def watch_input_path(prod_data):
    return prod_data + "/news/watch_input.json"


def raise_watch_alerts(prod_data, doc, now):
    """A236: one warn alert per skipped source of a built list, once per key and day; the count written"""
    n = 0
    if not isinstance(doc, dict) or not isinstance(doc.get("skipped"), list):
        return 0
    day = et_day(now)
    for k in doc["skipped"]:
        src, why = k.get("source", ""), k.get("why", "")
        if not src:
            continue
        stale = why == "stale"
        if stale:
            text = ("news watch list: " + src + " last written " + k.get("modified", "?") + ", " +
                    str(k.get("trading_days", 0)) + " trading days ago (more than " +
                    str(WatchSettings().max_trading_days) + "): skipped")
        else:
            text = "news watch list: " + src + " is missing: skipped"
        key = ("watch_source_stale:" if stale else "watch_source_missing:") + src + ":" + day
        if raise_alert(prod_data, now, key, "warn", text, 1):
            n += 1
    return n


def write_watch_input(out_root, prod_data, now):
    """build and write watch_input.json (its skipped sources alerted): (ok, why, symbols)"""
    doc = build_watch(out_root, prod_data, now)
    raise_watch_alerts(prod_data, doc, now)
    ok, why = json_io.atomic_write(watch_input_path(prod_data),
                                   json.dumps(doc, separators=(",", ":"), ensure_ascii=True) + "\n")
    return ok, why, len(doc["symbols"])


def ensure_watch_input(out_root, prod_data, now, max_age_sec=WATCH_MAX_AGE_SEC):
    """the watch file a poll reads: watch_input.json, built first when it is missing or older than max_age_sec"""
    path = watch_input_path(prod_data)
    try:
        fresh = now - int(os.stat(path).st_mtime) < max_age_sec
    except OSError:
        fresh = False
    if not fresh:
        write_watch_input(out_root, prod_data, now)
    return path

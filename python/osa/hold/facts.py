# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""What the hold AI is told about each stock besides the prices of its own book (CHANGELOG A462), the engine's
hold/hold_facts.cpp: the plan book's own words (name, reasons, rating, notes, warnings), the next earnings date and
sector, the short interest, how the price moved, and the stock's news. Files only: no fetch and no AI call. Anything
not known is left out.
  <reports>/<m>_plans.json, <reports>/<m>_candidates.csv   the plan run's files (plans.py)
  <osa data>/market/inputs/inputs.json                      the profile table (sector, industry, short interest)
  <data>/news/items/<US Eastern day>.jsonl                  the news service's day files
The AI's decision is recorded in the morning step, so a rebuild never reads these files again."""
import json
import os
import re

from osa.calendar import market as cal
from osa.core.json_io import read_json
from osa.core.types import _llround
from osa.store.options_lean import short_interest_of

HOLD_NEWS_DAYS = 5          # today and the 4 calendar days before it
HOLD_NEWS_PER_TICKER = 5    # the newest ones

_NULL = object()   # an entry made and given nothing (nlohmann's `out[s]` on a new key): written as null


def _cells(line):
    """One CSV line's cells ("" quoting; the plan run writes no line break inside a cell)."""
    out = [""]
    q = False
    i = 0
    while i < len(line):
        c = line[i]
        if q and c == '"' and i + 1 < len(line) and line[i + 1] == '"':
            i += 1
            out[-1] += line[i]
        elif c == '"':
            q = not q
        elif c == "," and not q:
            out.append("")
        elif c != "\r":
            out[-1] += c
        i += 1
    return out


def _copy_text(src, key, to, as_):
    v = src.get(key) if isinstance(src, dict) else None
    if isinstance(v, str) and v:
        to[as_] = v


def _r2(x):
    return _llround(x * 100.0) / 100.0


def _names_one(line, want):
    """The item's symbols without parsing the whole line (most lines are about other stocks)."""
    a = line.find('"symbols":[')
    if a < 0:
        return '"symbols"' in line   # another spacing: parsed
    e = line.find("]", a)
    p = a + 11
    while e >= 0 and p < e:
        q1 = line.find('"', p)
        if q1 < 0 or q1 >= e:
            break
        q2 = line.find('"', q1 + 1)
        if q2 < 0:
            break
        if line[q1 + 1:q2] in want:
            return True
        p = q2 + 1
    return False


def _entry(out, s):
    if out.get(s, _NULL) is _NULL or out[s] is None:
        out[s] = {}
    return out[s]


def hold_file_facts(osa_data, reports_dir, model, symbols):
    """{symbol: {"name", "sector", "industry", "next_earnings", "short_interest", "plan": {"rating", "reasons", "notes",
    "warnings", "fundamentals"}}} for the symbols any file knows. model "tam" | "fam"."""
    out = {}
    book, _ = read_json(os.path.join(reports_dir, model + "_plans.json"))
    if isinstance(book, dict) and isinstance(book.get("active"), dict):
        for p in book["active"].values():
            if not isinstance(p, dict) or not isinstance(p.get("product"), str) or p["product"] not in symbols:
                continue
            f = _entry(out, p["product"])
            _copy_text(p, "name", f, "name")
            plan = {}
            _copy_text(p, "rating", plan, "rating")
            _copy_text(p, "reasons", plan, "reasons")
            if isinstance(p.get("notes"), list) and p["notes"]:
                plan["notes"] = p["notes"]
            if isinstance(p.get("warnings"), dict):
                for k, w in p["warnings"].items():
                    if not isinstance(w, dict):
                        continue
                    x = {}
                    for kk in ("level", "text", "since"):
                        _copy_text(w, kk, x, kk)
                    plan.setdefault("warnings", {})[k] = x
            meta = p.get("meta")
            if isinstance(meta, dict) and isinstance(meta.get("fund"), (int, float)) and not isinstance(meta["fund"], bool):
                plan["fundamentals"] = meta["fund"]
            f["plan"] = plan
    try:
        with open(os.path.join(reports_dir, model + "_candidates.csv"), encoding="utf-8", errors="replace") as fh:
            lines = fh.read().split("\n")
    except OSError:
        lines = []
    col = {}
    for line in lines:
        c = _cells(line)
        if not col:
            for i, name in enumerate(c):
                col[name] = i
            if "Ticker" not in col:
                break
            continue

        def at(k, c=c):
            i = col.get(k)
            return c[i] if i is not None and i < len(c) else ""
        s = at("Ticker")
        if s not in symbols:
            continue
        if s not in out:
            out[s] = None   # made, maybe given nothing
        for k, as_ in (("Name", "name"), ("Sector", "sector"), ("Next_Earnings", "next_earnings")):
            if at(k):
                _entry(out, s)[as_] = at(k)
    inputs, _ = read_json(os.path.join(osa_data, "market", "inputs", "inputs.json"))
    if isinstance(inputs, dict) and isinstance(inputs.get("symbols"), dict):
        for s in sorted(symbols):
            it = inputs["symbols"].get(s)
            if not isinstance(it, dict):
                continue
            f = out.get(s) or {}
            if "name" not in f:
                _copy_text(it, "longName", f, "name")
            if "sector" not in f:
                _copy_text(it, "sector", f, "sector")
            _copy_text(it, "industry", f, "industry")
            si = short_interest_of(inputs, s)
            if si is not None:
                f["short_interest"] = si
            if f:
                out[s] = f
            else:
                out.pop(s, None)
    return out


def _utc_text(i, k):
    """The store's UTC text as seconds, 0 when it is not one."""
    v = i.get(k)
    if not isinstance(v, str):
        return 0
    m = re.match(r"\s*([+-]?\d+)-([+-]?\d+)-([+-]?\d+)T([+-]?\d+):([+-]?\d+):([+-]?\d+)", v)
    if not m:
        return 0
    y, mo, d, h, mi, s = (int(x) for x in m.groups())
    return cal.days_from_civil(cal.Date(y, mo, d)) * 86400 + h * 3600 + mi * 60 + s


def hold_news(prod_data, symbols, day, now):
    """{symbol: [{"time" (US Eastern), "title", "publisher", "kind", "tags", "rating", "tickers" (how many stocks the
    item names)}]}, newest first, only what was published and fetched by `now`."""
    found = {}
    z = cal.days_from_civil(day)
    for back in range(HOLD_NEWS_DAYS if prod_data else 0):
        path = os.path.join(prod_data, "news", "items", cal.iso(cal.civil_from_days(z - back)) + ".jsonl")
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().split("\n")
        except OSError:
            continue
        for line in lines:
            if not _names_one(line, symbols):
                continue
            try:
                i = json.loads(line)   # a torn last line is not JSON yet
            except ValueError:
                continue
            if not isinstance(i, dict) or not isinstance(i.get("symbols"), list) or not isinstance(i.get("title"), str):
                continue
            t = _utc_text(i, "time")
            if t <= 0 or t > now or _utc_text(i, "fetched") > now:
                continue
            x = {"time": cal.et_iso(t), "title": i["title"], "tickers": len(i["symbols"])}
            for k in ("publisher", "kind", "rating"):
                _copy_text(i, k, x, k)
            if isinstance(i.get("tags"), list) and i["tags"]:
                x["tags"] = i["tags"]
            for s in i["symbols"]:
                if isinstance(s, str) and s in symbols:
                    found.setdefault(s, []).append((t, x))
    out = {}
    for s in sorted(found):
        a = sorted(found[s], key=lambda p: -p[0])   # stable: newest first
        out[s] = [x for _, x in a[:HOLD_NEWS_PER_TICKER]]
    return out


def hold_price_facts(bar, day, last):
    """{"change_1d_pct", "change_5d_pct", "change_20d_pct" (the last price against the close that many trading days
    ago), "avg_volume_20d", "volume_ratio" (the last finished day's volume against that average)}; None with no bars.
    bar(day) -> Bar or None."""
    past = []   # the finished days before `day`, newest first
    z = cal.days_from_civil(day)
    n = z - 1
    while n > z - 45 and len(past) < 21:
        d = cal.civil_from_days(n)
        if cal.is_trading_day(d):
            b = bar(d)
            if b is not None and b.c > 0:
                past.append(b)
        n -= 1
    if not past:
        return None
    if last <= 0:
        last = past[0].c
    out = {}
    for days, key in ((1, "change_1d_pct"), (5, "change_5d_pct"), (20, "change_20d_pct")):
        if len(past) >= days:
            out[key] = _r2((float(last) / float(past[days - 1].c) - 1.0) * 100.0)
    if len(past) >= 21:   # the 20 days before the last finished one
        total = sum(float(past[i].v) for i in range(1, 21))
        if total > 0:
            out["avg_volume_20d"] = _llround(total / 20.0)
            out["volume_ratio"] = _r2(float(past[0].v) * 20.0 / total)
    return out

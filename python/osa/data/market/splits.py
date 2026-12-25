# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""`osa_services market splits` (A433): the stock splits around now of the stocks the TAM / FAM models and the cores
follow, written to <output root>/market/splits.json (schema splits/1, osa.core.splits), with the cash dividends of the
same answers (A439). Source: Alpaca corporate actions, up to 100 symbols a request, through the fetcher it is given (a
recorded folder, or the twin's own feed behind its gates). The hold books and the plan runs read the file."""
import json
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.splits import dividend_json, load_dividends, load_splits, parse_dividends, parse_splits, split_json, \
    splits_path

from . import sources


class SplitsReport:
    def __init__(self):
        self.ok = False
        self.symbols = self.requests = self.splits = self.dividends = 0
        self.kept = 0   # known splits of stocks not asked for this time
        self.file = ""
        self.error = ""


def _day_offset(now, days):
    return cal.iso(cal.civil_from_days(cal.days_from_civil(cal.to_et(now).date) + days))


def _loads(body):
    try:
        return json.loads(body)
    except (ValueError, TypeError):
        return None


def _renamed(d, kinds, names):
    """the rows of the answer's kinds asked for, under our names (Alpaca's BRK.B is BRK-B here)"""
    out = []
    ca = d.get("corporate_actions") if isinstance(d, dict) else None
    if not isinstance(ca, dict):
        return out
    for k in kinds:
        rows = ca.get(k)
        if not isinstance(rows, list):
            continue
        for x in rows:
            if isinstance(x, dict) and isinstance(x.get("symbol"), str):
                for theirs, ours in names:
                    if theirs == x["symbol"]:
                        y = dict(x)
                        y["symbol"] = ours
                        out.append(y)
    return out


def parse_splits_answer(body, names, out):
    """(ok, next_token, why): the forward and reverse splits of one answer appended to out"""
    d = _loads(body)
    if not isinstance(d, dict) or not isinstance(d.get("corporate_actions"), dict):
        return False, "", "corporate actions: not the answer's form"
    out.extend(parse_splits(_renamed(d, ("forward_splits", "reverse_splits"), names)))
    t = d.get("next_page_token")
    return True, t if isinstance(t, str) else "", ""


def dividends_of_answer(body, names):
    """the cash dividends of one answer, under the names asked for (A439)"""
    return parse_dividends(_renamed(_loads(body), ("cash_dividends",), names))


def held_symbols(prod_root):
    """the symbols of the stocks the cores hold: $OSA_PUBLIC_DATA/var/hold/hold_symbols*.json and
    var/cores/day_symbols*.json"""
    out = set()
    for sub in ("var/hold", "var/cores"):
        d = os.path.join(prod_root, sub)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if not (n.startswith("hold_symbols") or n.startswith("day_symbols")) or not n.endswith(".json"):
                continue
            j, _ = json_io.read_json(os.path.join(d, n))
            if isinstance(j, dict) and isinstance(j.get("symbols"), list):
                out.update(s for s in j["symbols"] if isinstance(s, str))
    return sorted(out)


def splits_cycle(f, out, symbols, now, days_back=30, days_ahead=7):
    """days_back .. days_ahead around now's US Eastern day (a split is announced days before its ex date; one read
    late is still applied). Any failed request: the previous file is kept whole and the run is a failure."""
    r = SplitsReport()
    r.file = splits_path(out)
    frm, to = _day_offset(now, -days_back), _day_offset(now, days_ahead)
    names, asked = [], set()   # (Alpaca's name, ours); an index or a foreign listing has none
    for s in symbols:
        q = sources.corporate_actions_request(s, frm, to, "")
        if not q.url or s in asked:
            continue
        asked.add(s)
        names.append((q.params[0][1], s))
    r.symbols = len(names)
    if not names:
        r.error = "no symbols"
        return r
    got, paid = [], []
    for i in range(0, len(names), 100):
        part = names[i:i + 100]
        lst = ",".join(n[0] for n in part)
        token = ""
        all_quality = True   # Alpaca leaves a split it has not processed yet out unless asked for "all"
        page = 0
        while page < 20:
            q = sources.corporate_actions_request(part[0][1], frm, to, token)
            q.params[0] = (q.params[0][0], lst)
            q.params = [(k, v + ",cash_dividend" if k == "types" else v) for k, v in q.params]
            if all_quality:
                q.params.append(("data_quality", "all"))
            q.symbols = [n[1] for n in part]
            a = f.get(q)
            r.requests += 1
            if a.status == 400 and all_quality and page == 0:   # the parameter refused: the plain form
                all_quality = False
                continue
            if a.status != 200:
                r.error = "HTTP %d" % a.status + (" " + a.error if a.error else "")
                return r
            ok, token, why = parse_splits_answer(a.body, part, got)
            if not ok:
                r.error = why
                return r
            paid.extend(dividend_json(x) for x in dividends_of_answer(a.body, part))
            if not token:
                break
            if page == 19:
                r.error = "more than 20 pages"
                return r
            page += 1
    known, _ = load_splits(r.file)
    for s in known or []:   # a stock that left the lists keeps its split while it is in the window
        if s.symbol not in asked and s.ex_date >= frm:
            got.append(s)
            r.kept += 1
    for x in load_dividends(r.file) or []:
        if x.symbol not in asked and x.ex_date >= frm:
            paid.append(dividend_json(x))
    divs = parse_dividends(paid)
    r.dividends = len(divs)
    allsp = parse_splits([split_json(s) for s in got])   # sorted, one a symbol and day
    r.splits = len(allsp)
    doc = {"schema": "splits/1", "updated": cal.et_iso(now), "from": frm, "to": to, "symbols": r.symbols,
           "splits": [split_json(s) for s in allsp], "dividends": [dividend_json(x) for x in divs]}
    # osa::J (sorted keys), dump(1)
    r.ok, r.error = json_io.atomic_write(r.file, json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    return r

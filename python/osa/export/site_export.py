# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""site_export: `osa export site`, the trader cores' results for the website's /stocks page. It writes ONE file,
$OSA_PUBLIC_DATA/website/staging/ocacore/osa_cores.json, in the schema the site reads ("ocacore-site/1"). It only reads
the twin's own files and writes only that file (atomic); the upload is not part of the twin.

What it publishes:
  sip_rules  "SIP Rule Based Trader": the registry's production core (cores/registry.json "production")
  tam_rules, fam_rules  "TAM / FAM Rule Based Trader" (A208): the production core's hold books, the hold cores named
             <model>_<production> (tam_public, fam_public), under the production core's code name; virtual only
  sip_ai     "SIP AI Trader": the site config's "ai_core", only when "show_ai" is true
  tam_ai, fam_ai  "TAM / FAM AI Trader" (A223): the hold_ai cores tam_ai / fam_ai under the AI core's code name
Each only under its code name from the site config, $OSA_PUBLIC_DATA/etc/ocacore_site.json:
  {"show_ai": true, "ai_core": "ai_trader", "code_names": {"public": "phobos", "ai_trader": "deimos"}}
Fail closed: a core with no valid code name is left out (never shown under its real name); no site config, or a bad
one, writes nothing. An AI core is never published as the rule based trader, a rules core never as the AI trader.
No AI model or vendor name and no owner or core name reaches the file: trade reasons that name one are replaced, and
a last check over every string of the finished file refuses to write it if any is left. (The list of AI names is
kept here as SHA-256 hashes, so this source names none.)

Only real recorded days are published: a day folder whose journal.jsonl or decisions.jsonl holds a record with an
"origin" (a replay) is never read, with a note. A SIP day ends flat, so a day's equity is the starting cash plus the
realized P&L to that day (A132: with the positions it carried out at the carry's price). Today is not a day point.
With cores/<name>/etc/cash_flows.json (A288, A442) the starting cash is that day's; P&L, peak and drawdown leave the
deposits out, "deposits" lists them and score.return_pct is the return. Stock data (tickers, company names) is not
our traders' text (A220); a reason quoting a prompt, a preset or a core.json is replaced, a setting's name becomes
"its limit" (A425).

The production trader page (build_trader_page) is the website's /stocks/sip/trader.php include, built from the
registry production core's journals, written to <output root>/screeners/sip/trader/sip_trader.inc.html."""
import hashlib
import json
import math
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import cdiv, cround
from osa.core.output_root import read_output_root
from osa.core.types import dollars, px
from osa.settings.cash_flows import read_cash_flows, starting_cash_on
from osa.export.trader_page_script import TRADER_DAYS_SCRIPT, TRADER_TABLE_SCRIPT
from osa.settings.settings import is_sip_rules_model, load_core_file, run_mode_name

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _iv(r, k):
    v = r.get(k, 0)
    return v if _is_int(v) else 0


def _sv(r, k):
    v = r.get(k, "")
    return v if isinstance(v, str) else ""


def lower(s):
    return "".join(c.lower() if c.isascii() else c for c in s)


# ---------------- the site config ----------------

class SiteConfig:
    def __init__(self):
        self.show_ai = True
        self.ai_core = ""
        self.code_names = {}
        self.private_words = []


def load_site_config(j):
    """(SiteConfig, []) or (None, errors). Unknown keys and wrong kinds are refused."""
    errors = []
    if not isinstance(j, dict):
        return None, ["the site config must be a JSON object"]
    c = SiteConfig()
    for k in j:
        if k not in ("description", "show_ai", "ai_core", "code_names", "private_words"):
            errors.append("unknown key: " + k)
    if "description" in j and not isinstance(j["description"], str):
        errors.append("description must be text")
    if "show_ai" in j:
        if isinstance(j["show_ai"], bool):
            c.show_ai = j["show_ai"]
        else:
            errors.append("show_ai must be true or false")
    if "ai_core" in j:
        if isinstance(j["ai_core"], str):
            c.ai_core = j["ai_core"]
        else:
            errors.append("ai_core must be text")
    if "code_names" in j:
        if not isinstance(j["code_names"], dict):
            errors.append("code_names must be an object {core: code name}")
        else:
            for k in sorted(j["code_names"]):
                v = j["code_names"][k]
                if isinstance(v, str):
                    c.code_names[k] = v
                else:
                    errors.append("code_names." + k + " must be text")
    if "private_words" in j:
        if not isinstance(j["private_words"], list):
            errors.append("private_words must be a list of words")
        else:
            for w in j["private_words"]:
                if isinstance(w, str) and w:
                    c.private_words.append(w)
                else:
                    errors.append("private_words: every entry must be a word")
    if errors:
        return None, errors
    return c, []


# ---------------- the name guard ----------------

# The AI model and vendor names never published (the same list as the stock project's exporter and the site's
# scrubber), as SHA-256 of each lower-case word, by length: matched anywhere in a lower-cased string.
_AI_WORD_HASHES = {
    4: {"3360ada3f393965cbab00e7a603b39b890543462a99bd623a236dc2e9d8e9e28",
        "e408ee3d83092ec7f7418c8430df349d62d43b57195888fb7609daf4ff22b368",
        "6a0adb4b6acf50826838f3853ddd0930d2048e7d8cea775d11fd7ee3c08362e3",
        "e12ce8285efc67c6d93d3a122e2589ed95089bcbb775ba5634d94e2b8385db07",
        "add92b9cde2bdbf3daaf65a0db79e9b1a7fa428b71b4d6ce38c742eb6dca0c1c"},
    5: {"5a5110ebe1544b31e6d4207a419bc1deb148735f89ae984ff0a2ab809b51f1df",
        "09cf980b5ff304ac11b7f6d2c5c263da2a867425798ef5cc5d2ebcf55c4fcd23",
        "fc5a1047f5919892fcdf8aa79ea5d6bb6531b5c176939ef0110906cb225941c1"},
    6: {"c857d09db23e6822e3600bc06ad8d58f92ed62bc8efd81c753f77048662cb97d",
        "5d72436256ada53828b51895a94bb8489e9f1ac4fe937a8024ef1594e7045ff6",
        "7d3194f79e645c42e4396dda38be04766810ec6a00d00aced3ffc2a0a1f1a9ef",
        "c9ad8f2cc1294afa0ef22fc2c019ff7243cdd272b2147ddca3f34c5036b05768"},
    7: {"60965168ce762e949600281ba6d01fee136e5b6e8257b1f216f9025ed324474c",
        "920510199770f4d65cb8aaa2cd12bdb2b8c37f5b3907c50a734a0e3409da2823"},
    8: {"ea198c98bbb82c6d3163194fac6132c3f41a95e1be9235cab986980f5ba04253",
        "6f7ac1823da81d2e52d1a1549ee69c85bbf8bb56d06682849e7c09da2785ce3b"},
    9: {"c70eca6b0f88f44d81a41311647e50fda1ac454ec04ffd442b0eb4743a993131",
        "bbf9aece05291ea4b6d21476d559652ba11f99303435ec6a63629ac30f6439fa"},
}


def has_ai_word(low):
    """low (lower case) holds an AI model or vendor name anywhere."""
    b = low.encode("utf-8", "surrogateescape")
    for n, hashes in _AI_WORD_HASHES.items():
        for i in range(0, len(b) - n + 1):
            if hashlib.sha256(b[i:i + n]).hexdigest() in hashes:
                return True
    return False


def _word_char(ch):
    return (ch.isascii() and ch.isalnum()) or ch == "_"


def _has_word(low, w):
    """low holds w as a whole word ("public" is in "the public core", not in "public_names")."""
    if not w:
        return False
    i = low.find(w)
    while i >= 0:
        a = i == 0 or not _word_char(low[i - 1])
        b = i + len(w) >= len(low) or not _word_char(low[i + len(w)])
        if a and b:
            return True
        i = low.find(w, i + 1)
    return False


def _private_hit(low, names):
    return any(_has_word(low, n) for n in sorted(names))


def valid_code_name(v, private_names):
    """A code name the site accepts: 1-24 letters, digits, spaces, "_" or "-", starting with a letter or digit, and not
    an AI word or a private name. "" when not valid."""
    if not v or len(v) > 24 or not (v[0].isascii() and v[0].isalnum()):
        return ""
    for ch in v:
        if not (ch.isascii() and ch.isalnum()) and ch not in " _-":
            return ""
    low = lower(v)
    if has_ai_word(low) or low in private_names:
        return ""
    return v


# ---------------- A220: stock data is not our traders' text ----------------

def ticker_like(s):
    """A ticker as the guard accepts one: 1-10 upper-case letters, digits, ".", "-", "/" or "^"."""
    if not s or len(s) > 10:
        return False
    return all(("A" <= ch <= "Z") or ("0" <= ch <= "9") or ch in ".-/^" for ch in s)


def _upper(s):
    return "".join(c.upper() if c.isascii() else c for c in s)


def _add_name(to, name):
    """a company name worth matching: 3 or more characters, not "nan" (the screens' empty cell)"""
    n = lower(name.strip(" \t\r\n"))
    if len(n) >= 3 and n not in ("nan", "none"):
        to.add(n)


def _read_sec_titles(path, out):
    """one SEC company_tickers.json: an object of rows or an array of rows {cik_str, ticker, title}"""
    j, _ = json_io.read_json(path)
    rows = list(j[k] for k in sorted(j)) if isinstance(j, dict) else j if isinstance(j, list) else []
    for r in rows:
        if not isinstance(r, dict) or not isinstance(r.get("ticker"), str) or not isinstance(r.get("title"), str):
            continue
        t = _upper(r["ticker"].strip(" \t\r\n"))
        if t:
            _add_name(out.setdefault(t, set()), r["title"])


class CompanyNames:
    """A220: the company names of the stocks (lower-cased), so a stock's own name is never taken for one of our
    traders' names: the SEC ticker tables osa_prod keeps and, for a symbol asked, the FAM fundamentals cache. A missing
    file is no names (the guard then catches the word: fail closed)."""

    def __init__(self):
        self.by_symbol = {}
        self.fund_dir = ""
        self._cache = {}

    def of(self, symbol):
        s = _upper(symbol)
        if s in self._cache:
            return self._cache[s]
        v = set(self.by_symbol.get(s, ()))
        # the FAM fundamentals entry ('^' -> IDX_); only a ticker names a file
        if self.fund_dir and ticker_like(s) and "/" not in s:
            f = "IDX_" + s[1:] if s.startswith("^") else s
            e, _ = json_io.read_json(os.path.join(self.fund_dir, f + ".json"))
            if isinstance(e, dict) and isinstance(e.get("row"), dict) and isinstance(e["row"].get("Company"), str):
                _add_name(v, e["row"]["Company"])
        self._cache[s] = v
        return v


def load_company_names(prod_data):
    c = CompanyNames()
    if not prod_data:
        return c
    _read_sec_titles(os.path.join(prod_data, "news/sec/company_tickers.json"), c.by_symbol)
    _read_sec_titles(os.path.join(prod_data, "var/sec_edgar/company_tickers.json"), c.by_symbol)
    c.fund_dir = read_output_root(prod_data).root + "/var/osa_fam/fundamentals"
    return c


def without_company_names(low, names):
    """low (lower-cased text) less each whole, case-insensitive occurrence of one of names"""
    o = low
    for n in sorted(names, key=lambda x: -len(x)):   # the longest names first
        if not n:
            continue
        i = o.find(n)
        while i >= 0:
            a = i == 0 or not _word_char(o[i - 1]) or not _word_char(n[0])
            b = i + len(n) >= len(o) or not _word_char(o[i + len(n)]) or not _word_char(n[-1])
            if a and b:
                o = o[:i] + " " * len(n) + o[i + len(n):]
            i = o.find(n, i + 1)
    return o


class _Guard:
    def __init__(self, names, companies, hits):
        self.names, self.companies, self.hits = names, companies, hits

    def check(self, s, at, company=None):
        low = lower(s)
        if company is not None:
            low = without_company_names(low, company)
        if has_ai_word(low) or _private_hit(low, self.names):
            self.hits.append(at + ": " + s)


def _ticker_key(k):
    return k in ("symbol", "ticker")


def _scan_row(row, where, g):
    """a stock row (.cores[i].positions[j], .cores[i].trades[j]): its ticker and company fields are the stock's own
    data; its other text is checked less the row's own company names"""
    sym = ""
    for k in ("symbol", "ticker"):
        if not sym and isinstance(row.get(k), str) and ticker_like(row[k]):
            sym = row[k]
    co = g.companies.of(sym) if sym else set()
    for k in sorted(row):
        at = where + "." + k
        g.check(k, at + " (key)")
        x = row[k]
        if _ticker_key(k) and isinstance(x, str) and ticker_like(x):
            continue   # a ticker, not text
        if k in ("company", "company_name", "name") and isinstance(x, str):
            continue   # the stock's company
        if isinstance(x, str):
            g.check(x, at, co)
        else:
            _scan(x, at, g)


def _scan(v, where, g):
    if isinstance(v, str):
        g.check(v, where)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _scan(x, "%s[%d]" % (where, i), g)
    elif isinstance(v, dict):
        for k in sorted(v):
            at = where + "." + k
            g.check(k, at + " (key)")
            x = v[k]
            if _ticker_key(k) and isinstance(x, str) and ticker_like(x):
                continue   # a ticker, not text
            # the stock rows of a core: .cores[i].positions / .cores[i].trades
            core = where.startswith(".cores[") and where.find(".", 1) < 0 and where.endswith("]")
            if core and k in ("positions", "trades") and isinstance(x, list):
                for i, y in enumerate(x):
                    ai = "%s[%d]" % (at, i)
                    if isinstance(y, dict):
                        _scan_row(y, ai, g)
                    else:
                        _scan(y, ai, g)
                continue
            _scan(x, at, g)


def forbidden_text(doc, private_names, companies=None):
    """Every string of the file (keys and values) that holds an AI word or a private name as a whole word. Empty =
    clean. Stock data is not checked, our traders' text is (A220): "symbol" and "ticker" values that are ticker_like;
    in a stock row (.cores[i].positions[j], .cores[i].trades[j]) the "company", "company_name" and "name" values, and
    its other text less the exact company names of the row's own symbol; everything else whole."""
    hits = []
    _scan(doc, "", _Guard(set(private_names), companies or CompanyNames(), hits))
    return hits


# ---------------- reading a core's days ----------------

def r2(v):
    return cround(v * 100.0) / 100.0


def r1(v):
    return cround(v * 10.0) / 10.0


def rpx(v):
    """a price: 4 decimals under $10, else 2"""
    return cround(v * 10000.0) / 10000.0 if abs(v) < 10 else r2(v)


def _money(m):
    return r2(dollars(m))


class Trip:
    def __init__(self, symbol="", opened=""):
        self.symbol = symbol
        self.opened = opened
        self.closed = ""
        self.reason = ""
        self.exits = []
        self.in_qty = self.out_qty = 0
        self.in_val = self.out_val = self.pnl = 0
        self.risk = 0
        self.risk_known = True
        self.qty = 0
        self.cost = 0
        self.stop = 0
        self.mark = 0
        self.targets = []
        self.is_short = False   # A404: sold first (in: the sale), covered later (out)
        self.carried_out = False   # a carry_out record of the day has it (carried into the next session)
        self.carried = False    # A132: carried in from an earlier session (counted as an entry on its first day)


class DayRead:
    def __init__(self, date):
        self.date = date
        self.realized = 0
        self.closed = []
        self.open = []
        self.ai_cost = 0.0
        self.orders = 0
        self.last_time = ""
        self.working = []
        # A132: the positions the day carried out (journal carry_out, D47): their shares at the carry's last price
        # less their cost (the day's equity holds them, as the trader's summary.json "carried")
        self.carried_unrealized = 0
        self.carried_out = 0


def _exit_kind(purpose, tag, via=""):
    """via: A214, "quote_stop" / "quote_target" when the exit filled on the quote of a minute without a bar"""
    if via:
        return _exit_kind(purpose, tag) + " (on the quote)"
    if purpose == "stop":
        return "stop"
    if purpose == "target":
        if len(tag) == 2 and tag[0] == "t" and tag[1].isdigit():
            return "target " + tag[1]
        return "target"
    if purpose == "flatten":
        return "flatten"
    return "exit"


def _exits_text(v):
    u = []
    for k in v:
        if not u or u[-1] != k:
            u.append(k)
    return ", then ".join(u) if u else "exit"


def _records(path):
    return [r for r in json_io.read_jsonl(path)[0] if isinstance(r, dict)]


class Opened:
    """A404: a trip still open when a day ended: when it really opened and why. The next day's carry_in records have
    neither, so a reader of several days hands them on (frm: the day before's, to: this day's), by symbol."""

    def __init__(self, when="", reason=""):
        self.when, self.reason = when, reason


def _plan_levels(rec, t):
    """the stop and the targets a carried position's plan holds (a carry_in / carry_out record's "plan")"""
    pl = rec.get("plan") if isinstance(rec, dict) else None
    if not isinstance(pl, dict):
        return

    def level(k):
        return pl[k] if _is_int(pl.get(k)) else 0
    if t.stop <= 0:
        t.stop = level("stop")
    if not t.targets:
        for k in ("t1", "t2"):
            if level(k) > 0 and level(k) not in t.targets:
                t.targets.append(level(k))


def _key_of(sym, is_short):
    return sym + ("|short" if is_short else "|long")


def read_day(folder, date, ai, frm=None, to=None):
    d = DayRead(date)
    pos = {}       # symbol|side -> [qty, cost] (longs and shorts, as the Session keeps them)
    cur = {}       # symbol|side -> Trip
    orders = {}    # working orders by id
    risk_stop = {}
    carry_plan = {}       # a carried position's last carry record (its plan has the levels)
    carry_last = {}       # A132: a carried position's last price (carry_out's over carry_in's)
    carry_out_syms = set()
    for r in _records(folder + "/journal.jsonl"):
        t = _sv(r, "type")
        if isinstance(r.get("time"), str):
            d.last_time = r["time"]
        # A132: the day starts with the positions carried in from the last session (as Session.carry_in: the shares,
        # their cost and the round trip's realized P&L so far), so a sell of them is scored against the carried cost
        if t in ("carry_in", "carry_out"):
            sym = _sv(r, "symbol")
            q = r["qty"] if _is_int(r.get("qty")) else 0
            cost = r["cost"] if _is_int(r.get("cost")) else 0
            lastp = r["last"] if _is_int(r.get("last")) else 0
            if not sym or q <= 0 or cost <= 0:
                continue
            sh = r.get("side") == "short"
            key = _key_of(sym, sh)
            if lastp > 0 and (t == "carry_out" or key not in carry_out_syms):
                carry_last[key] = lastp
            carry_plan[key] = r
            if t == "carry_out":
                carry_out_syms.add(key)
                worth = lastp * q if lastp > 0 else cost
                d.carried_unrealized += cost - worth if sh else worth - cost
                d.carried_out += 1
                continue
            p = pos.setdefault(key, [0, 0])
            if p[0] == 0:
                tr = Trip(sym, _sv(r, "time"))
                tr.carried = True
                tr.is_short = sh
                cur[key] = tr
                if frm is not None and sym in frm:
                    tr.opened, tr.reason = frm[sym].when, frm[sym].reason
                # the first entry's time, when the model's plan kept it (plan.memory.record.entered)
                pl = r.get("plan")
                mem = pl.get("memory") if isinstance(pl, dict) else None
                rec = mem.get("record") if isinstance(mem, dict) else None
                ent = rec.get("entered") if isinstance(rec, dict) else None
                if _is_int(ent) and ent > 0:
                    tr.opened = cal.et_iso(ent)
                if _is_int(r.get("realized")):
                    tr.pnl = r["realized"]
            tr = cur.setdefault(key, Trip())
            p[0] += q
            p[1] += cost
            tr.in_qty += q
            tr.in_val += cost
            pl = r.get("plan")
            risk = pl["risk"] if isinstance(pl, dict) and _is_int(pl.get("risk")) else 0
            if risk > 0:
                tr.risk += risk * q
            else:
                tr.risk_known = False
            continue
        if t == "order":
            d.orders += 1
            if r.get("side") in ("BUY", "SHORT") and _is_int(r.get("risk_stop")):
                risk_stop[_iv(r, "id")] = r["risk_stop"]
            orders[_iv(r, "id")] = r
        elif t == "cancel":
            orders.pop(_iv(r, "id"), None)
        elif t == "fill":
            oid = _iv(r, "id")
            if oid:
                orders.pop(oid, None)
            sym = _sv(r, "symbol")
            q = _iv(r, "qty")
            price = _iv(r, "price")
            when = _sv(r, "time")
            side = _sv(r, "side")
            is_short = side in ("SHORT", "COVER")
            key = _key_of(sym, is_short)
            p = pos.setdefault(key, [0, 0])
            if side in ("BUY", "SHORT"):
                if p[0] == 0:   # a new round trip
                    cur[key] = Trip(sym, when)
                    cur[key].is_short = is_short
                tr = cur.setdefault(key, Trip())
                p[0] += q
                p[1] += price * q
                tr.in_qty += q
                tr.in_val += price * q
                rs = risk_stop.get(oid)
                per_share = 0 if rs is None or rs <= 0 else (rs - price if is_short else price - rs)
                if per_share > 0:
                    tr.risk += per_share * q
                else:
                    tr.risk_known = False
                continue
            q = min(q, p[0])
            if q <= 0:
                continue
            basis = cdiv(p[1] * q, p[0])
            pnl = basis - price * q if is_short else price * q - basis
            p[0] -= q
            p[1] -= basis
            d.realized += pnl
            tr = cur.setdefault(key, Trip())
            tr.out_qty += q
            tr.out_val += price * q
            tr.pnl += pnl
            tr.exits.append(_exit_kind(_sv(r, "purpose"), _sv(r, "tag"), _sv(r, "exit_via")))
            if p[0] == 0:
                tr.closed = when
                d.closed.append(tr)
                del cur[key]
                p[1] = 0
    last = {}
    for r in _records(folder + "/inputs.jsonl"):
        t = _sv(r, "type")
        if t == "minute" and isinstance(r.get("bars"), list):
            for b in r["bars"]:
                if isinstance(b, list) and len(b) >= 6 and isinstance(b[0], str) and _is_int(b[5]):
                    last[b[0]] = b[5]
        elif t == "ai" and _is_num(r.get("cost_usd")):
            d.ai_cost += r["cost_usd"]
    decisions = _records(folder + "/decisions.jsonl") if ai else []

    def reason_for(tr):
        if tr.reason:
            return   # carried in with the reason of the day it was bought
        if not ai:
            tr.reason = "SIP plan entry"
            return
        for x in decisions:
            if (x.get("symbol") == tr.symbol and x.get("result") == "placed" and _sv(x, "time") <= tr.opened and
                    isinstance(x.get("reason"), str) and x["reason"]):
                tr.reason = x["reason"]
        if not tr.reason:
            tr.reason = "AI trade plan"
    for tr in d.closed:
        reason_for(tr)
    for k in sorted(orders):
        d.working.append(orders[k])
    for key in sorted(cur):
        tr = cur[key]
        q, cost = pos[key]
        tr.qty = q
        tr.cost = cost
        # A132: the day's carry_out price first (the book's last at the day's end), then the last bar seen, then
        # the carry_in price, then the cost
        if key in carry_last and key in carry_out_syms:
            tr.mark = carry_last[key]
        elif tr.symbol in last:
            tr.mark = last[tr.symbol]
        elif key in carry_last:
            tr.mark = carry_last[key]
        else:
            tr.mark = cdiv(cost, q) if q else 0
        for k in sorted(orders):
            r = orders[k]
            if r.get("symbol") != tr.symbol or r.get("side") != ("COVER" if tr.is_short else "SELL"):
                continue
            if r.get("purpose") == "stop":
                tr.stop = _iv(r, "stop")
            elif r.get("purpose") == "target":
                tr.targets.append(_iv(r, "limit"))
        # A405: a carried position whose exit orders are not in the journal (the day ended: they were cancelled)
        # keeps the levels its plan carries, never a stop of 0
        if key in carry_plan:
            _plan_levels(carry_plan[key], tr)
        tr.targets.sort()
        if tr.is_short:
            tr.targets.reverse()   # the nearest first
        reason_for(tr)
        tr.carried_out = key in carry_out_syms
        if to is not None:
            to[tr.symbol] = Opened(tr.opened, tr.reason)
        d.open.append(tr)
    return d


def day_origin(folder):
    """Only real recorded days are published (replay data was already published). A day folder whose journal.jsonl or
    decisions.jsonl holds any record with an "origin" (a replay; any other origin too, fail closed) is not a recorded
    day: its origin, else "" (a live day writes no origin)."""
    for f in ("journal.jsonl", "decisions.jsonl"):
        for r in json_io.read_jsonl(os.path.join(folder, f))[0]:
            if isinstance(r, dict) and "origin" in r:
                o = r["origin"] if isinstance(r["origin"], str) else json_io.dumps(r["origin"])
                return o or "unknown"
    return ""


def published_days(d, last, core, notes):
    """The dated folders with a journal (to last when set), oldest first; a replayed day is left out with a note."""
    dates = []
    try:
        names = os.listdir(d)
    except OSError:
        names = []
    for n in names:
        p = os.path.join(d, n)
        if (not os.path.isdir(p) or len(n) != 10 or cal.parse_date(n) is None or (last and n > last) or
                not os.path.exists(os.path.join(p, "journal.jsonl"))):
            continue
        o = day_origin(p)
        if o:
            if notes is not None:
                notes.append(core + " " + n + ": " + o + ' records (origin "' + o +
                             '"), not a recorded day: never published (left out)')
            continue
        dates.append(n)
    return sorted(dates)


# ---- A425: the prompts, the presets and the settings are private (the old OSA's rule for the public file) ----

def _words_of(s):
    w, cur = [], ""
    for ch in s:
        if ch.isascii() and ch.isalnum():
            cur += ch.lower()
        elif cur:
            w.append(cur)
            cur = ""
    if cur:
        w.append(cur)
    return w


class PrivateText:
    """A public trade reason that repeats RUN words in a row of a prompt, a preset or a core.json is replaced whole;
    the name of a setting (a core.json key with an underscore) becomes "its limit"."""
    RUN = 8

    def __init__(self):
        self.runs = set()
        self.keys = set()

    def add_text(self, text):
        w = _words_of(text)
        for i in range(0, len(w) - self.RUN + 1):
            self.runs.add(" ".join(w[i:i + self.RUN]) + " ")

    def add_json(self, j):
        if isinstance(j, list):
            for x in j:
                self.add_json(x)
        if isinstance(j, str):
            self.add_text(j)
        if not isinstance(j, dict):
            return
        for k in sorted(j):
            if "_" in k:
                self.keys.add(lower(k))   # a plain word like "stop" is no secret
            self.add_json(j[k])

    def quoted(self, s):
        w = _words_of(s)
        return any(" ".join(w[i:i + self.RUN]) + " " in self.runs for i in range(0, len(w) - self.RUN + 1))

    def without_keys(self, s):
        o = []
        i = 0
        while i < len(s):
            e = i
            while e < len(s) and _word_char(s[e]):
                e += 1
            if e == i:
                o.append(s[i])
                i += 1
            else:
                w = s[i:e]
                o.append("its limit" if lower(w) in self.keys else w)
                i = e
        return "".join(o)


def _files(d):
    try:
        return sorted(e.path for e in os.scandir(d))
    except OSError:
        return []


def load_private_text(prod_data, prompts):
    """the prompts' folder, every core.json under prod_data/cores, the presets of prod_data/etc/core_presets"""
    p = PrivateText()
    for f in _files(prompts):
        if os.path.isfile(f):
            t = json_io.read_text(f)
            if t is not None:
                p.add_text(t)
    for d in _files(os.path.join(prod_data, "cores")):
        if os.path.isdir(d):
            j, _ = json_io.read_json(os.path.join(d, "core.json"))
            if j is not None:
                p.add_json(j)
    for f in _files(os.path.join(prod_data, "etc/core_presets")):
        if f.endswith(".json"):
            j, _ = json_io.read_json(f)
            if j is not None:
                p.add_json(j)
    return p


def _public_reason(raw, ai, names, company=(), priv=None):
    """a trade's reason, safe for the public file: one that names an AI model or a private name (or quotes a prompt,
    A425) is replaced; A220: the exact company names of the trade's own stock are not read as names"""
    low = without_company_names(lower(raw), set(company))
    if has_ai_word(low) or _private_hit(low, names) or (priv is not None and priv.quoted(raw)):
        return "AI trade plan" if ai else "Rule based entry"
    s = priv.without_keys(raw) if priv is not None else raw
    o = "".join(" " if ch in "\n\r\t" else ch for ch in s)
    b = o.encode("utf-8", "surrogateescape")
    if len(b) > 300:
        cut = 297
        while cut > 0 and (b[cut] & 0xC0) == 0x80:
            cut -= 1
        o = b[:cut].decode("utf-8", "surrogateescape") + "..."
    return o


class _Published:
    def __init__(self, key, label, link, description, kind, name):
        self.key, self.label, self.link, self.description, self.kind, self.name = key, label, link, description, kind, name
        self.code = ""


def _manager_fresh(prod_data, now, file="var/manager_status.json"):
    """file: var/manager_status.json (the rules or the all manager) or, A210, var/manager_ai_status.json"""
    status, _ = json_io.read_json(os.path.join(prod_data, file))
    if not isinstance(status, dict) or not isinstance(status.get("time"), str):
        return False, None
    t = cal.parse_time(status["time"])
    if t is None:
        return False, status
    return (t <= now + 60 and now - t <= 600), status


def _core_json(prod_data, p, cfg, now, running, names, notes, companies=None, priv=None):
    ai = p.kind == "ai"
    companies = companies or CompanyNames()
    today = cal.iso(cal.to_et(now).date)
    d = os.path.join(prod_data, "cores", p.name)
    dates = published_days(d, today, p.name, notes)
    # A442: a deposit is no profit. cash_flows.json (A288) says what the account held on each day; everything measured
    # (each day's P&L, today's, the peak and the drawdown) is measured on the P&L, which a deposit does not move
    flows, fwhy = read_cash_flows(prod_data, p.name)
    if fwhy:
        notes.append(p.name + ": cash_flows.json not used: " + fwhy)

    def start_on(day):
        return px(starting_cash_on(flows, day, cfg.trade.virtual_cash))
    start = start_on(today)
    realized = unrealized = 0
    growth = [1.0]   # the return with the deposits left out: each day's P&L over what the account held that day
    ai_cost = 0.0
    days, trades, positions = [], [], []
    closed, pnl_points = [], []   # the P&L since the start at each day's close, and now
    entries = 0
    last_carried = 0   # A132: the last past day's carried-out positions
    have_today = False
    prev_pnl = 0       # A406: the P&L at the last close
    held = []          # what is held now: today's open trips, or before today's session the last day's carried ones
    opened = {}

    def grow(before, base):
        if base > 0:
            growth[0] *= 1 + float(before) / float(base)
    for date in dates:
        folder = os.path.join(d, date)
        nxt = {}
        dr = read_day(folder, date, ai, opened, nxt)
        opened = nxt
        realized += dr.realized
        ai_cost += dr.ai_cost
        entries += sum(1 for t in dr.closed + dr.open if not t.carried)   # A132: an entry on its first day only
        closed += dr.closed
        s, _ = json_io.read_json(folder + "/summary.json")
        if isinstance(s, dict) and _is_num(s.get("realized")) and px(s["realized"]) != dr.realized:
            notes.append(p.name + " " + date + ": summary.json realized " + json.dumps(s["realized"]) +
                         " differs from the journal's " + json.dumps(dollars(dr.realized)) + " (the journal is used)")
        if date == today:
            have_today = True
            held = list(dr.open)
        else:
            # A132: the positions a past day carried out count in its equity at the carry's last price; shares held
            # otherwise are left out
            if len(dr.open) > dr.carried_out:
                notes.append(p.name + " " + date + ": shares still held in the journal of a past day (left out)")
            pnl = realized + dr.carried_unrealized
            eq = start_on(date) + pnl
            last_carried = dr.carried_unrealized
            held = [t for t in dr.open if not t.is_short or t.carried_out] if dr.carried_out > 0 else []
            pnl_points.append(pnl)
            days.append({"date": date, "equity": _money(eq), "pnl": _money(pnl - prev_pnl),
                         "realized": _money(dr.realized), "trades": len(dr.closed)})
            grow(pnl - prev_pnl, start_on(date) + prev_pnl)
            prev_pnl = pnl
    for t in held:
        value = t.mark * t.qty
        u = t.cost - value if t.is_short else value - t.cost
        unrealized += u
        pj = {"symbol": t.symbol, "side": "short" if t.is_short else "long", "qty": t.qty,
              "entry": rpx(dollars(cdiv(t.cost, t.qty) if t.qty else 0)), "mark": rpx(dollars(t.mark)),
              "targets": [rpx(dollars(x)) for x in t.targets], "unrealized": _money(u),
              "unrealized_pct": r2(100.0 * u / t.cost) if t.cost > 0 else 0.0, "opened": t.opened}
        if t.stop > 0:
            pj["stop"] = rpx(dollars(t.stop))   # no stop known: no stop shown (0 reads as a price)
        positions.append(pj)
    closed.sort(key=lambda t: t.closed)   # stable
    # A133: a win above $0, a loss below, a $0.00 trade neither
    wins = sum(1 for t in closed if t.pnl > 0)
    losses = sum(1 for t in closed if t.pnl < 0)
    for t in closed[-50:]:
        entry = dollars(t.in_val) / t.in_qty if t.in_qty else 0.0
        exitp = dollars(t.out_val) / t.out_qty if t.out_qty else 0.0
        trades.append({"symbol": t.symbol, "side": "short" if t.is_short else "long", "qty": t.in_qty,
                       "entry": rpx(entry), "exit": rpx(exitp), "opened": t.opened, "closed": t.closed,
                       "pnl": _money(t.pnl),
                       "pnl_pct": r2(100.0 * dollars(t.pnl) / (entry * t.out_qty)) if entry > 0 else 0.0,
                       "reason": _public_reason(t.reason, ai, names, companies.of(t.symbol), priv),
                       "exit_reason": _exits_text(t.exits)})
    # before today's session starts the last day's carried positions are still held at the carry's price
    if not have_today and unrealized != last_carried:
        notes.append(p.name + ": the carried positions are worth " + json.dumps(_money(unrealized)) +
                     " open, their carry records say " + json.dumps(_money(last_carried)))
    pnl_now = realized + unrealized
    equity = start + pnl_now
    if have_today:
        grow(pnl_now - prev_pnl, start + prev_pnl)
    peak, dd = 0, 0   # the largest drop from a peak, over the start, each day's close and now
    pnl_points.append(pnl_now)
    for e in pnl_points:
        peak = max(peak, e)
        dd = max(dd, peak - e)
    closes = wins + losses
    score = {"equity": _money(equity), "pnl": _money(equity - start), "realized": _money(realized),
             "unrealized": _money(unrealized), "today_pnl": _money(pnl_now - prev_pnl if have_today else 0),
             "win_rate": r1(100.0 * wins / closes) if closes else None, "wins": wins, "losses": losses,
             "closes": closes, "entries": entries, "max_drawdown": _money(dd), "fees": 0}
    if flows.present:
        score["return_pct"] = r2(100 * (growth[0] - 1))
    if ai:
        score["ai_cost"] = r2(ai_cost)
        score["net_after_ai"] = r2(dollars(equity - start) - ai_cost)
    out = {"key": p.key, "label": p.label, "code_name": p.code, "model": "SIP", "kind": p.kind,
           "mode": run_mode_name(cfg.run_mode), "status": "active" if cfg.enabled else "stopped", "running": running,
           "description": p.description, "currency": "USD",
           "starting_cash": _money(px(flows.starting_cash)) if flows.present else _money(start),
           "started": dates[0] + "T04:00:00" if dates else "", "link": p.link, "score": score, "days": days,
           "positions": positions, "trades": trades}
    if flows.present and flows.flows:   # the money put in since (its note is not published)
        out["deposits"] = [{"date": f.day, "amount": f.amount} for f in flows.flows if f.day <= today]
    return out


# ---------------- a TAM / FAM hold core (A208) ----------------

def _clip_text(s, n):
    s = "".join(" " if ch in "\n\r\t" else ch for ch in s).strip(" ")
    b = s.encode("utf-8", "surrogateescape")
    if len(b) <= n:
        return s
    cut = n - 3
    while cut > 0 and (b[cut] & 0xC0) == 0x80:
        cut -= 1   # not inside a UTF-8 character
    return b[:cut].decode("utf-8", "surrogateescape") + "..."


def hold_exit_reason(why):
    """old_osa's hold_exit_reason on a osa_prod hold close reason: stop, target N, target, time exit, manual, else the
    model's own words (at most 80 characters)"""
    w = why
    pre = "the model ended the plan: "
    if w.startswith(pre):
        w = w[len(pre):]
    low = lower(w)
    if low.startswith("time stop") or "max hold" in low or "expired" in low:
        return "time exit"
    if "stop" in low:
        return "stop"
    if "target 2" in low or "target2" in low:
        return "target 2"
    if "target 1" in low or "target1" in low:
        return "target 1"
    if "target" in low:
        return "target"
    if "manual" in low:
        return "manual"
    return _clip_text(w, 80) if w else "exit"


def hold_core_for(production, model):
    """A208: the hold core published as the production core's TAM / FAM trader: "<model>_<production>"."""
    return model + "_" + production if production else ""


def _hold_core_json(prod_data, p, model, cfg, now, running, notes):
    """One hold row from cores/<name>/hold/ (book.json, journal.jsonl): old_osa's tam_rules / fam_rules row. None
    (with a note) when the core has no good book yet."""
    from osa.hold.book import HoldBook
    folder = os.path.join(prod_data, "cores", p.name, "hold")
    bj, why = json_io.read_json(folder + "/book.json")
    if bj is None:
        notes.append(p.key + ": core " + p.name + " has no hold book yet (left out)")
        return None
    book = HoldBook(cfg.hold)
    ok, why = book.from_json(bj)
    if not ok:
        notes.append(p.key + ": core " + p.name + " hold book refused: " + why + " (left out)")
        return None
    o = day_origin(folder)
    if o:
        notes.append(p.key + ": core " + p.name + " hold records with origin \"" + o + "\": never published (left out)")
        return None
    st = book.state()
    today = cal.iso(cal.to_et(now).date)
    fills = {}        # plan id -> [first_buy, last_sell, bought, sold]
    day_points = {}
    started = ""
    for r in _records(folder + "/journal.jsonl"):
        typ, t = _sv(r, "type"), _sv(r, "time")
        if not started and len(t) >= 19:
            started = t[:19]
        if typ == "fill":
            f = fills.setdefault(_sv(r, "plan_id"), ["", "", 0, 0])
            q = int(r["qty"]) if _is_num(r.get("qty")) else 0
            if r.get("side") in ("BUY", "SHORT"):
                if not f[0]:
                    f[0] = t[:19]
                f[2] += q
            else:
                f[1] = t[:19]
                f[3] += q
        elif typ == "equity":
            dd = _sv(r, "day")
            if len(dd) != 10 or cal.parse_date(dd) is None or dd >= today:
                continue   # today: the site adds score.equity

            def num(k):
                return r2(float(r[k])) if _is_num(r.get(k)) else 0.0
            day_points[dd] = {"date": dd, "equity": num("equity"), "realized": num("realized"),
                              "unrealized": num("unrealized")}

    def day_time(x):
        return x + "T00:00:00" if len(x) == 10 else x   # the old OSA's et_iso
    start = px(book.settings().virtual_cash)
    positions = []
    held_cost = held_value = 0
    open_n = 0
    for pid in sorted(st.positions):
        h = st.positions[pid]
        if h.shares <= 0:
            continue
        open_n += 1
        mk = book.mark_of(h.plan.symbol)
        value = h.value_at(mk) if mk > 0 else h.cost
        un = value - h.cost
        held_cost += h.cost
        held_value += value
        tg = sorted(x.price for x in h.plan.targets if x.price > 0)[:5]
        pj = {"symbol": h.plan.symbol, "side": "short" if h.is_short() else "long", "qty": h.shares,
              "entry": rpx(dollars(h.avg())), "mark": rpx(dollars(mk if mk > 0 else h.avg())), "unrealized": _money(un),
              "unrealized_pct": r2(100.0 * un / h.cost) if h.cost > 0 else 0.0}
        if h.stop > 0:
            pj["stop"] = rpx(dollars(h.stop))
        pj["targets"] = [rpx(dollars(x)) for x in tg]
        f = fills.get(pid)
        opened = f[0] if f and f[0] else day_time(h.entered) if h.entered else day_time(h.adopted)
        if opened:
            pj["opened"] = opened
        positions.append(pj)
    closed = []   # the closed holds that bought shares, oldest first, the last 50
    for c in st.closed:
        if c.invested <= 0:
            continue
        f = fills.get(c.plan_id)
        in_q = c.bought if c.bought > 0 else (f[2] if f else 0)
        out_q = f[3] if f and f[3] > 0 else in_q
        entry = dollars(c.invested) / in_q if in_q > 0 else 0.0
        exitp = dollars(c.invested - c.realized if c.is_short else c.invested + c.realized) / out_q if out_q > 0 else 0.0
        opened = f[0] if f and f[0] else day_time(c.entered or c.adopted)
        closed_at = f[1] if f and f[1] else day_time(c.closed)
        row = {"symbol": c.symbol, "side": "short" if c.is_short else "long", "qty": in_q, "entry": rpx(entry),
               "exit": rpx(exitp), "opened": opened, "closed": closed_at, "pnl": _money(c.realized),
               "pnl_pct": r2(100.0 * dollars(c.realized) / (entry * out_q)) if entry > 0 and out_q > 0 else 0.0,
               "exit_reason": hold_exit_reason(c.reason)}
        closed.append((row, closed_at, c.realized))
    closed.sort(key=lambda x: x[1])
    wins = sum(1 for c in closed if c[2] > 0)   # A133
    losses = sum(1 for c in closed if c[2] < 0)
    trades = [c[0] for c in closed[-50:]]
    days = [day_points[k] for k in sorted(day_points)][-400:]
    equity = st.cash + held_value   # HoldBook.equity
    eq = _money(equity)
    prev = days[-1]["equity"] if days else _money(start)
    peak, dd = _money(start), 0.0
    for x in days:
        peak = max(peak, x["equity"])
        dd = max(dd, peak - x["equity"])
    peak = max(peak, eq)
    dd = max(dd, peak - eq)
    closes = wins + losses
    score = {"equity": eq, "pnl": _money(equity - start), "realized": _money(book.realized()),
             "unrealized": _money(held_value - held_cost), "today_pnl": r2(eq - prev),
             "win_rate": r1(100.0 * wins / closes) if closes else None, "wins": wins, "losses": losses,
             "closes": closes, "entries": open_n + len(closed), "max_drawdown": r2(dd), "fees": 0}
    if not started:
        started = days[0]["date"] + "T09:30:00" if days else ""
    return {"key": p.key, "label": p.label, "code_name": p.code, "model": model, "kind": p.kind,
            "mode": run_mode_name(cfg.run_mode), "status": "active" if cfg.enabled else "stopped", "running": running,
            "description": p.description, "currency": "USD", "starting_cash": _money(start), "started": started,
            "link": p.link, "score": score, "days": days, "positions": positions, "trades": trades}


def _utc_iso(t):
    day = t // 86400
    s = t - day * 86400
    return "%sT%02d:%02d:%02dZ" % (cal.iso(cal.civil_from_days(day)), s // 3600, (s // 60) % 60, s % 60)


class SiteExport:
    def __init__(self):
        self.ok = False
        self.doc = None
        self.notes = []
        self.error = ""


def _private_names(prod_data, sc):
    """The names never published: generic words, the config's private words, every core folder, the production
    core."""
    names = {"personal"}
    names.update(lower(w) for w in sc.private_words)
    try:
        for n in os.listdir(os.path.join(prod_data, "cores")):
            if os.path.isdir(os.path.join(prod_data, "cores", n)):
                names.add(lower(n))
    except OSError:
        pass
    reg, _ = json_io.read_json(os.path.join(prod_data, "cores/registry.json"))
    production = reg["production"] if isinstance(reg, dict) and isinstance(reg.get("production"), str) else ""
    if production:
        names.add(lower(production))
    return names, production


def build_site_export(prod_data, now):
    """The export from a data folder at now (reads only)."""
    out = SiteExport()
    cfg_path = os.path.join(prod_data, "etc/ocacore_site.json")
    sj, _ = json_io.read_json(cfg_path)
    if sj is None:
        out.error = "no site config (" + cfg_path + "): nothing is published"
        return out
    sc, errs = load_site_config(sj)
    if sc is None:
        out.error = "site config refused:" + "".join(" " + e + ";" for e in errs)
        return out
    names, production = _private_names(prod_data, sc)
    # the site's own row keys are not private names (A223: the AI hold cores' folders tam_ai / fam_ai are also the
    # keys of their rows)
    for k in ("sip_rules", "tam_rules", "fam_rules", "sip_ai", "tam_ai", "fam_ai"):
        names.discard(k)
    # A220: the stocks' own company names; A425: the prompts, presets and settings
    companies = load_company_names(prod_data)
    priv = load_private_text(prod_data, os.environ.get("OSA_PUBLIC_PROMPTS") or
                             os.path.join(_REPO, "osa_prod", "cpp", "prompts"))
    if not priv.runs:
        out.notes.append("no prompt file read: a reason that quotes one would not be seen")
    fresh, status = _manager_fresh(prod_data, now)
    ai_fresh, ai_status = _manager_fresh(prod_data, now, "var/manager_ai_status.json")   # A210: each file its own age

    def in_status(ok, st, key, name):
        return bool(ok) and isinstance(st, dict) and isinstance(st.get(key), dict) and name in st[key]
    out.doc = {"schema": "ocacore-site/1", "project": "osa", "generated_utc": _utc_iso(now), "generated_epoch": now,
               "public_names": True, "show_ai": sc.show_ai, "cores": []}

    def add(p, want_rules):
        if not p.name:
            out.notes.append(p.key + ": no core named (left out)")
            return
        cfg, e = load_core_file(os.path.join(prod_data, "cores", p.name, "core.json"))
        if cfg is None:
            out.notes.append(p.key + ": core " + p.name + " has no good core.json (left out)")
            return
        if is_sip_rules_model(cfg.model) != want_rules:
            out.notes.append(p.key + ": core " + p.name + (
                " is an AI core: never published as the rule based trader" if want_rules
                else " is a rules core: never published as the AI trader"))
            return
        p.code = valid_code_name(sc.code_names.get(p.name, ""), names)
        if not p.code:
            out.notes.append(p.key + ": core " + p.name + " has no valid code name (left out, never shown under its name)")
            return
        running = cfg.enabled and (in_status(fresh, status, "cores", p.name) or
                                   in_status(ai_fresh, ai_status, "cores", p.name))
        out.doc["cores"].append(_core_json(prod_data, p, cfg, now, bool(running), names, out.notes, companies, priv))
    add(_Published("sip_rules", "SIP Rule Based Trader", "/stocks/sip/trader.php",
                   "Fixed rules, no AI: trades the SIP day trade top 10 on a virtual account with an entry, a stop and "
                   "targets on every trade, flat by the end of the day.", "rules", production), True)

    def hold_cfg(p):
        cfg, _ = load_core_file(os.path.join(prod_data, "cores", p.name, "core.json"))
        if cfg is None:
            out.notes.append(p.key + ": core " + p.name + " has no good core.json (left out)")
        return cfg

    # A208: the production core's TAM / FAM hold books: the hold core named <model>_<production>, under the
    # production core's code name
    def add_hold(p, model, want):
        base = p.name
        p.name = hold_core_for(production, model.lower())
        if not p.name:
            out.notes.append(p.key + ": no production core (left out)")
            return
        cfg = hold_cfg(p)
        if cfg is None:
            return
        if cfg.model != want:
            out.notes.append(p.key + ": core " + p.name + " is not a " + want + " core (left out)")
            return
        if run_mode_name(cfg.run_mode) != "virtual":   # the old OSA: the hold traders trade virtual only
            out.notes.append(p.key + ": core " + p.name + " is not virtual (left out)")
            return
        p.code = valid_code_name(sc.code_names.get(base, ""), names)
        if not p.code:
            out.notes.append(p.key + ": core " + base + " has no valid code name (left out, never shown under its name)")
            return
        running = bool(cfg.enabled and in_status(fresh, status, "hold", p.name))
        row = _hold_core_json(prod_data, p, model, cfg, now, running, out.notes)
        if row is not None:
            out.doc["cores"].append(row)
    pc, _ = load_core_file(os.path.join(prod_data, "cores", production, "core.json")) if production else (None, [])
    if pc is None or not is_sip_rules_model(pc.model):
        out.notes.append("tam_rules, fam_rules: the production core is not a good rules core (left out)")
    else:
        add_hold(_Published("tam_rules", "TAM Rule Based Trader", "/stocks/tam/",
                            "Fixed rules, no AI: holds stocks from the TAM swing top 10 for days to weeks, with an entry, "
                            "average-down levels, sell points and a stop. Virtual account.", "rules", production),
                 "TAM", "tam_rules")
        add_hold(_Published("fam_rules", "FAM Rule Based Trader", "/stocks/fam/",
                            "Fixed rules, no AI: holds stocks from the FAM long-hold top 10 for weeks to months, with an "
                            "entry, average-down levels, sell points and a stop. Virtual account.", "rules", production),
                 "FAM", "fam_rules")
    if sc.show_ai:
        if sc.ai_core == production:
            out.notes.append("sip_ai: the AI core is the production core (left out)")
        else:
            add(_Published("sip_ai", "SIP AI Trader", "/stocks/",
                           "Fully AI, no fixed rules: plans its own day trades from the SIP stocks in play list, each "
                           "with an entry, a stop and targets. Virtual account.", "ai", sc.ai_core), False)

        # A223: the AI hold traders: the hold_ai cores tam_ai and fam_ai, virtual, on their own book, under the AI
        # core's code name. Fail closed as every row
        def add_ai_hold(p, model, book):
            if not sc.ai_core or sc.ai_core == production:
                out.notes.append(p.key + ": no AI core, or the AI core is the production core (left out)")
                return
            cfg = hold_cfg(p)
            if cfg is None:
                return
            if cfg.model != "hold_ai":
                out.notes.append(p.key + ": core " + p.name + " is not a hold_ai core (left out)")
                return
            if run_mode_name(cfg.run_mode) != "virtual":
                out.notes.append(p.key + ": core " + p.name + " is not virtual (left out)")
                return
            if (cfg.hold.book or "tam") != book:   # "" = hold_ai's own, tam
                out.notes.append(p.key + ": core " + p.name + " does not trade the " + book + " book (left out)")
                return
            p.code = valid_code_name(sc.code_names.get(sc.ai_core, ""), names)
            if not p.code:
                out.notes.append(p.key + ": the AI core has no valid code name (left out, never shown under its name)")
                return
            running = bool(cfg.enabled and (in_status(fresh, status, "hold", p.name) or
                                            in_status(ai_fresh, ai_status, "hold", p.name)))
            row = _hold_core_json(prod_data, p, model, cfg, now, running, out.notes)
            if row is not None:
                out.doc["cores"].append(row)
        add_ai_hold(_Published("tam_ai", "TAM AI Trader", "/stocks/tam/",
                               "Fully AI, no fixed rules: holds stocks from the TAM model for days to weeks, each with its "
                               "own entry, stop and targets. Virtual account.", "ai", "tam_ai"), "TAM", "tam")
        add_ai_hold(_Published("fam_ai", "FAM AI Trader", "/stocks/fam/",
                               "Fully AI, no fixed rules: holds stocks from the FAM model for weeks, each with its own "
                               "entry, stop and targets. Virtual account.", "ai", "fam_ai"), "FAM", "fam")
    hits = forbidden_text(out.doc, names, companies)
    if hits:
        out.error = "private text in the export, nothing written: " + hits[0]
        return out
    out.ok = True
    return out


def site_export_path(prod_data):
    return os.path.join(prod_data, "website/staging/ocacore/osa_cores.json")


def site_export_files():
    """The /stocks fragments the export writes under website/staging/ocacore/ (today: osa_cores.json only)."""
    return ["osa_cores.json"]


def site_export_valid(doc):
    """(ok, why): a written osa_cores.json the site can read."""
    if not isinstance(doc, dict):
        return False, "not a JSON object"
    if doc.get("schema", "") != "ocacore-site/1":
        return False, "schema is not ocacore-site/1"
    if not _is_num(doc.get("generated_epoch")):
        return False, "no generated_epoch"
    if not isinstance(doc.get("cores"), list):
        return False, "no cores list"
    return True, ""


def site_config_copy_path(prod_data):
    return read_output_root(prod_data).root + "/etc/ocacore_site.json"


def copy_site_config(prod_data):
    """The config's own bytes at <output root>/etc/ocacore_site.json, only when it loads (the code names other tools
    read). Unchanged file: nothing written. (ok, why)."""
    src = os.path.join(prod_data, "etc/ocacore_site.json")
    text = json_io.read_text(src)
    j, why = json_io.read_json(src)
    if text is None or j is None:
        return False, why or "no site config " + src
    sc, errs = load_site_config(j)
    if sc is None:
        return False, "site config refused, not copied: " + (errs[0] if errs else "")
    dst = site_config_copy_path(prod_data)
    if json_io.read_text(dst) == text:
        return True, ""
    return json_io.atomic_write(dst, text)


def write_site_export(prod_data, now, kill=None):
    """Build and write (atomic): (ok, SiteExport, why). It first copies the site config and writes the production
    trader page. kill: the kill switch's state for the trader page's badge ("" clear, else why trading is stopped:
    the caller reads osa broker halt's switch, halt_on; None: not checked)."""
    copied, cwhy = copy_site_config(prod_data)
    out = build_site_export(prod_data, now)
    if not copied:
        out.notes.append("site config copy: " + cwhy)
    ok, page, pwhy = write_trader_page(prod_data, now, kill)
    if not ok:
        out.notes.append("trader page: " + pwhy)
    out.notes += ["trader page: " + n for n in page.notes]
    if not out.ok:
        return False, out, out.error
    ok, why = json_io.atomic_write(site_export_path(prod_data), json_io.dump1(out.doc) + "\n")
    return ok, out, why


# ---------------- the production trader page ----------------

NA = "&ndash;"


def esc(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
            .replace("'", "&#x27;"))


def fmtf(v, dec):
    return "%.*f" % (dec, v)


def commas(fixed):
    start = 1 if fixed[0] == "-" else 0
    dot = fixed.find(".")
    if dot < 0:
        dot = len(fixed)
    ip = fixed[start:dot]
    o = ""
    k = 0
    for i in range(len(ip) - 1, -1, -1):
        o = ip[i] + o
        k += 1
        if k % 3 == 0 and i > 0:
            o = "," + o
    return fixed[:start] + o + fixed[dot:]


def _money_t(v):
    return commas(fmtf(v, 2)) if _is_num(v) else NA


def _whole(v):
    return commas(fmtf(v, 0)) if _is_num(v) else NA


def _pct(x, d, plus):
    return ("+" if plus and x >= 0 else "") + fmtf(x * 100, d) + "%"


def _hpct(v, d=1, sign=False):
    if not _is_num(v):
        return NA
    t = _pct(v, d, sign)
    if sign and v != 0:
        return '<span class="' + ("osa-up" if v > 0 else "osa-down") + '">' + t + "</span>"
    return t


def _badge(text, cls):
    if not text:
        return ""
    return '<span class="osa-badge' + (" " + cls if cls else "") + '">' + esc(text) + "</span>"


def _text_of(v):
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    return json_io.dumps(v)


class Col:
    def __init__(self, key, label, type_):
        self.key, self.label, self.type = key, label, type_


def _numeric(t):
    return t in ("money", "pct", "spct", "int", "dec2")


def _cell(c, r):
    v = r.get(c.key)
    sv = (repr(float(v)) if _is_num(v) else "") if _numeric(c.type) else esc(_text_of(v))
    attr = ' data-v="' + sv + '"'
    if c.type == "ticker":
        return '<td class="osa-tick"' + attr + ">" + esc(_text_of(v)) + "</td>"
    if c.type == "badge":
        return "<td" + attr + ">" + _badge(_text_of(v), "") + "</td>"
    t = ""
    if c.type == "money":
        t = _money_t(v)
    elif c.type == "int":
        t = _whole(v)
    elif c.type == "pct":
        t = _hpct(v)
    elif c.type == "spct":
        t = _hpct(v, 1, True)
    elif c.type == "dec2":
        t = fmtf(v, 2) if _is_num(v) else NA
    if t:
        return '<td class="osa-num"' + attr + ">" + t + "</td>"
    text = _text_of(v)
    if c.type == "date":
        text = text[:16]
    return "<td" + attr + ">" + esc(text) + "</td>"


def _table(id_, cols, rows, sort_key, desc, search, empty, row_cls=None):
    head = ""
    for c in cols:
        head += ('<th data-k="' + esc(c.key) + '"' + (' class="osa-num"' if _numeric(c.type) else "") + ' aria-sort="' +
                 (("descending" if desc else "ascending") if c.key == sort_key else "none") +
                 '"><button type="button">' + esc(c.label) + "</button></th>")
    body = ""
    for i, r in enumerate(rows):
        rc = row_cls[i] if row_cls is not None and i < len(row_cls) else ""
        body += "<tr>" if not rc else '<tr class="' + esc(rc) + '">'
        for c in cols:
            body += _cell(c, r)
        body += "</tr>"
    if not rows:
        body = '<tr><td colspan="%d" class="osa-muted">%s</td></tr>' % (len(cols), esc(empty))
    tools = ""
    if search and rows:
        tools = ('<div class="osa-toolbar"><input type="search" data-osa-filter="' + esc(id_) +
                 '" placeholder="Search..." aria-label="Search the table"><span class="osa-muted" data-osa-count="' +
                 esc(id_) + '">%d tickers</span></div>' % len(rows))
    return (tools + '<div class="osa-table-wrap"><table class="osa-sum osa-sortable" id="' + esc(id_) +
            '"><thead><tr>' + head + "</tr></thead><tbody>" + body + "</tbody></table></div>")


TRADES = [Col("Day", "Day", "date"), Col("Ticker", "Ticker", "ticker"), Col("Session", "Session", "text"),
          Col("Entry", "Entry", "text"), Col("Exit_Mode", "Exit plan", "text"), Col("Result", "Result", "badge"),
          Col("Net", "Net $", "money"), Col("Net_Pct", "Net %", "spct"), Col("Shares", "Shares", "int"),
          Col("Cost", "Bought $", "money"), Col("Avg_Buy", "Avg buy", "dec2"), Col("Avg_Sell", "Avg sell", "dec2"),
          Col("Exits", "Exits", "text")]
DAYS = [Col("Day", "Day", "date"), Col("Trades", "Trades", "int"), Col("Wins", "Wins", "int"),
        Col("Win_Rate", "Win rate", "pct"), Col("Net", "Net $", "money"), Col("Goal", "Goal $", "money"),
        Col("Goal_Pct", "Of goal", "pct"), Col("Cumulative", "Cumulative $", "money"), Col("Orders", "Orders", "int"),
        Col("Note", "Note", "text")]
WEEKS = [Col("Week", "Week of", "date"), Col("Days", "Days", "int"), Col("Trades", "Trades", "int"),
         Col("Wins", "Wins", "int"), Col("Net", "Net $", "money"), Col("Goal", "Goal $", "money"),
         Col("Goal_Pct", "Of goal", "pct")]
OPEN = [Col("Ticker", "Ticker", "ticker"), Col("What", "Order", "text"), Col("Shares", "Shares", "int"),
        Col("Limit", "Limit", "dec2"), Col("Stop", "Stop", "dec2"), Col("Status", "Status", "text")]
HELD = [Col("Ticker", "Ticker", "ticker"), Col("Shares", "Shares", "int"), Col("Avg_Buy", "Avg buy", "dec2"),
        Col("Cost", "Cost $", "money"), Col("Stop", "Stop", "dec2")]
# the public copy: the trades table less shares, cost, prices, entry and exits
PUBLIC_TRADES = [c for c in TRADES if c.key not in ("Shares", "Cost", "Avg_Buy", "Avg_Sell", "Exits", "Entry")]


def session_of(et_time):
    m = int(et_time[11:13]) * 60 + int(et_time[14:16]) if len(et_time) >= 16 and et_time[11:13].isdigit() and \
        et_time[14:16].isdigit() else 0
    d = cal.parse_date(et_time[:10]) if len(et_time) >= 10 else None
    close = cal.close_minute(d) if d is not None else 960   # A492
    return "Pre-market" if m < 9 * 60 + 30 else ("Day" if m < close else "After hours")


def monday_of(day):
    d = cal.parse_date(day)
    if d is None:
        return day
    return cal.iso(cal.civil_from_days(cal.days_from_civil(d) - (cal.weekday(d) + 6) % 7))


def pnl_svg(days):
    if not days:
        return ""
    values = [0.0] + [d["Cumulative"] for d in days]
    labels = ["start"] + [d["Day"][5:] for d in days]
    w, h, left, right, top, bottom = 760.0, 220.0, 64.0, 12.0, 12.0, 28.0
    lo, hi = min(values), max(values)
    pad = max((hi - lo) * 0.1, 10.0)
    lo -= pad
    hi += pad

    def x(i):
        return left + (w - left - right) * float(i) / float(max(len(values) - 1, 1))

    def y(v):
        return top + (h - top - bottom) * (hi - v) / (hi - lo)
    line = dots = ticks = grid = ""
    for i, v in enumerate(values):
        line += (" " if i else "") + fmtf(x(i), 1) + "," + fmtf(y(v), 1)
        dots += '<circle class="osa-eq-dot" cx="' + fmtf(x(i), 1) + '" cy="' + fmtf(y(v), 1) + '" r="3"/>'
    step = max(1, len(labels) // 8)
    for i, lab in enumerate(labels):
        if i % step == 0 or i == len(labels) - 1:
            anchor = "start" if i == 0 else ("end" if i == len(labels) - 1 else "middle")
            ticks += ('<text class="osa-eq-label" x="' + fmtf(x(i), 1) + '" y="212" text-anchor="' + anchor + '">' +
                      esc(lab) + "</text>")
    for k in range(4):
        v = lo + (hi - lo) * k / 3
        grid += ('<line class="osa-eq-grid" x1="64" x2="748" y1="' + fmtf(y(v), 1) + '" y2="' + fmtf(y(v), 1) + '"/>'
                 '<text class="osa-eq-label" x="58" y="' + fmtf(y(v) + 4, 1) + '" text-anchor="end">' +
                 commas(fmtf(v, 0)) + "</text>")
    zero = '<line class="osa-eq-zero" x1="64" x2="748" y1="' + fmtf(y(0), 1) + '" y2="' + fmtf(y(0), 1) + '"/>'
    return ('<svg class="osa-eq" viewBox="0 0 760 220" role="img" aria-label="Cumulative net P&amp;L by day against '
            'the goal pace">' + grid + zero + '<polyline class="osa-eq-pnl" points="' + line + '"/>' + dots + ticks +
            "</svg>")


class TraderPageWindow:
    def __init__(self, days=60, shown=30):
        self.days, self.shown = days, shown


def load_trader_page_window(prod_data):
    """(window, why): $OSA_PUBLIC_DATA/etc/trader_page.json, optional: {"days": 60, "shown": 30}. days 1-400, shown
    1-days; missing = the defaults; refused (why set) = the defaults."""
    path = os.path.join(prod_data, "etc/trader_page.json")
    if not os.path.exists(path):
        return TraderPageWindow(), ""

    def refuse(m):
        return TraderPageWindow(), m + ": the defaults (60 / 30) are used"
    j, _ = json_io.read_json(path)
    if not isinstance(j, dict):
        return refuse("not a JSON object")
    t = TraderPageWindow()
    for k in j:
        if k not in ("days", "shown"):
            return refuse("unknown key " + k)
        if not _is_int(j[k]):
            return refuse(k + " is not a whole number")
        setattr(t, k, j[k])
    if t.days < 1 or t.days > 400:
        return refuse("days must be 1-400")
    if t.shown < 1 or t.shown > t.days:
        return refuse("shown must be 1-days")
    return t, ""


class TraderPageOptions:
    """kill (A134): the kill switch's state for the badge ("" clear; else on, the why is not shown); None: not
    checked."""

    def __init__(self, core="", public_copy=False, days=0, shown=0, kill=None):
        self.core, self.public_copy, self.days, self.shown, self.kill = core, public_copy, days, shown, kill


class TraderPage:
    def __init__(self):
        self.ok = False
        self.core = self.html = self.error = ""
        self.run_mode = ""   # the core's run mode (A449): the headline JSON says it
        self.days = self.trades = 0
        self.trade_rows = []
        self.day_rows = []
        self.closed = self.wins = 0
        self.net = 0.0
        self.generated = ""
        self.window_days = self.window_shown = 0
        self.notes = []


_WD = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


def build_trader_page(prod_data, now, o=None):
    o = o or TraderPageOptions()
    out = TraderPage()
    if o.core:
        out.core = o.core
    else:
        reg, _ = json_io.read_json(os.path.join(prod_data, "cores/registry.json"))
        if not isinstance(reg, dict) or not isinstance(reg.get("production"), str) or not reg["production"]:
            out.error = "no production core in cores/registry.json: no trader page"
            return out
        out.core = reg["production"]
    cfg, e = load_core_file(os.path.join(prod_data, "cores", out.core, "core.json"))
    if cfg is None:
        out.error = "the production core " + out.core + " has no good core.json: no trader page"
        return out
    win = TraderPageWindow()
    if o.days <= 0 or o.shown <= 0:
        win, wwhy = load_trader_page_window(prod_data)
        if wwhy:
            out.notes.append("etc/trader_page.json: " + wwhy)
    if o.days > 0:
        win.days = o.days
    if o.shown > 0:
        win.shown = o.shown
    win.shown = min(win.shown, win.days)
    out.window_days, out.window_shown = win.days, win.shown
    cdir = os.path.join(prod_data, "cores", out.core)
    dates = published_days(cdir, "", out.core, out.notes)
    trades, days, weeks, trade_r, week_last = [], [], [], [], []
    cum = 0.0
    last = DayRead("")
    opened = {}
    for date in dates:
        nxt = {}
        d = read_day(os.path.join(cdir, date), date, not is_sip_rules_model(cfg.model), opened, nxt)
        opened = nxt
        wins = n = decided = 0   # A133: decided: the wins and losses ($0.00 trades are neither)
        net = 0.0

        def add(t, is_open):
            cost, pnl = dollars(t.in_val), dollars(t.pnl)
            r = {"Day": date, "Ticker": t.symbol, "Session": session_of(t.opened), "Entry": t.reason,
                 "Exit_Mode": None,
                 "Result": "Open" if is_open else ("Win" if t.pnl > 0 else "Loss" if t.pnl < 0 else "Flat"),
                 "Net": r2(pnl), "Net_Pct": pnl / cost if cost > 0 else None, "Shares": t.in_qty,
                 "Cost": r2(cost), "Avg_Buy": rpx(cost / t.in_qty) if t.in_qty else None,
                 "Avg_Sell": rpx(dollars(t.out_val) / t.out_qty) if t.out_qty else None,
                 "Exits": "" if is_open else _exits_text(t.exits)}
            if t.is_short:   # sold first, bought back
                r["Avg_Buy"], r["Avg_Sell"] = r["Avg_Sell"], r["Avg_Buy"]
            trades.append(r)
            trade_r.append(t.pnl / t.risk if not is_open and t.risk_known and t.risk > 0 else None)
        for t in d.closed:
            add(t, False)
            n += 1
            wins += 1 if t.pnl > 0 else 0
            decided += 1 if t.pnl != 0 else 0
            net += dollars(t.pnl)
        for t in d.open:
            add(t, True)
        if n == 0 and not d.open and d.orders == 0:
            last = d
            continue   # a day the core placed nothing is not a trading day
        cum += r2(net)
        days.append({"Day": date, "Trades": n, "Wins": wins, "Win_Rate": wins / decided if decided else None, "Net": r2(net),
                     "Goal": None, "Goal_Pct": None, "Cumulative": r2(cum), "Orders": d.orders, "Note": ""})
        wk = monday_of(date)
        if not weeks or weeks[-1]["Week"] != wk:
            weeks.append({"Week": wk, "Days": 0, "Trades": 0, "Wins": 0, "Net": 0.0, "Goal": None, "Goal_Pct": None})
        if len(week_last) < len(weeks):
            week_last.append(date)
        week_last[-1] = date
        w = weeks[-1]
        w["Days"] += 1
        w["Trades"] += n
        w["Wins"] += wins
        w["Net"] = r2(w["Net"] + net)
        last = d
    today = cal.iso(cal.to_et(now).date)
    held, open_ = [], []
    if last.date == today:
        for t in last.open:
            held.append({"Ticker": t.symbol, "Shares": t.qty, "Avg_Buy": rpx(dollars(t.cost) / t.qty) if t.qty else None,
                         "Cost": _money(t.cost), "Stop": rpx(dollars(t.stop)) if t.stop else None})
        for w in last.working:
            lim, stp = _iv(w, "limit"), _iv(w, "stop")
            open_.append({"Ticker": _sv(w, "symbol"), "What": _sv(w, "side") + " " + _sv(w, "purpose"),
                          "Shares": _iv(w, "qty"), "Limit": rpx(dollars(lim)) if lim else None,
                          "Stop": rpx(dollars(stp)) if stp else None, "Status": "working"})
    closed = sum(1 for t in trades if t["Result"] != "Open")
    wins_all = sum(1 for t in trades if t["Result"] == "Win")
    losses_all = sum(1 for t in trades if t["Result"] == "Loss")
    net = days[-1]["Cumulative"] if days else 0.0
    is_today = bool(days) and days[-1]["Day"] == today
    day_net = days[-1]["Net"] if is_today else 0.0
    week_net = weeks[-1]["Net"] if weeks and weeks[-1]["Week"] == monday_of(today) else 0.0
    best = worst = NA
    if days:
        b = w_ = days[0]
        for d in days:
            if d["Net"] > b["Net"]:
                b = d
            if d["Net"] < w_["Net"]:
                w_ = d
        best, worst = _money_t(b["Net"]), _money_t(w_["Net"])
    holding = ", ".join(h["Ticker"] for h in held)
    generated = cal.et_iso(now)[:16].replace("T", " ")
    last_cycle = NA if not last.last_time else esc(last.last_time).replace("T", " ")
    cls = "osa-up" if net > 0 else ("osa-down" if net < 0 else "")
    # A134: the core's own run mode and the kill switch's real state (osa broker halt), not fixed text
    title = "SIP trader"
    rm = run_mode_name(cfg.run_mode)
    mode = "Live (real money)" if rm == "live" else "Paper (broker paper account)" if rm == "paper" else \
        "Virtual (simulated account)"
    mode_text = "Live trading: real money at the broker." if rm == "live" else \
        "Paper trading: the broker's paper account; no real money." if rm == "paper" else \
        "Virtual trading: a simulated account; no real money."
    stats = _badge(mode, "osa-hold") + (_badge("Kill switch not checked", "osa-hold") if o.kill is None else
                                        _badge("Kill switch clear", "osa-buy") if o.kill == "" else
                                        _badge("Kill switch on", "osa-sell"))
    nd = len(days)
    cut_days = days[nd - win.days]["Day"] if nd > win.days else ""
    toggle = win.shown < win.days and nd > win.shown
    cut_shown = days[nd - win.shown]["Day"] if toggle else ""

    def old_cls(day):
        return "osa-old" if toggle and day < cut_shown else ""
    wr, dr, wcls, dcls = [], [], [], []
    for i in range(len(weeks) - 1, -1, -1):
        if week_last[i] >= cut_days:
            wr.append(weeks[i])
            wcls.append(old_cls(week_last[i]))
    for i in range(nd - 1, -1, -1):
        day = days[i]["Day"]
        if day >= cut_days:
            dr.append(days[i])
            dcls.append(old_cls(day))
    tcols = PUBLIC_TRADES if o.public_copy else TRADES
    day_blocks = ""
    shown_trades = 0
    day_row = {d["Day"]: d for d in days}
    i = len(trades)
    while i > 0:
        day = trades[i - 1]["Day"]
        rows = []
        closed_n = open_n = w = l = r_n = 0
        r_sum = 0.0
        while i > 0 and trades[i - 1]["Day"] == day:
            t = trades[i - 1]
            rows.append(t)
            if t["Result"] == "Open":
                open_n += 1
            else:
                closed_n += 1
                if t["Result"] == "Win":
                    w += 1
                if t["Result"] == "Loss":
                    l += 1
                if trade_r[i - 1] is not None:
                    r_n += 1
                    r_sum += trade_r[i - 1]
            i -= 1
        if day < cut_days:
            continue
        shown_trades += len(rows)
        dd = cal.parse_date(day)
        wd = _WD[cal.weekday(dd)] + " " if dd is not None else ""
        dnet = day_row[day]["Net"] if day in day_row else 0.0
        dn = dnet if _is_num(dnet) else 0
        counts = "%d %s" % (len(rows), "trade" if len(rows) == 1 else "trades")
        if open_n:
            counts += " (%d open)" % open_n
        counts += ", %d %s / %d %s" % (w, "win" if w == 1 else "wins", l, "loss" if l == 1 else "losses")
        rtext = ""
        if r_n:
            rtext = ('<span class="osa-trader-day-r">Net ' + ("+" if r_sum >= 0 else "") + fmtf(r_sum, 2) + " R" +
                     (" (%d of %d trades)" % (r_n, closed_n) if r_n < closed_n else "") + "</span>")
        oc = old_cls(day)
        day_blocks += ('<details class="osa-wl osa-trader-day' + (" " + oc if oc else "") + '" data-day="' + esc(day) +
                       '"><summary><span class="osa-wl-name">' + esc(wd + day) + '</span><span class="osa-wl-count">' +
                       counts + '</span><span class="osa-trader-day-net' +
                       (" osa-up" if dn > 0 else (" osa-down" if dn < 0 else "")) + '">Net ' + _money_t(dnet) +
                       "</span>" + rtext + '</summary><div class="osa-wl-body">' +
                       _table("osa-trader-trades-" + day, tcols, rows, "Day", True, False, "No trades.") +
                       "</div></details>\n")
    window_note = ('<p class="osa-note osa-trader-window-note">Tables show the last %d trading days; totals since the '
                   'start.</p>\n' % win.days)
    window_pick = ""
    if toggle:
        window_pick = ('<input type="radio" class="osa-win osa-win-short" name="osa-trader-window" '
                       'id="osa-trader-win-short" checked>'
                       '<input type="radio" class="osa-win osa-win-long" name="osa-trader-window" '
                       'id="osa-trader-win-long">\n'
                       '<div class="osa-wl-tools osa-trader-window"><span class="osa-muted">Trading days shown:</span>'
                       '<label for="osa-trader-win-short">Last %d days</label>'
                       '<label for="osa-trader-win-long">Last %d days</label></div>\n' % (win.shown, win.days))

    def section(t, inner):
        return '<details class="osa-wl osa-trader-sec"><summary><h2>' + t + "</h2></summary>\n" + inner + "\n</details>\n"
    trade_tools = ('<div class="osa-toolbar osa-trader-daytools" hidden><input type="search" data-osa-day-filter '
                   'placeholder="Search..." aria-label="Search the trades"><button type="button" '
                   'data-osa-days="open">Open all days</button><button type="button" data-osa-days="close">Close all '
                   'days</button><span class="osa-muted" data-osa-day-count></span></div>\n') if shown_trades else ""
    trade_list = ('<div class="osa-trader-daylist">\n' + day_blocks + "</div>") if shown_trades else \
        '<p class="osa-muted">No trades yet.</p>'
    sep = '<span aria-hidden="true">/</span>'
    chart = "" if not days else (
        '<section class="osa-card osa-wide" style="margin-top:16px"><h2>Net P&amp;L against the goal</h2>' +
        pnl_svg(days) + '<p class="osa-small"><span class="osa-eq-key osa-eq-key-pnl"></span> cumulative net '
        '<span class="osa-eq-key osa-eq-key-goal"></span> goal pace (' + _money_t(None) + " a day)</p></section>")
    live = "\n" if o.public_copy else (
        '<h2 style="margin-top:22px">Holding now</h2>\n' +
        _table("osa-trader-held", HELD, held, "Ticker", False, False, "Nothing held.") +
        '\n<h2 style="margin-top:22px">Open orders</h2>\n' +
        _table("osa-trader-open", OPEN, open_, "Ticker", False, False, "No open orders.") + "\n")
    body = (
        '<nav class="osa-crumbs" aria-label="Breadcrumb"><a href="https://ocacore.com/stocks/">OSA</a>' + sep +
        '<a href="../reports/sip_report.inc.html">Stocks in play</a>' + sep + "<span>" + title + "</span></nav>" +
        '\n<section class="osa-hero">\n<div>\n<h1>' + title + ": " + mode.lower() + '</h1>\n<div class="osa-badges">' +
        stats + "</div>\n<p class=\"osa-why\">The trader takes the SIP day trade top 10 of each session (pre-market, "
        "day, after\nhours) with the SIP risk rules: limit buys at the plan's levels, exits at the targets with a stop,"
        "\neverything sold by the day's flatten time. AGBRF goals are off.\n"
        + mode_text + "</p>\n</div>\n<div class=\"osa-hero-side\">\n"
        '<span class="osa-dt-total ' + cls + '">Net ' + _money_t(net) + '</span>\n<span class="osa-muted">Updated ' +
        esc(generated) + ' ET</span>\n</div></section>\n<div class="osa-grid" style="margin-top:16px">\n'
        '<section class="osa-card"><h2>Goal</h2>\n'
        "<dt>Today</dt><dd>" + _money_t(day_net) + "</dd>\n<dt>This week</dt><dd>" + _money_t(week_net) +
        '</dd>\n<p class="osa-small"></p></section>\n'
        '<section class="osa-card"><h2>Today</h2><dl class="osa-kv">\n<dt>Day P&amp;L</dt><dd>' + _money_t(day_net) +
        "</dd>\n<dt>Holding</dt><dd>" + esc(holding or "nothing") + "</dd>\n<dt>Open orders</dt><dd>" +
        str(len(open_)) + "</dd>\n<dt>Orders placed</dt><dd>" + str(last.orders if last.date == today else 0) +
        "</dd>\n\n<dt>Last trader cycle</dt><dd>" + last_cycle + "</dd>\n</dl></section>\n"
        '<section class="osa-card"><h2>Since the start</h2><dl class="osa-kv">\n<dt>Net</dt><dd>' + _money_t(net) +
        "</dd>\n<dt>Trades</dt><dd>%d (%d closed)</dd>\n<dt>Win rate</dt><dd>" % (len(trades), closed) +
        (_hpct(wins_all / (wins_all + losses_all), 0) if wins_all + losses_all else NA) + "</dd>\n<dt>Trading days</dt><dd>%d" % len(days) +
        "</dd>\n<dt>Days at the goal</dt><dd>0 of %d" % len(days) + "</dd>\n<dt>Best day</dt><dd>" + best +
        "</dd>\n<dt>Worst day</dt><dd>" + worst + "</dd>\n</dl></section>\n</div>\n" + chart + "\n" + live +
        window_note + window_pick +
        section("Week by week", _table("osa-trader-weeks", WEEKS, wr, "Week", True, False, "No trading weeks yet.",
                                       wcls)) +
        section("Day by day", _table("osa-trader-days", DAYS, dr, "Day", True, False, "No trading days yet.", dcls)) +
        section("Every trade", trade_tools + trade_list) +
        '<p class="osa-note">One row per round trip: the buys and sells of a ticker from flat to flat. Net is realized\n'
        "(no commissions); shares still held count at their cost until they are sold. The session is\n"
        "the one of the first entry buy that filled. The page is rebuilt from the trader's own\n"
        "journal. Net R is the net P&amp;L over the entry risk (the entry price less the planned stop, times the "
        "shares) of\nthe closed trades with a planned stop. Rules based automation from public market data, not "
        "financial advice.</p>\n" + TRADER_TABLE_SCRIPT + TRADER_DAYS_SCRIPT)
    out.html = ("<!-- OSA SIP report (trader), Datareel Software Development. Include file: style with osa_sip.css; "
                "see https://ocacore.com/stocks/ -->\n"
                '<div class="osa osa-trader">\n' + body +
                '\n<p class="osa-footer"><a href="https://ocacore.com/stocks/">OSA SIP</a> (Open Stock Analysis Stocks '
                "In Play Model) by Datareel Software Development. " +
                esc("Rules based estimate from public market data. It is not financial advice and it cannot foresee "
                    "events that move a stock. Do your own research.") + "</p>\n</div>\n")
    out.days = len(days)
    out.trades = len(trades)
    out.trade_rows = trades
    out.day_rows = days
    out.closed = closed
    out.wins = wins_all
    out.net = net
    out.generated = generated
    out.run_mode = run_mode_name(cfg.run_mode)
    out.ok = True
    return out


def trader_page_path(prod_data):
    return read_output_root(prod_data).root + "/screeners/sip/trader/sip_trader.inc.html"


def write_trader_page(prod_data, now, kill=None):
    """(ok, page, why). Never empty: no production core or a bad core.json writes nothing. Unchanged: not rewritten.
    kill: the kill switch's state for the badge (A134; "" clear, else why trading is stopped; None: not checked)."""
    page = build_trader_page(prod_data, now, TraderPageOptions(kill=kill))
    if not page.ok or not page.html:
        return False, page, page.error or "empty trader page"
    if json_io.read_text(trader_page_path(prod_data)) == page.html:
        return True, page, ""
    ok, why = json_io.atomic_write(trader_page_path(prod_data), page.html)
    return ok, page, why

# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""What the TAM technical report is made from, through the provider chains (saved answers only), and one report run
(`osa_services market replay tam-report`; tam_inputs.cpp/.h):
  bars          quotes chain (alpaca_sip, then yfinance): 5 years of daily bars, adjusted (adjustment all), the volume a
                whole number; index "YYYY-MM-DD 00:00:00", no zone
  options       options chain (alpaca_contracts, OOA's shared files, then yfinance_options): the expirations within
                option_days (at most max_expirations) with yfinance's option_chain columns. A231: alpaca_contracts
                (options_alpaca.py) is Alpaca's option contract list (the open interest) merged by OCC symbol with its
                option snapshots (quotes, volume, implied volatility), at most tam_options.max_symbols tickers a run
                (etc/market.json). OOA's shared files carry no open interest, so the OOA provider cannot answer the
                report. A ticker Alpaca does not serve, or past the symbol cap, goes on down the chain; landing on the
                free backup after an Alpaca failure is a FAIL.
  fundamentals  fundamentals chain (finviz_elite, then yfinance): the profile table the fundamentals service saves
                (var/stock_market_data/finvizelite_profile_stock_table_*.csv, asked again only when none is younger than
                profile_max_age_h): float, short float, short ratio, earnings date; the backup: quoteSummary per ticker
  catalysts     the news store (the news service's items of the last news_days days), the next earnings date and
                (A430) the analysts' upgrades and downgrades of the last analyst_days days and the ex-dividend date: one
                quoteSummary a ticker. An extra, not a chain: a failed answer leaves the rows out, three in a row stop
                the asking for the run, and the report's result does not change.
Tickers: every watch list under <profiles>/*/watchlists (a "# PROC:NO" line skips a list, archive folders are skipped,
comments and blank lines dropped, a line may hold several tickers, first seen first), then every ticker of the extra
files (a top 10 CSV: its first column; any other file: its words), then (A218) every TAM and FAM card's symbol."""
import json
import math
import os
import re
import time

from osa.calendar import market as cal
from osa.data import provider_chain as pc
from osa.data.hold_data.run import card_symbols
from osa.data.market import sources
from osa.data.market.config import TamOptionsConfig
from osa.data.market.bars import DAILY, day_iso, today_et
from osa.data.market.fetch import BarsQuery, SourceTally, fetch_bars
from osa.data.market.pnum import parse_number
from osa.data.market.screener import latest_table, parse_export, table_file_name, table_file_text
from osa.data.market.yahoo import parse_options, parse_summary
from osa.data.news.store import Store

from .analysis import Raw, Settings, TickerData, analyze_ticker, empty_catalysts, write_stylesheet, write_summary
from .frame import write_file
from .options_alpaca import FAILED, NOT_SERVED, AlpacaOptions

_TICKER = re.compile(r"[A-Z0-9][A-Z0-9.=^-]{0,19}")
_PROC_NO = re.compile(r"^[ \t]*#[ \t]*PROC:[ \t]*[Nn][Oo]([ \t]|$)")
_WS = re.compile(r"[ \t\n\v\f\r]+")


def ticker_ok(t):
    return _TICKER.fullmatch(t) is not None


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "surrogateescape")
    except OSError:
        return None


def _lines(text):
    """std::getline's lines: split at \\n, no empty last line after a final newline"""
    out = text.split("\n")
    if out and out[-1] == "":
        out.pop()
    return out


def _upper(s):
    return "".join(c.upper() if "a" <= c <= "z" else c for c in s)


def line_words(line):
    """the words of a list line: "#" ends it, commas and white space split it"""
    h = line.find("#")
    if h >= 0:
        line = line[:h]
    return [w for w in _WS.split(line.replace(",", " ")) if w]


def ooa_data_root(given, env_value, home):
    """OOA's data root for a run (A215): the --ooa-data value, else the environment's, else <home>/ooa_data; "" only
    when all three are empty"""
    if given:
        return given
    if env_value:
        return env_value
    return home + "/ooa_data" if home else ""


def watchlist_tickers(profiles_dir, log=None):
    log = log if log is not None else []
    out, seen = [], set()
    if not profiles_dir or not os.path.isdir(profiles_dir):
        log.append("no profiles folder " + profiles_dir)
        return out
    lists = sorted(os.path.join(profiles_dir, e, "watchlists") for e in os.listdir(profiles_dir)
                   if os.path.isdir(os.path.join(profiles_dir, e, "watchlists")))
    for wl in lists:
        files = []
        for dp, dns, fns in os.walk(wl):
            dns[:] = [d for d in dns if d != "archive"]
            files += [os.path.join(dp, f) for f in fns if f.endswith(".txt") and len(f) > 4
                      and os.path.isfile(os.path.join(dp, f))]
        for f in sorted(files, key=lambda p: p.encode("utf-8", "surrogateescape")):
            text = _read(f)
            if text is None:
                continue
            lines = [l[:-1] if l.endswith("\r") else l for l in _lines(text)]
            if any(_PROC_NO.search(l) for l in lines):
                log.append("skipping " + f + " (# PROC:NO)")
                continue
            count = 0
            for l in lines:
                t = l.strip(" \t\r\n\f\v")
                if not t or t[0] == "#":
                    continue
                for w in line_words(l):
                    u = _upper(w)
                    if not ticker_ok(u):
                        log.append(f + ": skipping invalid ticker '" + w + "'")
                        continue
                    count += 1
                    if u not in seen:
                        seen.add(u)
                        out.append(u)
            if count == 0:
                log.append(f + ": no tickers")
    return out


def extra_tickers(files, log=None):
    log = log if log is not None else []
    out, seen = [], set()
    for f in files:
        text = _read(f)
        if text is None:
            log.append("extra ticker file " + f + " not found, skipped")
            continue
        csv = os.path.splitext(f)[1] == ".csv"
        for i, line in enumerate(_lines(text)):
            if csv:
                if i == 0:
                    continue
                cell = line.split(",", 1)[0]
                if cell.startswith('"'):
                    cell = cell[1:len(cell) - 1] if len(cell) > 1 else ""
                line = cell
            for w in line_words(line):
                u = _upper(w)
                if ticker_ok(u) and u not in seen:
                    seen.add(u)
                    out.append(u)
    return out


_TAGS = [(n, re.compile(p, re.I | re.A)) for n, p in (
    ("Earnings", r"earnings|quarter|q[1-4]\b|revenue|eps|results|profit"),
    ("Guidance", r"guidance|outlook|forecast|raises|lowers|cuts"),
    ("Analyst", r"upgrade|downgrade|price target|initiat|overweight|underweight|outperform|neutral rating"),
    ("M&A", r"acqui|merger|buyout|takeover|deal to buy|to be bought"),
    ("Regulatory", r"fda|sec\b|approval|antitrust|regulator|probe|investigation|ftc|doj"),
    ("Legal", r"lawsuit|sues|settle|court|verdict"),
    ("Capital", r"offering|buyback|repurchase|dividend|split|debt|notes due"),
    ("Product", r"launch|unveil|release|partnership|contract|order"),
    ("Management", r"\bceo\b|\bcfo\b|resign|appoint|steps down|executive"),
    ("Short squeeze", r"short squeeze|short sellers?|short interest|squeez"),
)]


def tag_headline(title):
    out = [n for n, rx in _TAGS if rx.search(title)]
    return ", ".join(out) if out else "General"


# ---- the data pieces
def _trim(s):
    return s.strip(" \t\r\n\f\v")


def et_wall(t):
    """YYYY-MM-DD HH:MM:SS, US Eastern"""
    e = cal.to_et(t)
    return "%04d-%02d-%02d %02d:%02d:%02d" % (e.date.y, e.date.m, e.date.d, e.minute // 60, e.minute % 60, e.second)


def utc_day(t):
    return cal.iso(cal.civil_from_days(t // 86400))


def day_num(iso):
    d = cal.parse_date(iso[:10])
    return cal.days_from_civil(d) if d is not None else 0


def resp_error(r):
    return "HTTP %d" % r.status if r.status else r.error


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def infer_dtype(cells):
    """the pandas column type of JSON cells (pd.DataFrame(list of dicts))"""
    anyv, all_int, all_num, all_bool, missing_any = False, True, True, True, False
    for c in cells:
        if c is None:
            missing_any = True
            continue
        anyv = True
        if isinstance(c, bool):
            all_int = all_num = False
            continue
        all_bool = False
        if isinstance(c, int):
            continue
        all_int = False
        if not isinstance(c, float):
            all_num = False
    if not anyv:
        return "float64"
    if all_bool:
        return "object" if missing_any else "bool"
    if all_num:
        return "int64" if all_int and not missing_any else "float64"
    return "object"


OPTION_COLS = ("contractSymbol", "lastTradeDate", "strike", "lastPrice", "bid", "ask", "change", "percentChange", "volume",
               "openInterest", "impliedVolatility", "inTheMoney", "contractSize", "currency")


def yahoo_contracts(rows):
    """Yahoo's option chain answer -> yfinance's calls / puts frame"""
    r = Raw()
    objs = [x for x in rows if isinstance(x, dict)] if isinstance(rows, list) else []
    for c in OPTION_COLS:
        r.cols.append(c)
        r.dtypes.append("datetime64[ns, UTC]" if c == "lastTradeDate" else infer_dtype([o.get(c) for o in objs]))
    for o in objs:
        row = []
        for c, d in zip(r.cols, r.dtypes):
            v = o.get(c)
            if c == "lastTradeDate":   # pd.to_datetime(unit='s', utc=True)
                if _isnum(v):
                    t = int(v)
                    dd = cal.civil_from_days(t // 86400)
                    sec = t % 86400
                    v = "%04d-%02d-%02d %02d:%02d:%02d+00:00" % (dd.y, dd.m, dd.d, sec // 3600, (sec // 60) % 60, sec % 60)
                else:
                    v = None
            elif d == "float64" and _isnum(v):
                v = float(v)
            row.append(v)
        r.rows.append(row)
    return r


_US_DAY = re.compile(r"\s*(\d{1,2})/(\d{1,2})/(\d{4})", re.A)
_ISO_DAY = re.compile(r"\s*(\d{4})-(\d{2})-(\d{2})", re.A)


def finviz_day(text):
    """the day of a profile date: 11/2/2026 4:30:00 PM (or 2026-11-02) -> 2026-11-02"""
    m = _US_DAY.match(text)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(3)), int(m.group(1)), int(m.group(2)))
    m = _ISO_DAY.match(text)
    if m:
        return m.group(1) + "-" + m.group(2) + "-" + m.group(3)
    return ""


def profile_info_of(cols, row, today):
    """the profile row of a ticker -> (the info {key: {"v", "t"}}, the next earnings day or "")"""
    def cell(name):
        for k in range(min(len(cols), len(row))):
            if cols[k] == name:
                return row[k]
        return ""
    info = {}
    for k, c in (("floatShares", "Shares Float"), ("shortPercentOfFloat", "Short Float"), ("shortRatio", "Short Ratio")):
        v = parse_number(cell(c))
        if math.isfinite(v):
            info[k] = {"v": float(v), "t": "float"}
    day = finviz_day(cell("Earnings Date"))
    nxt = day if day and day_num(day) >= day_num(today) else ""
    return info, nxt


def _info_entry(v):
    t = "bool" if isinstance(v, bool) else "int" if isinstance(v, int) else "float" if isinstance(v, float) else \
        "str" if isinstance(v, str) else "NoneType"
    return {"v": v, "t": t}


def yahoo_info(all_, today):
    """quoteSummary (flattened): the info keys kept, and the next earnings day"""
    info = {}
    for k in ("sharesShort", "sharesShortPriorMonth", "floatShares", "averageVolume", "shortPercentOfFloat", "shortRatio",
              "dateShortInterest"):
        if _isnum(all_.get(k)):
            info[k] = _info_entry(all_[k])
    nxt = ""
    dates = None
    if "earningsDate" in all_:
        dates = all_["earningsDate"]
    elif isinstance(all_.get("earnings"), dict) and "earningsDate" in all_["earnings"]:
        dates = all_["earnings"]["earningsDate"]
    if isinstance(dates, list):
        td = day_num(today)
        for d in dates:
            v = d["raw"] if isinstance(d, dict) and "raw" in d else d
            if not _isnum(v):
                continue
            day = utc_day(int(v))
            if day_num(day) >= td and (not nxt or day < nxt):
                nxt = day
    return info, nxt


class Grade:
    def __init__(self, t=0, firm="", action="", frm="", to=""):
        self.t, self.firm, self.action, self.frm, self.to = t, firm, action, frm, to   # action: up, down, main, init, reit


class StockEvents:
    """A430: a quoteSummary answer (upgradeDowngradeHistory, calendarEvents)"""

    def __init__(self):
        self.grades = []
        self.earnings = self.ex_dividend = ""   # YYYY-MM-DD, "" none. earnings: the first one today or later


def _jget(o, k):
    return o.get(k) if isinstance(o, dict) else None


def _epoch(v):
    """a number or {"raw": number} -> int seconds; 0 none"""
    x = _jget(v, "raw") if isinstance(v, dict) else v
    return int(x) if _isnum(x) and math.isfinite(x) else 0


def _text(o, k):
    v = _jget(o, k)
    return _trim(v) if isinstance(v, str) else ""


def parse_events(body, today):
    """-> (ok, StockEvents, why)"""
    out = StockEvents()
    try:
        doc = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("quoteSummary"), dict):
        return False, out, "Yahoo quoteSummary: not its JSON"
    res = doc["quoteSummary"].get("result")
    if not isinstance(res, list) or not res or not isinstance(res[0], dict):
        return False, out, "Yahoo quoteSummary: no result"
    hist = _jget(_jget(res[0], "upgradeDowngradeHistory"), "history")
    if isinstance(hist, list):
        for h in hist:
            g = Grade(_epoch(_jget(h, "epochGradeDate")), _text(h, "firm"), _text(h, "action"), _text(h, "fromGrade"),
                      _text(h, "toGrade"))
            if g.t > 0 and g.firm:
                out.grades.append(g)
    cal_ev = _jget(res[0], "calendarEvents")
    t = _epoch(_jget(cal_ev, "exDividendDate"))
    if t:
        out.ex_dividend = utc_day(t)
    dates = _jget(_jget(cal_ev, "earnings"), "earningsDate")
    if isinstance(dates, list):
        for d in dates:
            t = _epoch(d)
            day = utc_day(t) if t else ""
            if day and day >= today and (not out.earnings or day < out.earnings):
                out.earnings = day
    return True, out, ""


def catalysts_of(items, symbol, next_earnings, now, news_days, events=None, analyst_days=30):
    """the catalysts frame, oldest first: news items of the symbol within news_days of now, the analysts' grades
    within analyst_days, the upcoming earnings, an ex-dividend date within 30 days either way"""
    events = events if events is not None else StockEvents()
    rows, ids = [], set()
    for i in items:
        if symbol not in i.symbols:
            continue
        title = _trim(i.title)
        if not title or i.time <= 0 or i.id in ids:
            continue
        ids.add(i.id)
        if (now - i.time) // 86400 > news_days:
            continue
        rows.append((i.time, et_wall(i.time), "News", tag_headline(title), title, i.publisher, i.url))
    for g in events.grades:
        if g.t > now or (now - g.t) // 86400 > analyst_days:
            continue
        detail = g.firm + ": " + g.action + (" " + g.frm if g.frm else "") + " -> " + g.to
        rows.append((g.t, et_wall(g.t), "Analyst", "Analyst", detail, g.firm, ""))
    ex = cal.parse_date(events.ex_dividend) if events.ex_dividend else None
    if ex is not None and abs(cal.days_from_civil(ex) - day_num(et_wall(now))) <= max(news_days, 30):
        rows.append((cal.from_et(ex, 0), events.ex_dividend + " 00:00:00", "Ex-dividend", "Capital",
                     "Ex-dividend date " + events.ex_dividend, "Dividend calendar", ""))
    if next_earnings:
        d = cal.parse_date(next_earnings)
        rows.append((cal.from_et(d, 0), next_earnings + " 00:00:00", "Earnings (upcoming)", "Earnings",
                     "Next earnings report " + next_earnings, "Earnings calendar", ""))
    rows.sort(key=lambda r: r[0])
    f = empty_catalysts()
    for n, r in enumerate(rows, 1):
        f.rows.append({"Number": n, "Timestamp": r[1], "Type": r[2], "Tags": r[3], "Detail": r[4], "Source": r[5],
                       "URL": r[6]})
    return f


def _std_round(x):
    """std::round: halves away from zero"""
    if not math.isfinite(x):
        return x
    a = abs(x)
    r = math.floor(a)
    if a - r >= 0.5:
        r += 1
    return math.copysign(float(r), x)


# ---- one run
class TamRunConfig:
    def __init__(self):
        self.s = Settings()
        self.profile_max_age_h = 24.0   # a profile table younger than this is read, not asked again
        self.max_tickers = 600          # a run never asks for more
        self.ooa_data = ""              # OOA's data root (read only), for the OOA provider; "" = not set
        self.alpaca = TamOptionsConfig()   # A231: provider alpaca_contracts (etc/market.json "tam_options")
        self.deadline = 0.0             # the job's deadline (UTC s): no Alpaca request after it; 0 none
        self.analyst_events = True      # A430: the analyst and ex-dividend rows (one Yahoo request a ticker)
        self.clock = None               # the Alpaca pacing's clock and sleep (None: the real ones; tests: a fake)
        self.sleep = None


class TamRunReport:
    def __init__(self):
        self.chains = {}                # quotes, options, fundamentals -> CycleReport
        self.held = False
        self.tickers = self.written = self.failed = 0
        self.files, self.log = [], []

    def ok(self):
        if self.held or self.written == 0:
            return False
        return all(c.level != pc.FAIL and c.ok for c in self.chains.values())


def report_tickers(out, inp, profiles_in, extra_in, log=None):
    """the run's tickers (osa_tam_watchlists.sh -x): every watch list ticker (profiles: "" = the output root's
    profiles, else the input root's), the extra files' tickers (none given: tam_top10.csv and fam_top10.csv of the
    output root) and (A218) every TAM and FAM card's symbol (the plan books' active plans), in that order"""
    log = log if log is not None else []
    profiles = profiles_in or out + "/profiles"
    if not profiles_in and not os.path.isdir(profiles) and inp:
        profiles = inp + "/profiles"
    tickers = watchlist_tickers(profiles, log)
    extra = list(extra_in) or [out + "/screeners/tam/reports/tam_top10.csv", out + "/screeners/fam/reports/fam_top10.csv"]
    for t in extra_tickers(extra, log):
        if t not in tickers:
            tickers.append(t)
    # A218: every symbol on a TAM or FAM card (the plan books' active plans, not only the top 10): each card links its
    # technical report
    for model in ("tam", "fam"):
        added = 0
        for t in card_symbols(out, inp, model):
            if t not in tickers:
                tickers.append(t)
                added += 1
        log.append(model + " cards: %d more tickers" % added)
    return tickers


def stamp_tam_update(out_root, rep, whole_run, at):
    """A437: all_stocks/osa_tam_last_update.txt, the TAM update time the website shows (epoch seconds). Written after a
    whole run (not --symbols) that wrote at least half of its tickers; a run on a backup source counts. "" = not due,
    else the file's path under out_root; a failed write is a line of rep.log."""
    if not whole_run or rep.held or rep.written <= 0 or rep.written * 2 < rep.tickers:
        return ""
    rel = "all_stocks/osa_tam_last_update.txt"
    if not write_file(out_root + "/" + rel, "%d\n" % int(at)):
        rep.log.append("ERROR could not write " + rel)
        return ""
    rep.files.append(rel)
    return rel


def tam_report_run(quotes, options, fundamentals, f, cfg, out_root, prod_data, tickers_in, now, reset=None):
    """One run at now: tickers (in order), the data through the chains, the reports under out_root (all_stocks/...),
    the summary files. reset: called before each ticker's requests (the Yahoo gate's per-cycle cap starts again)."""
    rep = TamRunReport()
    s = cfg.s
    tickers = list(tickers_in)
    if len(tickers) > cfg.max_tickers:
        rep.log.append("WARNING: %d tickers, only the first %d asked" % (len(tickers), cfg.max_tickers))
        tickers = tickers[:cfg.max_tickers]
    rep.tickers = len(tickers)
    generated = et_wall(now)
    today = generated[:10]
    stamp = generated[0:4] + generated[5:7] + generated[8:10] + "_" + generated[11:13] + generated[14:16] + generated[17:19]

    def again():
        if reset:
            reset()
    infos, earnings = {}, {}
    mdir = out_root + "/var/stock_market_data"

    def fund(p):
        infos.clear()
        earnings.clear()
        if p.name == "finviz_elite":
            path = latest_table(mdir, "profile", cfg.profile_max_age_h, now)
            if path:
                text = _read(path)
                t, why = parse_export(text) if text is not None else (None, "")
                if t is None:
                    return pc.Attempt(False, "finviz_elite: cannot read " + path + " " + why)
                rep.log.append("finviz profile: " + os.path.basename(path))
            else:
                r = f.get(sources.profile_request())
                if r.status != 200:
                    return pc.Attempt(False, "finviz_elite: profile " + resp_error(r))
                raw, why = parse_export(r.body)
                if raw is None:
                    return pc.Attempt(False, "finviz_elite: profile: " + why)
                if not raw.rows:
                    return pc.Attempt(False, "finviz_elite: profile table has no rows")
                ftext, name = table_file_text(raw), table_file_name("profile", now)
                if not write_file(os.path.join(mdir, name), ftext):
                    return pc.Attempt(False, "finviz_elite: cannot write " + mdir + "/" + name)
                rep.files.append("var/stock_market_data/" + name)
                t, why = parse_export(ftext)
                if t is None:
                    return pc.Attempt(False, "finviz_elite: " + why)
            want = set(tickers)
            tc = t.col("Ticker")
            for r in t.rows:
                if tc < 0 or tc >= len(r):
                    continue
                sym = _upper(_trim(r[tc]))
                if sym not in want:
                    continue
                infos[sym], earnings[sym] = profile_info_of(t.cols, r, today)
            rep.log.append("finviz profile: %d of %d tickers" % (len(infos), len(tickers)))
            return pc.Attempt(True, "")
        if p.name == "yfinance":
            asked = answered = 0
            err = ""
            for sym in tickers:
                again()
                r = f.get(sources.yahoo_summary_request(sym.replace(".", "-"), "defaultKeyStatistics,summaryDetail,calendarEvents"))
                asked += 1
                ok, all_, why = parse_summary(r.body) if r.status == 200 else (False, None, "")
                if r.status != 200 or not ok:
                    err = "yfinance " + sym + ": " + (resp_error(r) if r.status != 200 else why)
                    if r.status in (0, 429):
                        break
                    continue
                infos[sym], nxt = yahoo_info(all_, today)
                if not nxt:   # the dates are a list, which parse_summary leaves out
                    eok, ev, _why = parse_events(r.body, today)
                    if eok:
                        nxt = ev.earnings
                earnings[sym] = nxt
                answered += 1
            rep.log.append("yfinance info: %d of %d tickers" % (answered, asked))
            if tickers and answered == 0:
                return pc.Attempt(False, err or "yfinance: no ticker answered")
            return pc.Attempt(True, "")
        return pc.Attempt(False, p.name + ": no fundamentals reader for the TAM report")
    fc = fundamentals.run(now, fund)
    rep.chains["fundamentals"] = fc
    if fc.held:
        rep.held = True
        rep.log.append(pc.FEEDS_HELD)
        return rep
    if not fc.ok:
        rep.log.append("WARNING: no fundamentals (short interest and earnings left out): " + (fc.tried[-1] if fc.tried else ""))
    items = []
    if prod_data:
        store = Store(prod_data)
        td = today_et(now)
        for d in range(td - s.news_days - 1, td + 1):
            items += store.day_items(day_iso(d))
    # the pages' stylesheet (all_stocks/css/osa_trend.css), as the old OSA writes it at the start of a run (A218):
    if write_stylesheet(out_root):
        from . import render as _render
        rep.files.append(os.path.join(out_root, "all_stocks", "css", _render.css_file_name()))

    # ---- each ticker: bars (quotes chain), options (options chain), then the report
    bar_srcs = [p.name for p in quotes.usable(now) if p.name in sources.bar_source_names()]
    opt_srcs = options.usable(now)
    alpaca = AlpacaOptions(f, cfg.alpaca, cfg.deadline, cfg.clock, cfg.sleep)   # A231: alpaca_contracts, once per run
    alpaca_asked = alpaca_capped = alpaca_answered = 0
    alpaca_iv = 0   # A234: contracts whose IV OSA computed
    alpaca_used = False
    tally = SourceTally()
    opt_out = {}

    def opt_mark(name, ok, err):
        if name not in opt_out:
            opt_out[name] = pc.Attempt(ok, err)
        elif not ok:
            opt_out[name] = pc.Attempt(False, err)
    et = cal.to_et(now)
    sy, sm, sd = et.date.y - 5, et.date.m, et.date.d
    if sm == 2 and sd == 29:
        sd = 28
    start_ts = cal.from_et(cal.civil_from_days(cal.days_from_civil(cal.Date(sy, sm, sd)) - 1), 0)
    tdn = day_num(today)
    rows = []
    ev_asked = ev_answered = ev_failed_row = 0   # A430
    ev_err = ""
    for sym in tickers:
        again()
        d = TickerData()
        d.symbol, d.today = sym, today

        def ilog(level, msg, sym=sym):
            rep.log.append(level + " " + sym + ": " + msg)
        q = BarsQuery(symbols=[sym], timeframe="1Day", frame=DAILY, adjustment="all", volume_int=True, start=start_ts,
                      now=now)
        br = fetch_bars(f, bar_srcs, q)
        tally.add(br)
        got_bars = br.bars.get(sym, [])
        if len(got_bars) < s.min_bars:
            ilog("ERROR", "only %d bars returned, need at least %d" % (len(got_bars), s.min_bars) +
                 (" (" + br.error + ")" if br.error else ""))
            rep.failed += 1
            continue
        for b in got_bars:
            d.bars.index.append(day_iso(b.day) + " 00:00:00")
            d.bars.o.append(b.o)
            d.bars.h.append(b.h)
            d.bars.l.append(b.l)
            d.bars.c.append(b.c)
            d.bars.v.append(_std_round(float(b.v)))
        d.bars.v_int = True
        got, last_err = False, ""
        for p in opt_srcs:
            if p.name == "alpaca_contracts":   # A231: the contracts' open interest merged with the option snapshots
                alpaca_used = True
                if alpaca.down():   # stopped for the run (marked failed once): the ticker goes on down the chain
                    last_err = alpaca.down_reason()
                    continue
                if alpaca_asked >= cfg.alpaca.max_symbols:   # past the cap: not a failure, the next provider asked
                    alpaca_capped += 1
                    continue
                alpaca_asked += 1
                spot = d.bars.c[-1] if d.bars.c else float("nan")
                ac = alpaca.fetch(sym, today, int(s.option_days), int(s.max_expirations), spot, s.rate)
                alpaca_iv += ac.iv_computed
                if ac.warning:
                    ilog("WARNING", ac.warning)
                if ac.outcome == FAILED:
                    last_err = ac.error
                    opt_mark(p.name, False, last_err)
                    continue
                opt_mark(p.name, True, "")
                if ac.outcome == NOT_SERVED:
                    ilog("INFO", ac.error + " (the next provider asked)")
                    last_err = ac.error
                    continue
                alpaca_answered += 1
                d.expirations, d.chains = ac.expirations, ac.chains
                if not d.expirations:
                    d.options_error = ac.warning
                else:
                    ilog("INFO", "alpaca_contracts: %d contracts (%d quoted), open interest of " % (ac.contracts, ac.quoted)
                         + (ac.oi_date or "an unknown day")
                         + (", IV computed by OSA for %d contracts (none from Alpaca)" % ac.iv_computed
                            if ac.iv_computed else ""))
                got = True
                break
            if p.name.startswith("ooa_"):   # the OOA project's shared files
                e = ("OOA's data root is not set" if not cfg.ooa_data else
                     "OOA's shared options files (ooa_shared_options/1) carry no open interest, and only during OOA's hours")
                opt_mark(p.name, False, e)
                last_err = e
                continue
            if p.name == "yfinance_options":
                ys = sym.replace(".", "-")
                r = f.get(sources.yahoo_options_request(ys, 0))
                ok, first, why = parse_options(r.body) if r.status == 200 else (False, None, "")
                if r.status != 200 or not ok:
                    last_err = "yfinance_options " + sym + ": " + (resp_error(r) if r.status != 200 else why)
                    opt_mark(p.name, False, last_err)
                    continue
                exps = []
                for e in first["expirations"]:
                    if not _isnum(e):
                        continue
                    t = int(e)
                    day = utc_day(t)
                    dd = day_num(day) - tdn
                    if 0 <= dd <= s.option_days:
                        exps.append((day, t))
                    if len(exps) >= s.max_expirations:
                        break
                fail = False
                for day, t in exps:
                    allx = first["expirations"]
                    if allx and _isnum(allx[0]) and int(allx[0]) == t:
                        ch = first
                    else:
                        cr = f.get(sources.yahoo_options_request(ys, t))
                        ok, ch, why = parse_options(cr.body) if cr.status == 200 else (False, None, "")
                        if cr.status != 200 or not ok:
                            last_err = "yfinance_options " + sym + " " + day + ": " + (resp_error(cr) if cr.status != 200 else why)
                            fail = True
                            break
                    d.expirations.append(day)
                    d.chains.append((yahoo_contracts(ch["calls"]), yahoo_contracts(ch["puts"])))
                if fail:
                    d.expirations, d.chains = [], []
                    opt_mark(p.name, False, last_err)
                    continue
                opt_mark(p.name, True, "")
                got = True
                break
            opt_mark(p.name, False, p.name + ": no options reader for the TAM report")
        if not got:
            d.options_error = last_err or "no options provider usable"
            ilog("WARNING", "options unavailable: " + d.options_error)
        if sym in infos:
            d.info = infos[sym]
        d.next_earnings = earnings[sym] + " 00:00:00" if earnings.get(sym) else ""
        events = StockEvents()
        late = cfg.deadline > 0 and (cfg.clock() if cfg.clock else float(int(time.time()))) >= cfg.deadline
        if cfg.analyst_events and ev_failed_row < 3 and not late:
            r = f.get(sources.yahoo_summary_request(sym.replace(".", "-"), "upgradeDowngradeHistory,calendarEvents"))
            ev_asked += 1
            # 404: a fund or a name Yahoo has no such page for: an answer
            eok, why = False, ""
            if r.status == 200:
                eok, events, why = parse_events(r.body, today)
                if not eok:
                    events = StockEvents()
            if r.status == 404 or eok:
                ev_answered += 1
                ev_failed_row = 0
            else:
                ev_failed_row += 1
                ev_err = sym + ": " + (why if r.status == 200 else resp_error(r))
        if not d.next_earnings and events.earnings:   # the profile table had none
            earnings[sym] = events.earnings
            d.next_earnings = events.earnings + " 00:00:00"
        d.catalysts = catalysts_of(items, sym, earnings.get(sym, ""), now, s.news_days, events, s.analyst_days)
        r = analyze_ticker(d, s, out_root, generated, stamp, ilog)
        if r.error:
            ilog("ERROR", r.error)
            rep.failed += 1
            continue
        rep.written += 1
        rows.append(r.row)
        rep.files += r.files
    if ev_asked:
        rep.log.append(("WARNING: " if ev_failed_row >= 3 else "") + "analyst and ex-dividend rows: %d of %d tickers answered"
                       % (ev_answered, ev_asked) + (" (last failure " + ev_err + ")" if ev_err else "")
                       + ("; three in a row failed, the rest not asked" if ev_failed_row >= 3 else ""))
    if alpaca_used:
        rep.log.append("alpaca_contracts: %d of %d tickers answered (cap %d), %d requests, %d retries, %.0f s waited, "
                       "IV computed by OSA for %d contracts" % (alpaca_answered, alpaca_asked, cfg.alpaca.max_symbols,
                                                                alpaca.requests(), alpaca.retries(), alpaca.waited(),
                                                                alpaca_iv))
        if alpaca_capped:
            rep.log.append("WARNING: alpaca_contracts symbol cap %d reached: %d tickers left to the next provider"
                           % (cfg.alpaca.max_symbols, alpaca_capped))
        if alpaca.down():
            rep.log.append("WARNING: alpaca_contracts stopped for this run: " + alpaca.down_reason())
    if tally.any():
        rep.chains["quotes"] = quotes.record(now, tally.attempts())
    if opt_out:
        rep.chains["options"] = options.record(now, opt_out)
    if rows:
        rep.files += write_summary(out_root, rows, stamp, generated, s.keep_runs, False,
                                   lambda l, m: rep.log.append(l + " " + m))
    return rep

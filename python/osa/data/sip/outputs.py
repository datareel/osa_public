# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""outputs: the run's CSV files: the candidates, the day trade list and the session list (with the toxicity
notes), the session gainers; each as the public file and its full internal twin, under the data folder."""
import os
import re

from osa.core import pandas_csv as pd
from osa.core.sip_plan_settings import without_scale_in
from osa.data.sip.base import (NAN, ascii_lower, ascii_upper, columns_of, csv_field, fk, fmtf, fmtg, get, isnan,
                                is_num, make_table, num_or_nan, parse_csv, public_table, py_obj_str, round4, rstr,
                                strtod, strtod_value, to_csv, truthy, write_file)

_WS4 = " \t\n\r"


# ---------------- toxicity ----------------

def tox_num(v):
    """float(str(v).replace(',', '').replace('%', ''))"""
    if v is None or (isinstance(v, str) and not v):
        return None
    if is_num(v):
        d = float(v)
        return None if d != d else d
    if not isinstance(v, str):
        return None
    s = v.replace(",", "").replace("%", "").strip(_WS4)
    if not s:
        return None
    d, end = strtod(s)
    if d is None or end != len(s):
        return None
    return None if d != d else d


def tox_or(vs):
    """`a or b or c` over numbers (0 is falsy)"""
    last = None
    for v in vs:
        if v is not None and v:
            return v
        last = v
    return last


def tox_pct(v):
    x = tox_num(v)
    if x is None:
        return x
    has_pct = isinstance(v, str) and "%" in v
    return x * 100 if (abs(x) <= 5 and not has_pct) else x


def tox_str(v):
    """str(v or '')"""
    return ("nan" if isnan(v) else py_obj_str(v)) if truthy(v) else ""


def is_china(v, edgar):
    s = tox_str(v).strip(_WS4)
    low = ascii_lower(s)
    if not s or low in ("nan", "none", "null", "-"):
        return False
    u = ascii_upper(s)
    if (u in ("F4", "K3")) if edgar else (u in ("CN", "HK", "CHN", "HKG")):
        return True
    if low in ("china", "hong kong", "macau", "macao", "people's republic of china", "prc"):
        return True
    return any(n in low for n in ("china", "hong kong", "macau", "macao"))


def _title(s):
    out, up = [], True
    for c in s:
        if "a" <= c <= "z" or "A" <= c <= "Z":
            out.append(c.upper() if up else c.lower())
            up = False
        else:
            out.append(c)
            up = True
    return "".join(out)


def china_small_cap(row):
    hits = []
    for k in ("Country", "EDGAR_Business_Country", "EDGAR_Mail_Country"):
        if is_china(get(row, k), k.startswith("EDGAR_")):
            hits.append(k + " " + py_obj_str(get(row, k)))
    if not hits:
        return ""
    inc = ascii_lower(tox_str(get(row, "Country")) + " " + tox_str(get(row, "EDGAR_Inc_State")))
    off = ""
    for n in ("cayman islands", "british virgin islands", "virgin islands, british", "bvi", "bermuda"):
        if n in inc:
            off = n
            break
    where_ = (_title(off) + " holding, ") if off else ""
    where_ += ", ".join(hits)
    cap = tox_num(get(row, "Market_Cap"))
    if cap is not None and cap <= 0:
        cap = None
    if cap is not None and cap < 1e5:
        cap *= 1e6
    if cap is not None and cap >= 300e6:
        return ""
    return ("China small cap (" + where_ + "; market cap " + ("$" + fmtf(cap / 1e6, 0) + "M" if cap is not None
                                                             else "unknown") + ")")


_NEWS_WORDS = (
    (50, "bankruptcy", re.compile(r"\b(bankrupt\w*|chapter\s*11|chapter\s*7)\b", re.I | re.A)),
    (40, "dilution", re.compile(r"\b(offering|registered direct|at[- ]the[- ]market|ATM program|private placement|"
                                r"warrants?|dilut\w*|shelf registration|S-1|F-1|S-3|F-3|424B\d?)\b", re.I | re.A)),
    (30, "listing risk", re.compile(r"\b(reverse (stock )?split|delist\w*|deficiency notice|minimum bid|"
                                    r"nasdaq notice|non-?compliance|going concern)\b", re.I | re.A)))


def tox_score(row, text):
    hits = []

    def add(p, why):
        if p:
            hits.append((p, why))
    price = tox_or([tox_num(get(row, "Price")), tox_num(get(row, "Close")), tox_num(get(row, "Reference_Price"))])
    if price is not None and price > 0:
        for lim, pts in ((1, 25), (2, 15), (5, 5)):
            if price < lim:
                add(pts, "price under $%d" % lim)
                break
    cap = tox_num(get(row, "Market_Cap"))
    if cap is not None and cap > 0:
        c = cap * 1e6 if cap < 1e5 else cap
        if c < 50e6:
            add(20, "market cap under $50M")
            if c < 5e6:
                add(10, "market cap under $5M")
        elif c < 300e6:
            add(10, "market cap under $300M")
    fl = tox_or([tox_num(get(row, "Float_Shares")), tox_num(get(row, "Shares_Float"))])
    if fl is not None and 0 < fl:
        x = fl * 1e6 if fl < 1e4 else fl
        if x < 2e6:
            add(5, "float under 2M")
    hi = None
    if price is not None and price:
        h = tox_num(get(row, "High_52W"))
        if h is not None and h > 0:
            hi = h
        else:
            p = tox_num(get(row, "High52_Pct"))
            if p is not None:
                q = p / 100 if abs(p) > 1.5 else p
                if -1 < q <= 0:
                    hi = price / (1 + q)
    has_price = price is not None and price
    if hi is not None and hi and has_price and price < 0.05 * hi:
        add(10, "price " + fmtf(100 * price / hi, 1) + "% of the 52w high")
    eps = tox_num(get(row, "EPS_TTM"))
    if eps is not None and eps < 0 and price is not None and 0 < price < 1:
        add(10, "negative EPS under $1")
    if eps is not None and eps < 0 and has_price and abs(eps) > price:
        add(30, "EPS " + fmtg(eps) + " larger than the price")
    d = tox_str(get(row, "Last_Split_Date"))
    no_split = not d or ascii_lower(d) in ("nan", "none")
    if no_split and hi is not None and hi and has_price and price < 0.01 * hi:
        add(10, "reverse split likely (52w high)")
    gains = [g for g in (tox_pct(get(row, "Gainer_Change")), tox_pct(get(row, "Change")),
                         tox_num(get(row, "Runner_Gain_Pct"))) if g is not None]
    if gains:
        mv = gains[0]
        for g in gains[1:]:
            if mv < g:
                mv = g
        if mv >= 50:
            add(15 if mv >= 100 else 10, "up " + fmtf(mv, 0) + "%")
    country = tox_str(get(row, "Country")).strip(_WS4)
    lc, uc = ascii_lower(country), ascii_upper(country)
    if lc in ("nan", "none", "null", "-"):
        country = ""
    if country and uc not in ("USA", "US", "UNITED STATES"):
        add(10, "non-US (" + country + ")")
    china = china_small_cap(row)
    if china:
        add(40, china)
    sfv = get(row, "Short_Percent_Of_Float")
    sf = None if (sfv is None or (isinstance(sfv, str) and not sfv)) else tox_pct(sfv)
    if sf is not None and sf >= 30:
        add(5, "short float " + fmtf(sf, 0) + "%")
    words = text
    for k in ("News_Hot_Title", "News_Title", "News_Headline", "Headline", "title", "Reasons", "News"):
        words += " " + tox_str(get(row, k))
    for pts, name, rx in _NEWS_WORDS:
        m = rx.search(words)
        if m:
            add(pts, "news: " + name + " (" + m.group(0) + ")")
    s = 0.0
    for p, _ in hits:
        s += p
    return max(0, min(100, int(s))), [w for _, w in hits]


def tox_annotate(row, text):
    tox, why = tox_score(row, text)
    out = dict(row)
    out["Toxicity"] = tox
    out["Toxicity_Reasons"] = "; ".join(why)
    if tox:
        tag = "toxicity %d" % tox
        if why:
            tag += " (" + ", ".join(why) + ")"
        prev = tox_str(get(row, "Tech_Reasons")).strip(_WS4)
        if "toxicity " not in prev:
            out["Tech_Reasons"] = tag if not prev else prev + "; " + tag
    return out


# ---------------- the list frame ----------------

DT_CSV_COLUMNS = [
    "DT_Rank", "Session_Day", "Ticker", "Company", "Day_Trade_Score", "Sessions", "Collapse_Risk", "Reference_Price",
    "Reference_Source", "Entry_Style", "Entry_Style_Note", "Buy_Start", "Add_Price", "Stop_Exit", "Average_Entry",
    "Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Sell_Target_4", "Gain_To_Peak_Pct",
    "Gain_To_T2_From_Average_Pct", "Risk_From_Average_Pct", "Reward_Risk", "Resistance", "Warnings", "Exit_Rules",
    "Earnings_Timing", "AH_Change", "PM_Change", "Gainer_Change", "Gainer_Slot", "News_Rating", "News_Hot_Rating",
    "News_Hot_Title", "News_Hot_Time", "News_Slot", "Close", "Change", "RVOL", "ATR_Pct", "RSI_14", "Runup_P50",
    "Runup_P70", "Runup_P85", "Runup_P95", "Dip_P40", "Dip_P75", "Dip_P90", "Profile_Days", "Float_Shares",
    "Short_Percent_Of_Float", "News_Tags", "Latest_News", "Reasons", "DT_Move", "DT_Volume", "DT_Catalyst",
    "DT_Momentum", "DT_Setup", "DT_Squeeze", "DT_Price", "DT_Penalty", "DT_Tox_Penalty", "Entry_State", "Chase_Line",
    "Entry_Note", "Intraday_Trend", "Peak_Broken", "Peak_Time", "Break_Time", "Selloff_Type", "Cycle_Note",
    "Entry_Window", "Peak_Window", "Bounce_Window", "Intraday_Last", "Session_High", "Session_Low", "Timing_Days",
    "Bars_Source", "Chart", "Direction", "ATR_14", "Session_Phase", "Day_Score", "Session_Score", "Session_Move",
    "Session_Levels", "PM_Last", "AH_Last", "PM_Buy_Window", "PM_Sell_Window", "PM_Dip_Pct", "PM_Swing_Pct",
    "PM_Timing_Days", "AH_Buy_Window", "AH_Sell_Window", "AH_Dip_Pct", "AH_Swing_Pct", "AH_Timing_Days",
    "Regression_Adj", "Regression_Note", "Tech_Pass", "Tech_Passed", "Tech_Checks", "Tech_Reasons", "Tech_Refusal",
    "News_Points", "Tech_Points", "Market_Cap", "Country", "Toxicity", "Toxicity_Reasons",
    "Pick_Source", "Pick_Reason", "Pick_Size_Factor", "Pick_Priority", "Pick_Id", "Pick_Slot", "Etf_Slot",
    "Premium_Slot", "Premium_Regime",
    "Macro_Event", "Macro_Surprise"]


def _pt(x):
    return fmtf(x, 4 if abs(x) < 1 else 2)


def single_entry(r):
    """legacy_columns false: a list row as one entry per position (no add, no blended cost)."""
    def p2(k):
        return fmtf(num_or_nan(get(r, k)), 2)
    if rstr(r, "Entry_State") == "Add zone":
        last, buy, stop = fk(r, "Intraday_Last"), fk(r, "Buy_Start"), fk(r, "Stop_Exit")
        r["Entry_State"] = "Buy window"
        r["Entry_Note"] = ("Price " + (_pt(last) if last is not None else "?") + " is under the start price (" +
                           (_pt(buy) if buy is not None else "?") + ") and above the stop " +
                           (_pt(stop) if stop is not None else "?") + ": one entry, not a chase; keep the stop.")
    rules = r.get("Exit_Rules")
    if not isinstance(rules, list):
        return
    for i, s in enumerate(rules):
        if not isinstance(s, str):
            continue
        if s.startswith("EXIT the whole position if it trades below ") and "never add below it" in s:
            rules[i] = ("EXIT the whole position if it trades below " + p2("Stop_Exit") +
                        " - one entry, never add: past the stop the trade is wrong, not cheaper.")
        elif s.startswith("After Target 2 (") and "move the stop up to your blended" in s:
            rules[i] = ("After Target 2 (" + p2("Sell_Target_2") + ") move the stop up to your entry (" +
                        p2("Buy_Start") + "): never let a winner turn into a loss.")
        elif s.startswith("After Target 2 (") and "raise your exit to your blended cost" in s:
            rules[i] = "After Target 2 (" + p2("Sell_Target_2") + ") raise your exit to your entry (" + p2("Buy_Start") + ")."


def one_entry_list_csv(text):
    """A published plan list (its CSV text) in the one-entry form: (csv, "") or (None, why). No cell is recomputed;
    Add_Price, Entry_Style and Entry_Style_Note are left out and Entry_State / Entry_Note / Exit_Rules rewritten."""
    t = parse_csv(text)
    for c in ("Ticker", "Buy_Start", "Stop_Exit"):
        if not t.has(c):
            return None, "not a SIP plan list (no column " + c + ")"
    keep = without_scale_in(t.columns)

    def line(v):
        return ",".join(csv_field(x) for x in v) + "\n"
    out = [line(keep)]
    for r in range(t.size()):
        row = {}
        for k in ("Intraday_Last", "Buy_Start", "Stop_Exit", "Sell_Target_2"):
            if t.has(k) and t.num(r, k) == t.num(r, k):
                row[k] = t.num(r, k)
        for k in ("Entry_State", "Entry_Note"):
            if t.has(k):
                row[k] = t.cell(r, k)
        if t.has("Exit_Rules"):
            s = t.cell(r, "Exit_Rules")
            row["Exit_Rules"] = s.split("; ") if s else []
        single_entry(row)
        cells = []
        for c in keep:
            if c in ("Entry_State", "Entry_Note") and c in row:
                cells.append(row[c])
            elif c == "Exit_Rules" and c in row:
                cells.append("; ".join(row[c]))
            else:
                i = t.index[c]
                cells.append(t.rows[r][i] if i < len(t.rows[r]) else "")
        out.append(line(cells))
    return "".join(out), ""


def dt_frame(keep, legacy=True):
    """legacy: every list column; False: without the scale-in columns"""
    names = DT_CSV_COLUMNS if legacy else without_scale_in(DT_CSV_COLUMNS)
    cols = set(names)
    rows = []
    for r in keep:
        ln = get(r, "Latest_News")
        if isinstance(ln, list):
            text = "; ".join(py_obj_str(x) for x in ln)
        else:
            text = ("nan" if isnan(ln) else py_obj_str(ln)) if truthy(ln) else ""
        a = tox_annotate(r, text)
        o = {}
        for k, v in a.items():
            if k not in cols:
                continue
            o[k] = "; ".join(v) if isinstance(v, list) else v
        rows.append(o)
    return make_table(rows, names)


# ---------------- writing ----------------

def write_public_csv(data, rel, t):
    """the full table to var/internal/<rel>, the scrubbed one to <rel>"""
    return write_file(data + "/var/internal/" + rel, to_csv(t)) and write_file(data + "/" + rel, to_csv(public_table(t)))


LEAD_COLUMNS = ["Ticker", "SIP_Score", "Action", "Direction", "Side", "Close", "Change", "Gap", "RVOL", "ATR_Pct",
                "RSI_14", "ADX_14", "Entry", "Stop", "Target_1", "Target_2", "Risk_Per_Share", "Reasons",
                "Activity_Score", "Setup_Score", "Direction_Score"]


def candidates_table(pre_frame_rows, sorted_rows):
    """sip_candidates.csv: the results frame (lead columns first), TAM_Report dropped, round(4)"""
    cols = columns_of(pre_frame_rows)
    have = set(cols)
    out = [c for c in LEAD_COLUMNS if c in have]
    lead = set(out)
    out += [c for c in cols if c not in lead and c != "TAM_Report"]
    dt = make_table(pre_frame_rows, out)
    t = make_table(sorted_rows, out)
    for i, c in enumerate(t.cols):
        c.dtype = dt.cols[i].dtype
        if c.dtype == pd.FLOAT:
            c.cells = [NAN if v is None else v for v in c.cells]
    round4(t)
    return t


def _screen_col(screen, c, dtypes, ix):
    dt = dtypes.get(c) if isinstance(dtypes, dict) else None
    dt = dt if isinstance(dt, str) else "object"
    col = pd.Column(c, pd.FLOAT if dt.startswith("float") else pd.OBJECT, [])
    for r in ix:
        s = screen.cell(r, c)
        if col.dtype == pd.FLOAT:
            col.cells.append(NAN if not s else strtod_value(s))
        else:
            col.cells.append(None if not s else s)
    return col


def movers_table(screen, dtypes, top, min_change, rounded=True):
    """the screen's rows with Change >= min_change, biggest first, ranked"""
    t = pd.Table()
    if screen.empty() or not screen.has("Change"):
        return t
    ix = [r for r in range(screen.size()) if screen.num(r, "Change") == screen.num(r, "Change") and
          screen.num(r, "Change") >= min_change]
    if not ix:
        return t
    ix.sort(key=lambda r: -screen.num(r, "Change"))
    if len(ix) > top:
        ix = ix[:max(0, top)]
    t.cols.append(pd.Column("Rank", pd.INT, [k + 1 for k in range(len(ix))]))
    for c in screen.columns:
        t.cols.append(_screen_col(screen, c, dtypes, ix))
    t.rows = len(ix)
    if rounded:
        round4(t)
    return t


def screen_table(screen, dtypes, rounded=True):
    """a screen table as pandas holds it: float columns parsed (and rounded), the rest kept as the CSV text"""
    t = pd.Table(rows=screen.size())
    ix = list(range(screen.size()))
    for c in screen.columns:
        t.cols.append(_screen_col(screen, c, dtypes, ix))
    if rounded:
        round4(t)
    return t


def table_rows(t):
    """DataFrame.to_dict('records')"""
    out = [{} for _ in range(t.rows)]
    for c in t.cols:
        for i in range(t.rows):
            out[i][c.name] = c.cells[i]
    return out


_STAMP_RE = re.compile(r"_(\d{8}_\d{6})\.(csv|png|svg|html)$", re.A)


def prune_runs(d, keep):
    """keeps the files of the newest `keep` run stamps in d; older runs' files move to d/history"""
    if keep <= 0 or not os.path.isdir(d):
        return 0
    by = {}
    try:
        names = os.listdir(d)
    except OSError:
        return 0
    for name in names:
        p = os.path.join(d, name)
        m = _STAMP_RE.search(name)
        if m and os.path.isfile(p):
            by.setdefault(m.group(1), []).append(p)
    if len(by) <= keep:
        return 0
    store = os.path.join(d, "history")
    os.makedirs(store, exist_ok=True)
    moved = 0
    for stamp in sorted(by)[:len(by) - keep]:
        for p in by[stamp]:
            try:
                os.rename(p, os.path.join(store, os.path.basename(p)))
                moved += 1
            except OSError:
                pass
    return moved

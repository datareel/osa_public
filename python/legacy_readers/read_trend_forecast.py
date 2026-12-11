#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Python 3 twin of cpp/read_trend_forecast/read_trend_forecast.cpp.

Reads every trend forecast summary CSV file written by squeeze_forecast.py and
alpaca_squeeze_forecast.py:

  <prefix>squeeze_trend_forecast_summary_<YYYYMMDD_HHMMSS>.csv

and, for the HTML reports, the files written next to them by the same run:

  <TICKER>_<prefix>catalysts_<stamp>.csv
  <TICKER>_<prefix>squeeze_forecast_<stamp>.png
  <TICKER>_<prefix>gamma_<stamp>.png

Output:
  default         text ranking of the newest forecast for every ticker
  --csv           the same rows as CSV
  --html          rebuild each run's HTML report, <prefix>trend_report_<stamp>.html
  --html_latest   one HTML report of the newest forecast for every ticker

The stdout, stderr, exit code and every file written are meant to be byte for
byte the same as the C++ program on the same inputs (see
cpp/read_trend_forecast/testdata/run_parity.sh). Stdlib only.

Implementation notes (C++ behavior copied on purpose):
  - All text is handled as bytes (decoded as latin-1), so any input bytes pass
    through unchanged; upper/lower case changes are ASCII only.
  - Strings that the C++ passes through c_str() (file names, strcmp, strtod,
    the printed text lines) are cut at the first NUL byte, as in C.
  - Numbers follow strtod(): leading blanks, hex floats, inf/infinity, NaN is
    treated as missing, overflow gives inf.
  - The sorts are the same insertion sorts as the C++ (stable).
  - Command line switches exit with status 1 for --help and --version too.
"""

import math
import os
import re
import sys

VERSION_STRING = "1.00"
PROGRAM_DESCRIPTION = "Read trend forecast CSV files"
PRODUCED_BY = "DataReel Software Development"
PROGRAM_NAME = "read_trend_forecast"

SUMMARY_MARKER = "squeeze_trend_forecast_summary_"


class Config:
    def __init__(self):
        self.output_csv = 0
        self.output_html = 0
        self.output_html_latest = 0
        self.all_rows = 0
        self.sort_ascending = 0
        self.top_n = 0
        self.sort_column = "Bullish_Score"
        self.outdir = ""
        self.latest_name = "trend_report_latest.html"
        self.table_url = "trend_table.html"
        self.verbose = 0
        self.debug = 0
        self.debug_level = 1


cfg = Config()


# ----------------------------------------------------------- #
# Low level helpers
# ----------------------------------------------------------- #

def out(s):
    """Writes text to stdout (std::cout)."""
    sys.stdout.buffer.write(s.encode("latin-1"))


def err(s):
    """Writes text to stderr (std::cerr, unbuffered)."""
    sys.stdout.flush()
    sys.stderr.buffer.write(s.encode("latin-1"))
    sys.stderr.buffer.flush()


def cstr(s):
    """The string as seen through c_str(): cut at the first NUL."""
    i = s.find("\0")
    return s if i < 0 else s[:i]


def ospath(s):
    return cstr(s).encode("latin-1")


_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_UPPER = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ")


def to_lower(s):
    return s.translate(_LOWER)


def to_upper(s):
    return s.translate(_UPPER)


def strcmp(a, b):
    a, b = cstr(a), cstr(b)
    return -1 if a < b else (1 if a > b else 0)


def to_int(s):
    """atoi(): strtol() clamped to long, then cast to int."""
    m = re.match(r"[ \t\n\v\f\r]*([+-]?[0-9]+)", cstr(s))
    if not m:
        return 0
    v = int(m.group(1))
    v = max(-(1 << 63), min((1 << 63) - 1, v))
    v &= 0xFFFFFFFF
    if v >= 1 << 31:
        v -= 1 << 32
    return v


# ----------------------------------------------------------- #
# File helpers
# ----------------------------------------------------------- #

def is_file(fname):
    p = ospath(fname)
    return os.path.exists(p) and not os.path.isdir(p)


def is_folder(fname):
    return os.path.isdir(ospath(fname))


def exists(name):
    return os.path.exists(ospath(name))


def make_folders(d):
    for i in range(1, len(d) + 1):
        if i < len(d) and d[i] != "/":
            continue
        part = d[:i]
        if exists(part):
            continue
        try:
            os.mkdir(ospath(part), 0o755)
        except (OSError, ValueError):
            return 0
    return 1


def read_whole_file(fname):
    """Returns the file contents as a latin-1 str, or None."""
    if not is_file(fname):
        return None
    try:
        f = open(ospath(fname), "rb")
    except OSError:
        err("ERROR - Cannot open file " + fname + "\n")
        return None
    try:
        with f:
            data = f.read()
    except OSError:
        err("ERROR - Cannot read file " + fname + "\n")
        return None
    return data.decode("latin-1")


def write_whole_file(fname, contents):
    try:
        f = open(ospath(fname), "wb")
    except (OSError, ValueError):
        err("ERROR - Cannot create file " + fname + "\n")
        return 0
    try:
        f.write(contents.encode("latin-1"))
        f.close()
    except OSError:
        err("ERROR - Cannot write file " + fname + "\n")
        return 0
    return 1


def copy_file(src, dst):
    contents = read_whole_file(src)
    if contents is None:
        return 0
    return write_whole_file(dst, contents)


def join_path(d, name):
    if d == "":
        return name
    if d[-1] != "/":
        d += "/"
    return d + name


def split_path(path):
    last = path.rfind("/")
    if last < 0:
        return ".", path
    d = path[:last]
    if d == "":
        d = "/"
    return d, path[last + 1:]


def parse_summary_name(name):
    """Returns (prefix, stamp) or None."""
    pos = name.find(SUMMARY_MARKER)
    if pos < 0:
        return None
    start = pos + len(SUMMARY_MARKER)
    if len(name) != start + 15 + 4:
        return None
    s = name[start:]
    for i in range(15):
        if i == 8:
            if s[i] != "_":
                return None
        elif not ("0" <= s[i] <= "9"):
            return None
    if cstr(s[15:]) != ".csv":
        return None
    return name[:pos], s[:15]


# ----------------------------------------------------------- #
# CSV reading
# ----------------------------------------------------------- #

class CSVRow:
    __slots__ = ("names", "values", "folder", "prefix", "stamp", "summary_file")

    def __init__(self):
        self.names = []
        self.values = []
        self.folder = ""
        self.prefix = ""
        self.stamp = ""
        self.summary_file = ""

    def copy(self):
        r = CSVRow()
        r.names = self.names
        r.values = self.values
        r.folder = self.folder
        r.prefix = self.prefix
        r.stamp = self.stamp
        r.summary_file = self.summary_file
        return r

    def get(self, name):
        name = cstr(name)
        try:
            i = self.names.index(name)
        except ValueError:
            return ""
        if i >= len(self.values):
            return ""
        return self.values[i]


def parse_csv(text):
    records = []
    n = len(text)
    i = 0
    if text.startswith("\xef\xbb\xbf"):
        i = 3
    record = []
    field = []
    in_quotes = False
    field_started = False
    find = text.find
    while i < n:
        c = text[i]
        if in_quotes:
            if c == '"':
                if i + 1 < n and text[i + 1] == '"':
                    field.append('"')
                    i += 2
                    continue
                in_quotes = False
                i += 1
                continue
            j = find('"', i)
            if j < 0:
                j = n
            field.append(text[i:j])
            i = j
            continue
        if c == '"':
            in_quotes = True
            field_started = True
            i += 1
            continue
        if c == ",":
            record.append("".join(field))
            field = []
            field_started = False
            i += 1
            continue
        if c == "\r" or c == "\n":
            if c == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 1
            i += 1
            if record or field_started or field:
                record.append("".join(field))
                records.append(record)
            record = []
            field = []
            field_started = False
            continue
        field.append(c)
        field_started = True
        i += 1
    if record or field_started or field:
        record.append("".join(field))
        records.append(record)
    return records


def read_csv_rows(fname):
    """Returns a list of CSVRow, or None when the file cannot be read."""
    text = read_whole_file(fname)
    if text is None:
        return None
    records = parse_csv(text)
    rows = []
    if not records:
        return rows
    header = records[0]
    for rec in records[1:]:
        row = CSVRow()
        row.names = header
        vals = list(rec)
        while len(vals) < len(header):
            vals.append("")
        row.values = vals
        rows.append(row)
    return rows


# ----------------------------------------------------------- #
# Formatting helpers
# ----------------------------------------------------------- #

_ESC = {ord("&"): "&amp;", ord("<"): "&lt;", ord(">"): "&gt;", ord('"'): "&quot;", ord("'"): "&#x27;"}


def esc(s):
    return s.translate(_ESC)


_NUM_RE = re.compile(
    r"[ \t\n\v\f\r]*([+-]?)"
    r"(?:(0[xX](?:[0-9a-fA-F]+(?:\.[0-9a-fA-F]*)?|\.[0-9a-fA-F]+)(?:[pP][+-]?[0-9]+)?)"
    r"|((?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
    r"|((?i:inf(?:inity)?)))"
    r"[ \t\r\n]*\Z")


def number(s):
    """strtod() of the whole value; None for blanks, junk and NaN."""
    s = cstr(s)
    p = s.lstrip(" \t\r\n")
    if p == "":
        return None
    m = _NUM_RE.match(p)
    if not m:
        return None
    sign, hexpart, decpart, infpart = m.groups()
    if hexpart is not None:
        try:
            v = float.fromhex(hexpart)
        except OverflowError:
            v = math.inf
    elif decpart is not None:
        v = float(decpart)
    else:
        v = math.inf
    if sign == "-":
        v = -v
    return v


def fixed(v, decimals, thousands=0, plus=0):
    if math.isnan(v):
        s = ("-" if math.copysign(1.0, v) < 0 else ("+" if plus else "")) + "nan"
    else:
        s = (("%+.*f" if plus else "%.*f") % (decimals, v))
    s = s[:511]
    if not thousands:
        return s
    i = 0
    sign = ""
    if s[:1] in ("-", "+"):
        sign = s[0]
        i = 1
    j = i
    while j < len(s) and "0" <= s[j] <= "9":
        j += 1
    digits, rest = s[i:j], s[j:]
    grouped = []
    ln = len(digits)
    for k in range(ln):
        grouped.append(digits[k])
        left = ln - k - 1
        if left > 0 and left % 3 == 0:
            grouped.append(",")
    return sign + "".join(grouped) + rest


def money(value):
    v = number(value)
    return "&ndash;" if v is None else fixed(v, 2, 1)


def whole(value):
    v = number(value)
    return "&ndash;" if v is None else fixed(v, 0)


def one_decimal(value):
    v = number(value)
    return "&ndash;" if v is None else fixed(v, 1)


def pct_from_values(v, c):
    if v is None or c is None or c == 0:
        return ""
    change = v / c - 1
    cls = "up" if change > 0 else ("down" if change < 0 else "")
    return '<span class="' + cls + '">' + fixed(change * 100, 1, 0, 1) + "%</span>"


def pct_from(value, close):
    return pct_from_values(number(value), number(close))


def action_class(a):
    if a == "BUY":
        return "buy"
    if a == "SELL":
        return "sell"
    if a == "SHORT SELL":
        return "short"
    return "hold"


def trend_class(t):
    if t == "Bullish":
        return "buy"
    if t == "Bearish":
        return "sell"
    return "hold"


def risk_class(r):
    if r == "High":
        return "sell"
    if r == "Moderate":
        return "warn"
    return "hold"


def badge(text, cls):
    return '<span class="badge ' + cls + '">' + esc(text) + "</span>"


def score_bar(value):
    v = number(value)
    if v is None:
        v = 0.0
    width = 0.0 if v < 0 else (100.0 if v > 100 else v)
    return ('<div class="score" title="Bullish score ' + fixed(v, 0) + ' of 100"><div class="track">'
            '<div class="fill" style="width:' + fixed(width, 0) + '%"></div></div><b>' + fixed(v, 0) + "</b></div>")


def stat(label, value, sub):
    s = '<div class="stat"><div class="label">' + esc(label) + '</div><div class="value">' + value + "</div>"
    if sub:
        s += '<div class="sub">' + sub + "</div>"
    return s + "</div>"


# ----------------------------------------------------------- #
# Report items
# ----------------------------------------------------------- #

class ReportItem:
    def __init__(self):
        self.row = None
        self.catalysts = []
        self.chart_files = []
        self.chart_captions = []


def build_item(row):
    item = ReportItem()
    item.row = row
    ticker = row.get("Ticker")
    name = ticker + "_" + row.prefix + "catalysts_" + row.stamp + ".csv"
    allrows = []
    if is_file(join_path(row.folder, name)):
        allrows = read_csv_rows(join_path(row.folder, name)) or []
    item.catalysts = list(reversed(allrows))[:8]
    suffixes = ("squeeze_forecast_", "gamma_")
    captions = (" trend forecast with price targets", " options open interest and gamma by strike")
    for i in range(2):
        chart = ticker + "_" + row.prefix + suffixes[i] + row.stamp + ".png"
        if not is_file(join_path(row.folder, chart)):
            continue
        item.chart_files.append(chart)
        item.chart_captions.append(ticker + captions[i])
    return item


# ----------------------------------------------------------- #
# HTML report
# ----------------------------------------------------------- #

def ranking_table(items):
    rows = []
    for i, item in enumerate(items):
        r = item.row
        action, trend, close = r.get("Squeeze_Final_Action"), r.get("Trend"), r.get("Close")
        rows.append(
            '<tr><td class="num">' + str(i + 1) + '</td><td><a href="#' + esc(r.get("Ticker")) + '"><b>'
            + esc(r.get("Ticker")) + "</b></a></td>"
            + "<td>" + score_bar(r.get("Bullish_Score")) + "</td>"
            + "<td>" + badge(action, action_class(action)) + "</td>"
            + "<td>" + badge(trend, trend_class(trend)) + "</td>"
            + '<td class="num">' + money(close) + "</td>"
            + '<td class="num">' + money(r.get("Sell_Target_1")) + " " + pct_from(r.get("Sell_Target_1"), close) + "</td>"
            + '<td class="num">' + money(r.get("Buy_Target_1")) + " " + pct_from(r.get("Buy_Target_1"), close) + "</td>"
            + "<td>" + esc(r.get("Options_Bias")) + "</td>"
            + "<td>" + esc(r.get("Gamma_Squeeze_Risk")) + "</td><td>" + esc(r.get("Short_Squeeze_Risk")) + "</td></tr>")
    return ('<div class="tbl-wrap"><table><thead><tr><th class="num">#</th><th>Ticker</th><th>Bullish score</th>'
            '<th>Action</th><th>Trend</th><th class="num">Close</th><th class="num">Sell T1</th>'
            '<th class="num">Buy T1</th><th>Options</th><th>Gamma squeeze</th><th>Short squeeze</th></tr></thead>'
            "<tbody>" + "".join(rows) + "</tbody></table></div>")


TARGET_NAMES = ("Sell target 1", "Sell target 2", "Sell target 3", "Squeeze target 1", "Squeeze target 2",
                "Call wall", "Projected price at trend end", "Stop", "Put wall",
                "Buy target 1", "Buy target 2", "Buy target 3")
TARGET_KEYS = ("Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Squeeze_Target_1", "Squeeze_Target_2",
               "Call_Wall", "Projected_Price_At_End", "Stop", "Put_Wall",
               "Buy_Target_1", "Buy_Target_2", "Buy_Target_3")


def targets_table(r):
    order, values = [], []
    for i in range(12):
        v = number(r.get(TARGET_KEYS[i]))
        if v is not None:
            order.append(i)
            values.append(v)
    n = len(order)
    for i in range(1, n):   # stable insertion sort, highest price first
        o, v, j = order[i], values[i], i - 1
        while j >= 0 and values[j] < v:
            order[j + 1] = order[j]
            values[j + 1] = values[j]
            j -= 1
        order[j + 1] = o
        values[j + 1] = v
    c = number(r.get("Close"))
    body = []
    for i in range(n):
        body.append("<tr><td>" + esc(TARGET_NAMES[order[i]]) + '</td><td class="num">' + fixed(values[i], 2, 1)
                    + '</td><td class="num">' + pct_from_values(values[i], c) + "</td></tr>")
    return ('<table><thead><tr><th>Level</th><th class="num">Price</th><th class="num">From close</th></tr></thead>'
            "<tbody>" + "".join(body) + "</tbody></table>")


PART_LABELS = ("Indicator votes", "Confirmed trend", "Options flow", "Gamma squeeze", "Short squeeze")
PART_KEYS = ("Score_Votes", "Score_Trend", "Score_Options", "Score_Gamma", "Score_Short")
PART_MAX = ("50", "15", "15", "10", "10")


def ticker_card(item):
    r = item.row
    action = r.get("Squeeze_Final_Action")
    if action == "":
        action = r.get("Action")
    remaining = number(r.get("Expected_Remaining_Bars"))
    pc = number(r.get("Put_Call_Volume_Ratio"))
    short_pct = number(r.get("Short_Percent_Of_Float"))
    dtc = number(r.get("Days_To_Cover"))
    move = number(r.get("Implied_Move"))
    adx = number(r.get("ADX_14"))
    if adx is None:
        adx = 0.0
    rsi = number(r.get("RSI_14"))
    if rsi is None:
        rsi = 0.0

    if remaining is not None:
        duration = "~" + fixed(remaining, 0) + " more bars"
        confidence = to_lower(esc(r.get("Confidence")))
        duration_sub = "to " + esc(r.get("Expected_End")) + ", " + confidence + " confidence"
    else:
        duration = "not enough history"
        duration_sub = whole(r.get("Comparable_Runs")) + " comparable past runs"

    parts = []
    for i in range(5):
        parts.append("<tr><td>" + esc(PART_LABELS[i]) + '</td><td class="num">' + one_decimal(r.get(PART_KEYS[i]))
                     + '</td><td class="num">' + PART_MAX[i] + "</td></tr>")
    parts = "".join(parts)

    catalysts = []
    for c in item.catalysts:
        url = c.get("URL")
        catalysts.append('<li><span class="when">' + esc(c.get("Timestamp")) + " &middot; " + esc(c.get("Type"))
                         + " &middot; " + esc(c.get("Tags")) + "</span><br>")
        if url.startswith("http://") or url.startswith("https://"):
            catalysts.append('<a href="' + esc(url) + '" rel="noopener noreferrer" target="_blank">'
                             + esc(c.get("Detail")) + "</a>")
        else:
            catalysts.append(esc(c.get("Detail")))
        catalysts.append("</li>")
    catalysts = "".join(catalysts)
    if catalysts == "":
        catalysts = "<li>None found</li>"

    charts = []
    for i in range(len(item.chart_files)):
        src, alt = esc(item.chart_files[i]), esc(item.chart_captions[i])
        charts.append('<figure><a href="' + src + '" target="_blank"><img src="' + src + '" alt="' + alt
                      + '" loading="lazy"></a><figcaption>' + alt + "</figcaption></figure>")
    charts = "".join(charts)

    trend, gamma_risk, short_risk = r.get("Trend"), r.get("Gamma_Squeeze_Risk"), r.get("Short_Squeeze_Risk")
    big = "big " + action_class(action)

    o = ['\n<section class="card" id="', esc(r.get("Ticker")), '">\n',
         '  <div class="card-head">\n',
         '    <div class="left"><h2>', esc(r.get("Ticker")), '</h2><span class="price">', money(r.get("Close")), "</span>\n",
         '      <span class="asof">as of ', esc(r.get("As_Of")), " &middot; ", esc(r.get("Interval")),
         " bars &middot; ", esc(r.get("Source")), "</span></div>\n",
         '    <div class="left">', badge(action, big), score_bar(r.get("Bullish_Score")), "</div>\n",
         "  </div>\n",
         '  <p class="reason">', esc(r.get("Reason"))]
    if r.get("Options_Note") != "":
        o += ["; ", esc(r.get("Options_Note"))]
    if r.get("Squeeze_Note") != "":
        o += ["; ", esc(r.get("Squeeze_Note"))]
    o += ["</p>\n\n", "  <h3>Trend</h3>\n", '  <div class="stats">\n']
    sub = "for " + whole(r.get("Trend_Age_Bars")) + " bars"
    o += ["    ", stat("Trend", badge(trend, trend_class(trend)), sub), "\n"]
    o += ["    ", stat("Expected to last", duration, duration_sub), "\n"]
    value = whole(r.get("Score")) + " of 7"
    sub = "ADX " + fixed(adx, 1) + ", RSI " + fixed(rsi, 1)
    o += ["    ", stat("Indicator score", value, sub), "\n"]
    sub = "options: " + esc(r.get("Options_Confirmation"))
    o += ["    ", stat("Technical action", esc(r.get("Technical_Action")), sub), "\n"]
    o += ["  </div>\n\n", '  <div class="grid">\n',
          "    <div><h3>Price targets</h3>", targets_table(r), "</div>\n",
          "    <div>\n", "      <h3>Options, gamma and short interest</h3>\n", '      <div class="stats">\n']
    sub = ("put/call volume " + fixed(pc, 2)) if pc is not None else ""
    o += ["        ", stat("Options bias", esc(r.get("Options_Bias")), sub), "\n"]
    if move is not None:
        value = "&plusmn;" + fixed(move, 2, 1)
        sub = "by " + esc(r.get("Implied_Move_Expiration"))
    else:
        value = "&ndash;"
        sub = ""
    o += ["        ", stat("Implied move", value, sub), "\n"]
    sub = "score " + whole(r.get("Gamma_Squeeze_Score")) + " of 5"
    o += ["        ", stat("Gamma squeeze", badge(gamma_risk, risk_class(gamma_risk)), sub), "\n"]
    sub = "score " + whole(r.get("Short_Squeeze_Score")) + " of 6"
    o += ["        ", stat("Short squeeze", badge(short_risk, risk_class(short_risk)), sub), "\n"]
    value = (fixed(short_pct * 100, 1) + "%") if short_pct is not None else "&ndash;"
    sub = (fixed(dtc, 1) + " days to cover") if dtc is not None else ""
    o += ["        ", stat("Short % of float", value, sub), "\n"]
    value = esc(r.get("Next_Earnings"))
    if value == "":
        value = "&ndash;"
    o += ["        ", stat("Next earnings", value, ""), "\n"]
    o += ["      </div>\n", "      <h3>Bullish score parts</h3>\n",
          '      <table><thead><tr><th>Part</th><th class="num">Points</th><th class="num">Max</th></tr></thead><tbody>',
          parts, "</tbody></table>\n",
          "    </div>\n", "  </div>\n\n",
          "  <h3>Recent catalysts</h3>\n",
          '  <ul class="catalysts">', catalysts, "</ul>\n\n",
          "  <h3>Charts</h3>\n",
          '  <div class="charts">', charts, "</div>\n",
          "</section>"]
    return "".join(o)


def report_page(items, generated):
    cards = "".join(ticker_card(item) for item in items)
    n = len(items)
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            "<title>Trend Forecast Report</title>\n"
            "<style>" + REPORT_CSS + "</style>\n"
            "</head>\n<body>\n<header class=\"page\">\n"
            "  <h1>Trend forecast report</h1>\n"
            "  <p>Generated " + esc(generated) + " &middot; " + str(n) + " ticker" + ("s" if n != 1 else "")
            + ", ranked from most to least bullish</p>\n"
            "  <div class=\"toplinks\"><a href=\"" + esc(cfg.table_url) + "\">Open the sortable table of all runs</a></div>\n"
            "</header>\n<main>\n"
            "  <section class=\"card\"><h2>Ranking</h2>" + ranking_table(items) + "</section>\n"
            "  " + cards + "\n"
            "</main>\n<footer>\n"
            "  <p><b>Bullish score</b> (0&ndash;100): indicator votes up to 50, confirmed trend up to 15, options flow up to 15,\n"
            "  gamma squeeze up to 10, short squeeze up to 10. Trend durations are estimated from this ticker's own past trends.\n"
            "  Options, catalysts and short interest are snapshots taken when the report was generated; short interest is reported\n"
            "  twice a month and can be weeks old.</p>\n"
            "  <p>This report is a rules based estimate from public market data. It is not financial advice.</p>\n"
            "</footer>\n</body>\n</html>\n")


# ----------------------------------------------------------- #
# Sorting (the same insertion sorts as the C++)
# ----------------------------------------------------------- #

def score_of(r):
    v = number(r.get("Bullish_Score"))
    return -1.0 if v is None else v


def sort_by_score(rows):
    keys = [score_of(r) for r in rows]
    for i in range(1, len(rows)):
        x, v, j = rows[i], keys[i], i - 1
        while j >= 0 and keys[j] < v:
            rows[j + 1] = rows[j]
            keys[j + 1] = keys[j]
            j -= 1
        rows[j + 1] = x
        keys[j + 1] = v


def compare_rows(a, b):
    va, vb = a.get(cfg.sort_column), b.get(cfg.sort_column)
    blank_a, blank_b = va == "", vb == ""
    if blank_a or blank_b:
        return 0 if blank_a == blank_b else (1 if blank_a else -1)
    na, nb = number(va), number(vb)
    if na is not None and nb is not None:
        result = -1 if na < nb else (1 if na > nb else 0)
    else:
        result = strcmp(to_lower(va), to_lower(vb))
    return result if cfg.sort_ascending else -result


def sort_by_column(rows):
    for i in range(1, len(rows)):
        x, j = rows[i], i - 1
        while j >= 0 and compare_rows(rows[j], x) > 0:
            rows[j + 1] = rows[j]
            j -= 1
        rows[j + 1] = x


# ----------------------------------------------------------- #
# Output
# ----------------------------------------------------------- #

def csv_field(s):
    if not any(ch in s for ch in ",\"\n\r"):
        return s
    return '"' + s.replace('"', '""') + '"'


def print_csv(rows, n):
    columns = []
    seen = set()
    for i in range(n):
        for name in rows[i].names:
            key = cstr(name)
            # columns.Index(name.c_str()): a name is new when no listed column equals its C string
            if key in seen:
                continue
            seen.add(name)
            columns.append(name)
    line = "Rank"
    for column in columns:
        line += "," + csv_field(column)
    line += ",Summary_File"
    out(cstr(line) + "\n")
    for i in range(n):
        parts = [str(i + 1)]
        for column in columns:
            parts.append(csv_field(rows[i].get(column)))
        parts.append(csv_field(rows[i].summary_file))
        out(cstr(",".join(parts)) + "\n")


def pad(s, width, right=0):
    fill = " " * max(0, width - len(s))
    return fill + s if right else s + fill


def plain(value, decimals):
    v = number(value)
    return "-" if v is None else fixed(v, decimals)


def print_text(rows, n):
    line = (pad("#", 4, 1) + " " + pad("Ticker", 8) + pad("Score", 6, 1) + "  " + pad("Action", 11) + pad("Trend", 9)
            + pad("Age", 5, 1) + pad("Close", 11, 1) + pad("Sell T1", 11, 1) + pad("Buy T1", 11, 1) + pad("Stop", 11, 1)
            + "  " + pad("Options", 12) + pad("Gamma", 12) + pad("Short", 12) + "As of")
    out(cstr(line) + "\n")
    for i in range(n):
        r = rows[i]
        line = (pad(str(i + 1), 4, 1) + " " + pad(r.get("Ticker"), 8) + pad(plain(r.get("Bullish_Score"), 1), 6, 1) + "  "
                + pad(r.get("Squeeze_Final_Action"), 11) + pad(r.get("Trend"), 9) + pad(plain(r.get("Trend_Age_Bars"), 0), 5, 1)
                + pad(plain(r.get("Close"), 2), 11, 1) + pad(plain(r.get("Sell_Target_1"), 2), 11, 1)
                + pad(plain(r.get("Buy_Target_1"), 2), 11, 1) + pad(plain(r.get("Stop"), 2), 11, 1) + "  "
                + pad(r.get("Options_Bias"), 12) + pad(r.get("Gamma_Squeeze_Risk"), 12) + pad(r.get("Short_Squeeze_Risk"), 12)
                + r.get("As_Of"))
        out(cstr(line) + "\n")


def copy_charts(items, dest):
    for item in items:
        for chart in item.chart_files:
            src = join_path(item.row.folder, chart)
            dst = join_path(dest, chart)
            if src == dst:
                continue
            if not copy_file(src, dst):
                err("WARNING - Could not copy chart " + src + "\n")


def write_report(rows, dest_dir, file_name, generated):
    ptrs = list(rows)
    sort_by_score(ptrs)
    items = [build_item(r) for r in ptrs]
    if dest_dir != "" and not exists(dest_dir):
        make_folders(dest_dir)
    copy_charts(items, dest_dir)
    path = join_path(dest_dir, file_name)
    ok = write_whole_file(path, report_page(items, generated))
    if ok:
        err("HTML report written: " + path + "\n")
    return ok


# ----------------------------------------------------------- #
# Input discovery
# ----------------------------------------------------------- #

def add_summary_file(files, path):
    d, name = split_path(path)
    parsed = parse_summary_name(name)
    if parsed is None:
        err("WARNING - Not a trend forecast summary file name: " + path + "\n")
        return
    prefix, stamp = parsed
    f = CSVRow()
    f.folder, f.prefix, f.stamp, f.summary_file = d, prefix, stamp, name
    pos = 0
    while pos < len(files):
        node = files[pos]
        if node.folder == d and node.summary_file == name:
            return
        if strcmp(node.stamp, stamp) > 0:
            break
        pos += 1
    files.insert(pos, f)


def scan_folder(files, d):
    try:
        names = os.listdir(ospath(d))
    except (OSError, ValueError):
        err("ERROR - Cannot open folder " + d + "\n")
        return
    for raw in names:
        name = raw.decode("latin-1")
        if parse_summary_name(name) is not None:
            add_summary_file(files, join_path(d, name))


# ----------------------------------------------------------- #
# Command line
# ----------------------------------------------------------- #

def version_message():
    out("\n")
    out(PROGRAM_DESCRIPTION + " version " + VERSION_STRING + "\n")
    out("Produced by: " + PRODUCED_BY + "\n")
    out("\n")


HELP_LINES = (
    "Usage: " + PROGRAM_NAME + " [args] [folder or summary CSV ...]",
    "Reads every *squeeze_trend_forecast_summary_YYYYMMDD_HHMMSS.csv file in the given",
    "folders (default: current folder) and lists the newest forecast for every ticker,",
    "most bullish first.",
    "args: ",
    "     --help                Print help message and exit",
    "     --version             Print version number and exit",
    "     --debug               Enable debug mode default level --debug=1",
    "     --verbose             Turn on verbose messaging to stderr",
    "     --csv                 Output CSV instead of a text table",
    "     --all                 List every row of every file, not only the newest per ticker",
    "     --sortby=COLUMN       Sort by any CSV column (default Bullish_Score, descending)",
    "     --ascending           Sort ascending instead of descending",
    "     --top=N               Only list the first N rows",
    "     --html                Rebuild each run's HTML report (same as trend_report.py)",
    "     --html_latest[=NAME]  Write one HTML report of the newest forecast per ticker",
    "                           (default name trend_report_latest.html)",
    "     --outdir=DIR          Folder for the HTML reports (default: the CSV folder);",
    "                           charts are copied there",
    "     --table_url=URL       Link to the sortable table page (default trend_table.html)",
    "",
)


def help_message():
    for line in HELP_LINES:
        out(line + "\n")


def split_equal_arg(arg):
    """Returns (name, value, has_equal) like SplitEqualArg()."""
    eq = arg.find("=")
    if eq < 0:
        return arg, "", False
    value = arg[eq + 1:]
    value = value.lstrip(" ").rstrip(" ")
    value = value.lstrip('"').rstrip('"')
    value = value.lstrip("'").rstrip("'")
    return arg[:eq], value, True


def process_dash_dash_arg(arg):
    arg, equal_arg, has_equal = split_equal_arg(arg)
    arg = to_lower(arg)
    valid = 0
    if arg == "help" or arg == "?":
        help_message()
        return 0
    if arg == "version" or arg == "ver":
        version_message()
        return 0
    if arg == "debug":
        cfg.debug = 1
        if equal_arg != "":
            cfg.debug_level = to_int(equal_arg)
        valid = 1
    if arg == "verbose":
        cfg.verbose = 1
        valid = 1
    if arg == "csv":
        cfg.output_csv = 1
        valid = 1
    if arg == "all":
        cfg.all_rows = 1
        valid = 1
    if arg == "ascending":
        cfg.sort_ascending = 1
        valid = 1
    if arg == "html":
        cfg.output_html = 1
        valid = 1
    if arg == "html_latest":
        cfg.output_html_latest = 1
        if equal_arg != "":
            cfg.latest_name = equal_arg
        valid = 1
    if arg in ("sortby", "top", "outdir", "table_url"):
        if not has_equal or equal_arg == "":
            out("ERROR - The " + arg + " switch requires an input argument\n")
            return 0
        if arg == "sortby":
            cfg.sort_column = equal_arg
        if arg == "top":
            cfg.top_n = to_int(equal_arg)
        if arg == "outdir":
            cfg.outdir = equal_arg
        if arg == "table_url":
            cfg.table_url = equal_arg
        valid = 1
    if not valid:
        out("Error unknown command line switch --" + arg + "\n")
    return valid


def process_args(argv):
    """ProcessArgs(): every switch in argv, in order; 0 means exit."""
    for a in argv:
        if a[:1] != "-":
            continue
        sw = a[1:2]
        if sw == "?":
            help_message()
            return 0
        if sw == "-":
            if not process_dash_dash_arg(a[2:].lstrip("-")):
                return 0
            continue
        out("Error unknown command line switch " + a + "\n")
        return 0
    return 1


def main(argv):
    inputs = []
    processed = False
    for a in argv:
        if a == "":
            continue
        if a[0] == "-":
            # The C++ runs ProcessArgs over every argument each time it sees a
            # switch; the settings are the same each time, so once is enough.
            if not processed:
                if not process_args(argv):
                    return 1
                processed = True
        else:
            inputs.append(a)
    if not inputs:
        inputs.append(".")

    files = []
    for i in inputs:
        if is_folder(i):
            scan_folder(files, i)
        elif is_file(i):
            add_summary_file(files, i)
        else:
            err("ERROR - No such file or folder: " + i + "\n")
    if not files:
        err("ERROR - No squeeze_trend_forecast_summary CSV files found\n")
        return 1

    all_list, latest = [], []
    latest_keys = []
    newest_generated = ""
    num_files = 0
    for f in files:
        path = join_path(f.folder, f.summary_file)
        rows = read_csv_rows(path)
        if rows is None:
            continue
        num_files += 1
        if cfg.verbose:
            err("Read " + path + "\n")
        for r in rows:
            r.folder, r.prefix, r.stamp, r.summary_file = f.folder, f.prefix, f.stamp, f.summary_file
            all_list.append(r.copy())
            ticker, generated = to_upper(r.get("Ticker")), r.get("Generated")
            if ticker == "":
                continue
            if strcmp(generated, newest_generated) > 0:
                newest_generated = generated
            k = 0
            while k < len(latest):
                if latest_keys[k] == ticker:
                    break
                k += 1
            if k == len(latest):
                latest.append(r.copy())
                latest_keys.append(ticker)
            elif strcmp(generated, latest[k].get("Generated")) >= 0:
                latest[k] = r.copy()
                latest_keys[k] = to_upper(r.get("Ticker"))
        if cfg.output_html:
            name = f.prefix + "trend_report_" + f.stamp + ".html"
            generated = rows[0].get("Generated") if rows else ""
            dest = f.folder if cfg.outdir == "" else cfg.outdir
            write_report(rows, dest, name, generated)
    err("Read " + str(num_files) + " summary file" + ("" if num_files == 1 else "s") + "\n")

    if cfg.output_html_latest:
        dest = files[0].folder if cfg.outdir == "" else cfg.outdir
        write_report(latest, dest, cfg.latest_name, newest_generated)

    ptrs = list(all_list if cfg.all_rows else latest)
    sort_by_score(ptrs)
    if not (cfg.sort_column == "Bullish_Score" and not cfg.sort_ascending):
        sort_by_column(ptrs)
    n = len(ptrs)
    if 0 < cfg.top_n < n:
        n = cfg.top_n

    if cfg.output_csv:
        print_csv(ptrs, n)
    elif not cfg.output_html and not cfg.output_html_latest:
        print_text(ptrs, n)
    return 0


# ----------------------------------------------------------- #
# Report style sheet: a copy of REPORT_CSS in the C++ program
# ----------------------------------------------------------- #
REPORT_CSS = r'''
:root {
  color-scheme: light;
  --bg: #f6f5f1; --surface: #fcfcfb; --surface-2: #f0efea; --border: #e2e0d8;
  --text: #0b0b0b; --text-2: #52514e; --muted: #8a8880;
  --accent: #2a78d6; --up: #0b7a0b; --down: #c0392b;
  --buy-bg: #e3f4e3; --buy-fg: #0b6b0b; --sell-bg: #fbe5e3; --sell-fg: #b03228;
  --short-bg: #f6d7d3; --short-fg: #8e1f16; --hold-bg: #ecebe6; --hold-fg: #4a4945;
  --warn-bg: #fdf0d5; --warn-fg: #8a5a00; --bar: #2a78d6; --bar-track: #e6e4dd;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --bg: #121211; --surface: #1a1a19; --surface-2: #232321; --border: #33322f;
    --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86;
    --accent: #3987e5; --up: #4cc04c; --down: #ef6b5e;
    --buy-bg: #163a16; --buy-fg: #7fdc7f; --sell-bg: #42201c; --sell-fg: #f19a90;
    --short-bg: #52221c; --short-fg: #ffb3a8; --hold-bg: #2b2b29; --hold-fg: #c3c2b7;
    --warn-bg: #3f3115; --warn-fg: #f0c060; --bar: #3987e5; --bar-track: #33322f;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
       font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
a { color: var(--accent); }
header.page { padding: 28px 16px 8px; max-width: 1200px; margin: 0 auto; }
header.page h1 { margin: 0 0 4px; font-size: 26px; }
header.page p { margin: 0; color: var(--text-2); }
main { max-width: 1200px; margin: 0 auto; padding: 8px 16px 40px; }
section.card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
               padding: 20px; margin: 18px 0; }
h2 { margin: 0; font-size: 22px; }
h3 { margin: 18px 0 8px; font-size: 15px; color: var(--text-2); text-transform: uppercase; letter-spacing: .04em; }
.card-head { display: flex; flex-wrap: wrap; gap: 12px 20px; align-items: center; justify-content: space-between; }
.card-head .left { display: flex; flex-wrap: wrap; gap: 10px; align-items: baseline; }
.price { font-size: 22px; font-weight: 600; font-variant-numeric: tabular-nums; }
.asof { color: var(--muted); font-size: 13px; }
.badge { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 13px; font-weight: 600; white-space: nowrap; }
.badge.buy { background: var(--buy-bg); color: var(--buy-fg); }
.badge.sell { background: var(--sell-bg); color: var(--sell-fg); }
.badge.short { background: var(--short-bg); color: var(--short-fg); }
.badge.hold { background: var(--hold-bg); color: var(--hold-fg); }
.badge.warn { background: var(--warn-bg); color: var(--warn-fg); }
.badge.big { font-size: 16px; padding: 4px 14px; }
.score { display: flex; align-items: center; gap: 8px; min-width: 180px; }
.score .track { flex: 1; height: 8px; background: var(--bar-track); border-radius: 4px; overflow: hidden; }
.score .fill { height: 100%; background: var(--bar); border-radius: 4px; }
.score b { font-variant-numeric: tabular-nums; min-width: 36px; text-align: right; }
.reason { margin: 12px 0 0; color: var(--text-2); }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }
.stat { background: var(--surface-2); border-radius: 8px; padding: 10px 12px; }
.stat .label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }
.stat .value { font-size: 17px; font-weight: 600; font-variant-numeric: tabular-nums; }
.stat .sub { color: var(--text-2); font-size: 13px; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { padding: 6px 10px; text-align: left; border-bottom: 1px solid var(--border); }
th { color: var(--text-2); font-weight: 600; font-size: 13px; }
td.num, th.num { text-align: right; white-space: nowrap; }
.up { color: var(--up); } .down { color: var(--down); }
.tbl-wrap { overflow-x: auto; }
ul.catalysts { margin: 0; padding-left: 18px; }
ul.catalysts li { margin: 3px 0; }
ul.catalysts .when { color: var(--muted); font-size: 13px; }
figure { margin: 0; }
figure img { width: 100%; height: auto; border: 1px solid var(--border); border-radius: 8px; background: #fff; }
figcaption { color: var(--muted); font-size: 13px; margin-top: 4px; }
.charts { display: grid; grid-template-columns: 1fr; gap: 16px; margin-top: 8px; }
.toplinks { margin-top: 10px; display: flex; flex-wrap: wrap; gap: 16px; }
footer { max-width: 1200px; margin: 0 auto; padding: 0 16px 40px; color: var(--muted); font-size: 13px; }
@media (max-width: 640px) { section.card { padding: 14px; } .price { font-size: 19px; } }
'''


def run():
    argv = [os.fsencode(a).decode("latin-1") for a in sys.argv[1:]]
    try:
        status = main(argv)
        sys.stdout.flush()
    except BrokenPipeError:
        try:
            sys.stdout = None
        except Exception:
            pass
        status = 1
    return status


if __name__ == "__main__":
    sys.exit(run())

#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Read Finviz CSV file: Python 3 twin of cpp/read_finviz_stocks_list.

Reads every Finviz screener table (Overview, Valuation, Financial,
Ownership, Performance and Technical) written by finvizfinance, Finviz
Elite, a raw Elite export or the old free Finviz CSV, and prints a
listing, a CSV table or an HTML table. Several files are joined by
ticker.

This program is meant to give the same stdout, stderr and exit code as
the C++ read_finviz_stocks_list version 3.00, byte for byte, on the
same command line. All text is handled as bytes (decoded as latin-1),
like the C++ std::string, so sorting and character classes are the
same as the C++ in the C locale. Standard library only.
"""

import os
import re
import stat
import sys

VERSION_STRING = "3.00"
PROGRAM_DESCRIPTION = "Read Finviz Data File"
PRODUCED_BY = "DataReel Software Development"
SERVICE_NAME = "finviz_data_read"
PROGRAM_NAME = SERVICE_NAME

# Column kinds, same order as the C++ FvColumnKind enum
FV_TEXT, FV_NUMBER, FV_PERCENT, FV_PRICE, FV_DOLLARS, FV_SHARES, FV_AUTO = range(7)
KIND_NAMES = ["text", "number", "percent", "price", "dollars", "shares", "auto"]

# key, label, kind, export_scale, aliases
COLUMN_DEFS = [
    ("ticker", "Ticker", FV_TEXT, 1, "Ticker|Symbol"),
    ("company", "Company", FV_TEXT, 1, "Company|Company Name"),
    ("sector", "Sector", FV_TEXT, 1, "Sector"),
    ("industry", "Industry", FV_TEXT, 1, "Industry"),
    ("country", "Country", FV_TEXT, 1, "Country"),
    ("market_cap", "Market Cap", FV_DOLLARS, 1e6, "Market Cap|Market Cap.|Market Capitalization"),
    ("pe", "P/E", FV_NUMBER, 1, "P/E|PE|Price/Earnings"),
    ("fwd_pe", "Fwd P/E", FV_NUMBER, 1, "Fwd P/E|Forward P/E"),
    ("peg", "PEG", FV_NUMBER, 1, "PEG"),
    ("ps", "P/S", FV_NUMBER, 1, "P/S|Price/Sales"),
    ("pb", "P/B", FV_NUMBER, 1, "P/B|Price/Book"),
    ("pc", "P/C", FV_NUMBER, 1, "P/C|P/Cash|Price/Cash"),
    ("pfcf", "P/FCF", FV_NUMBER, 1, "P/FCF|P/Free Cash Flow|Price/Free Cash Flow"),
    ("eps", "EPS", FV_NUMBER, 1, "EPS|EPS (ttm)"),
    ("eps_this_y", "EPS this Y", FV_PERCENT, 1, "EPS this Y|EPS growth this year"),
    ("eps_next_y", "EPS next Y", FV_PERCENT, 1, "EPS next Y|EPS growth next year"),
    ("eps_past_5y", "EPS past 5Y", FV_PERCENT, 1, "EPS past 5Y|EPS growth past 5 years"),
    ("eps_next_5y", "EPS next 5Y", FV_PERCENT, 1, "EPS next 5Y|EPS growth next 5 years"),
    ("sales_past_5y", "Sales past 5Y", FV_PERCENT, 1, "Sales past 5Y|Sales growth past 5 years"),
    ("eps_qq", "EPS Q/Q", FV_PERCENT, 1, "EPS Q/Q|EPS growth quarter over quarter"),
    ("sales_qq", "Sales Q/Q", FV_PERCENT, 1, "Sales Q/Q|Sales growth quarter over quarter"),
    ("dividend", "Dividend", FV_PERCENT, 1, "Dividend|Dividend %|Dividend Yield"),
    ("payout_ratio", "Payout Ratio", FV_PERCENT, 1, "Payout Ratio"),
    ("roa", "ROA", FV_PERCENT, 1, "ROA|Return on Assets"),
    ("roe", "ROE", FV_PERCENT, 1, "ROE|Return on Equity"),
    ("roi", "ROI", FV_PERCENT, 1, "ROI|ROIC|Return on Investment|Return on Invested Capital"),
    ("curr_r", "Curr R", FV_NUMBER, 1, "Curr R|Current Ratio"),
    ("quick_r", "Quick R", FV_NUMBER, 1, "Quick R|Quick Ratio"),
    ("lt_debt_eq", "LTDebt/Eq", FV_NUMBER, 1, "LTDebt/Eq|LT Debt/Equity|Long Term Debt/Equity"),
    ("debt_eq", "Debt/Eq", FV_NUMBER, 1, "Debt/Eq|Total Debt/Equity"),
    ("gross_m", "Gross M", FV_PERCENT, 1, "Gross M|Gross Margin"),
    ("oper_m", "Oper M", FV_PERCENT, 1, "Oper M|Operating Margin"),
    ("profit_m", "Profit M", FV_PERCENT, 1, "Profit M|Profit Margin|Net Profit Margin"),
    ("earnings", "Earnings", FV_TEXT, 1, "Earnings|Earnings Date"),
    ("outstanding", "Outstanding", FV_SHARES, 1e6, "Outstanding|Shares Outstanding"),
    ("float", "Float", FV_SHARES, 1e6, "Float|Shares Float"),
    ("insider_own", "Insider Own", FV_PERCENT, 1, "Insider Own|Insider Ownership"),
    ("insider_trans", "Insider Trans", FV_PERCENT, 1, "Insider Trans|Insider Transactions"),
    ("inst_own", "Inst Own", FV_PERCENT, 1, "Inst Own|Institutional Ownership"),
    ("inst_trans", "Inst Trans", FV_PERCENT, 1, "Inst Trans|Institutional Transactions"),
    ("short_float", "Short Float", FV_PERCENT, 1, "Short Float|Float Short|Short Float %"),
    ("short_ratio", "Short Ratio", FV_NUMBER, 1, "Short Ratio"),
    ("short_interest", "Short Interest", FV_SHARES, 1e6, "Short Interest"),
    ("avg_volume", "Avg Volume", FV_SHARES, 1e3, "Avg Volume|Average Volume"),
    ("perf_week", "Perf Week", FV_PERCENT, 1, "Perf Week|Performance (Week)"),
    ("perf_month", "Perf Month", FV_PERCENT, 1, "Perf Month|Performance (Month)"),
    ("perf_quart", "Perf Quart", FV_PERCENT, 1, "Perf Quart|Performance (Quarter)"),
    ("perf_half", "Perf Half", FV_PERCENT, 1, "Perf Half|Performance (Half Year)"),
    ("perf_year", "Perf Year", FV_PERCENT, 1, "Perf Year|Performance (Year)"),
    ("perf_ytd", "Perf YTD", FV_PERCENT, 1, "Perf YTD|Performance (YTD)|Performance (Year To Date)"),
    ("volatility_w", "Volatility W", FV_PERCENT, 1, "Volatility W|Volatility (Week)"),
    ("volatility_m", "Volatility M", FV_PERCENT, 1, "Volatility M|Volatility (Month)"),
    ("recom", "Recom", FV_NUMBER, 1, "Recom|Analyst Recom"),
    ("rel_volume", "Rel Volume", FV_NUMBER, 1, "Rel Volume|Relative Volume"),
    ("beta", "Beta", FV_NUMBER, 1, "Beta"),
    ("atr", "ATR", FV_NUMBER, 1, "ATR|ATR (14)|Average True Range"),
    ("sma20", "SMA20", FV_PERCENT, 1, "SMA20|20-Day Simple Moving Average"),
    ("sma50", "SMA50", FV_PERCENT, 1, "SMA50|50-Day Simple Moving Average"),
    ("sma200", "SMA200", FV_PERCENT, 1, "SMA200|200-Day Simple Moving Average"),
    ("high_50d", "50D High", FV_PERCENT, 1, "50D High|50-Day High"),
    ("low_50d", "50D Low", FV_PERCENT, 1, "50D Low|50-Day Low"),
    ("high_52w", "52W High", FV_PERCENT, 1, "52W High|52-Week High"),
    ("low_52w", "52W Low", FV_PERCENT, 1, "52W Low|52-Week Low"),
    ("range_52w", "52W Range", FV_TEXT, 1, "52W Range|52-Week Range"),
    ("rsi", "RSI", FV_NUMBER, 1, "RSI|RSI (14)|Relative Strength Index (14)"),
    ("target_price", "Target Price", FV_PRICE, 1, "Target Price"),
    ("price", "Price", FV_PRICE, 1, "Price|Last|Close"),
    ("change", "Change", FV_PERCENT, 1, "Change|Change %|Chg"),
    ("change_open", "Change from Open", FV_PERCENT, 1, "from Open|Change from Open|Change from Open %"),
    ("gap", "Gap", FV_PERCENT, 1, "Gap"),
    ("volume", "Volume", FV_SHARES, 1, "Volume"),
]

# name, columns, signature, output
TABLE_DEFS = [
    ("overview",
     "ticker,company,sector,industry,country,market_cap,pe,price,change,volume",
     "company,sector,industry,country",
     "volume,change,price,market_cap,pe,country,company,sector,industry"),
    ("valuation",
     "ticker,market_cap,pe,fwd_pe,peg,ps,pb,pc,pfcf,eps_this_y,eps_next_y,eps_past_5y,eps_next_5y,sales_past_5y,price,change,volume",
     "fwd_pe,peg,ps,pb,pc,pfcf,eps_this_y,eps_next_y,eps_past_5y,eps_next_5y,sales_past_5y",
     "price,change,volume,market_cap,pe,fwd_pe,peg,ps,pb,pc,pfcf,eps,eps_this_y,eps_next_y,eps_past_5y,eps_next_5y,sales_past_5y,eps_qq,sales_qq"),
    ("financial",
     "ticker,market_cap,dividend,roa,roe,roi,curr_r,quick_r,lt_debt_eq,debt_eq,gross_m,oper_m,profit_m,earnings,price,change,volume",
     "dividend,roa,roe,roi,curr_r,quick_r,lt_debt_eq,debt_eq,gross_m,oper_m,profit_m,earnings",
     "price,change,volume,market_cap,dividend,payout_ratio,roa,roe,roi,curr_r,quick_r,lt_debt_eq,debt_eq,gross_m,oper_m,profit_m,earnings"),
    ("ownership",
     "ticker,market_cap,outstanding,float,insider_own,insider_trans,inst_own,inst_trans,short_float,short_ratio,avg_volume,price,change,volume",
     "outstanding,float,insider_own,insider_trans,inst_own,inst_trans,short_float,short_ratio",
     "price,change,volume,avg_volume,market_cap,outstanding,float,insider_own,insider_trans,inst_own,inst_trans,short_float,short_ratio,short_interest"),
    ("performance",
     "ticker,perf_week,perf_month,perf_quart,perf_half,perf_year,perf_ytd,volatility_w,volatility_m,recom,avg_volume,rel_volume,price,change,volume",
     "perf_week,perf_month,perf_quart,perf_half,perf_year,perf_ytd,volatility_w,volatility_m,recom",
     "price,change,volume,avg_volume,rel_volume,perf_week,perf_month,perf_quart,perf_half,perf_year,perf_ytd,volatility_w,volatility_m,recom"),
    ("technical",
     "ticker,beta,atr,sma20,sma50,sma200,high_52w,low_52w,rsi,price,change,change_open,gap,volume",
     "beta,atr,sma20,sma50,sma200,high_52w,low_52w,rsi,change_open,gap",
     "price,change,volume,change_open,gap,atr,beta,rsi,sma20,sma50,sma200,high_50d,low_50d,high_52w,low_52w,range_52w"),
]

SRC_AUTO, SRC_FINVIZFINANCE, SRC_ELITE, SRC_ELITE_EXPORT, SRC_FINVIZ = range(5)
SOURCE_NAMES = ["auto", "finvizfinance", "elite", "elite_export", "finviz"]


# --------------------------------------------------------------
# C library emulation (C locale, bytes as latin-1 characters)
# --------------------------------------------------------------
_C_SPACE = " \t\n\v\f\r"


def c_isspace(c):
    return c in _C_SPACE


def c_isalnum(c):
    return ("0" <= c <= "9") or ("a" <= c <= "z") or ("A" <= c <= "Z")


def c_tolower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def c_toupper(s):
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in s)


_DEC_RE = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_HEX_RE = re.compile(r"([+-]?)0[xX]((?:[0-9a-fA-F]+\.?[0-9a-fA-F]*|\.[0-9a-fA-F]+))((?:[pP][+-]?[0-9]+)?)")
_INF_RE = re.compile(r"([+-]?)(?:infinity|inf)", re.IGNORECASE)
_NAN_RE = re.compile(r"([+-]?)nan(?:\([0-9A-Za-z_]*\))?", re.IGNORECASE)


def c_strtod(s):
    """strtod(): returns (value, number of characters used); 0 used if none."""
    i = 0
    while i < len(s) and c_isspace(s[i]):
        i += 1
    m = _HEX_RE.match(s, i)
    if m:
        try:
            v = float.fromhex(m.group(1) + "0x" + m.group(2) + (m.group(3) or ""))
        except OverflowError:
            v = float("-inf") if m.group(1) == "-" else float("inf")
        return v, m.end()
    m = _INF_RE.match(s, i)
    if m:
        return (float("-inf") if m.group(1) == "-" else float("inf")), m.end()
    m = _NAN_RE.match(s, i)
    if m:
        return float("nan"), m.end()
    m = _DEC_RE.match(s, i)
    if m:
        return float(m.group(0)), m.end()
    return 0.0, 0


def c_atof(s):
    return c_strtod(s)[0]


def c_atoi(s):
    """atoi() as glibc: (int)strtol(s, 0, 10)."""
    i = 0
    while i < len(s) and c_isspace(s[i]):
        i += 1
    neg = False
    if i < len(s) and s[i] in "+-":
        neg = s[i] == "-"
        i += 1
    j = i
    while j < len(s) and "0" <= s[j] <= "9":
        j += 1
    if j == i:
        return 0
    v = int(s[i:j])
    if neg:
        v = -v
    v = max(-(1 << 63), min((1 << 63) - 1, v))  # strtol clamps to long
    v &= 0xFFFFFFFF  # then the cast to int keeps the low 32 bits
    return v - (1 << 32) if v >= (1 << 31) else v


def trim(s):
    b, e = 0, len(s)
    while b < e and c_isspace(s[b]):
        b += 1
    while e > b and c_isspace(s[e - 1]):
        e -= 1
    return s[b:e]


def split_list(s, sep):
    out = []
    for item in s.split(sep):
        item = trim(item)
        if item:
            out.append(item)
    return out


def strip_zeros(s):
    while s[-1] == "0":
        s = s[:-1]
    if s[-1] == ".":
        s = s[:-1]
    return s


# --------------------------------------------------------------
# Program state
# --------------------------------------------------------------
class Column(object):
    __slots__ = ("key", "label", "kind", "export_scale")

    def __init__(self, key, label, kind, export_scale):
        self.key = key
        self.label = label
        self.kind = kind
        self.export_scale = export_scale


class Cell(object):
    __slots__ = ("text", "value", "has_value")

    def __init__(self):
        self.text = ""
        self.value = 0.0
        self.has_value = 0


class Row(object):
    __slots__ = ("ticker", "cells")

    def __init__(self, ticker, ncells):
        self.ticker = ticker
        self.cells = [Cell() for _ in range(ncells)]


class Output(object):
    """std::cout emulation: buffered until a flush or exit."""

    def __init__(self):
        self.buf = []

    def write(self, s):
        self.buf.append(s)

    def flush(self):
        if self.buf:
            data = "".join(self.buf).encode("latin-1")
            self.buf = []
            try:
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            except BrokenPipeError:
                pass


def err(s):
    """std::cerr: unbuffered."""
    try:
        sys.stderr.buffer.write(s.encode("latin-1"))
        sys.stderr.buffer.flush()
    except BrokenPipeError:
        pass


class Program(object):
    def __init__(self):
        self.out = Output()
        self.num_command_line_args = 0
        self.columns = []
        self.col_index = {}
        self.rows = []
        self.row_index = {}
        self.loaded_tables = []
        self.input_files = []
        self.tables_arg = []
        self.output_columns = []
        self.filters = []  # [key, value, is_max]
        self.source = SRC_AUTO
        self.sortby_key = "ticker"
        self.sort_descending = 0
        self.top_count = 0
        self.top_key = ""
        self.find_latest = 0
        self.data_dir = ""
        self.output_html = 0
        self.output_csv = 0
        self.list_columns = 0
        self.match_change = 0
        self.change = 0.0
        self.html_table_title = ""
        self.html_table_date = ""
        self.quote_link = "https://finviz.com/quote.ashx?t="
        self.use_quote_link = 0
        self.verbose = 0
        self.debug = 0
        self.debug_level = 1

    # ---------------- lookups ----------------
    def column_index(self, key):
        return self.col_index.get(key, -1)

    @staticmethod
    def find_column_def(key_or_header):
        want = c_tolower(trim(key_or_header))
        for d in COLUMN_DEFS:
            if want == d[0]:
                return d
            for a in split_list(d[4], "|"):
                if want == c_tolower(a):
                    return d
        return None

    @staticmethod
    def find_table_def(name):
        for t in TABLE_DEFS:
            if name == t[0]:
                return t
        return None

    def detect_table(self, col_map):
        best = "custom"
        best_score = 0
        mapped = set(col_map)
        for t in TABLE_DEFS:
            score = 0
            for s in split_list(t[2], ","):
                idx = self.column_index(s)
                if idx >= 0 and idx in mapped:
                    score += 1
            if score > best_score:
                best_score = score
                best = t[0]
        return best

    # ---------------- numbers ----------------
    @staticmethod
    def parse_number(raw):
        """Returns (ok, value, has_percent, has_suffix)."""
        text = "".join(c for c in raw if c not in ',$ "')
        if text == "" or text == "-" or text == "--":
            return 0, 0.0, 0, 0
        has_percent = has_suffix = 0
        scale = 1.0
        last = text[-1]
        if last == "%":
            has_percent = 1
            text = text[:-1]
        elif last in "KMBT":
            has_suffix = 1
            scale = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[last]
            text = text[:-1]
        if text == "":
            return 0, 0.0, has_percent, has_suffix
        v, used = c_strtod(text)
        if used == 0 or used != len(text) or v != v or v in (float("inf"), float("-inf")):
            return 0, 0.0, has_percent, has_suffix
        return 1, v * scale, has_percent, has_suffix

    def parse_limit(self, raw):
        text = c_toupper(raw)
        if text and text[-1] == "G":
            text = text[:-1] + "B"
        ok, v, _, _ = self.parse_number(text)
        return ok, v

    # ---------------- input ----------------
    def add_column(self, key, label, kind, scale):
        self.columns.append(Column(key, label, kind, scale))
        self.col_index.setdefault(key, len(self.columns) - 1)
        for r in self.rows:
            r.cells.append(Cell())
        return len(self.columns) - 1

    def load_file(self, fname, expected_table):
        err("Opening file " + fname + "\n")
        bpath = fname.encode("latin-1")
        try:
            f = open(bpath, "rb")
        except IsADirectoryError:
            # fopen() opens a directory, the first read fails
            err("INFO - Reading CSV file " + fname + "\n")
            err("ERROR - Fatal I/O error reading file " + fname + "\n")
            return 0
        except OSError:
            err("ERROR - Cannot open file " + fname + "\n")
            return 0
        err("INFO - Reading CSV file " + fname + "\n")
        try:
            with f:
                data = f.read()
        except OSError:
            err("ERROR - Fatal I/O error reading file " + fname + "\n")
            return 0
        text = data.decode("latin-1")
        pieces = text.split("\n")
        if pieces and pieces[-1] == "":
            pieces.pop()  # std::getline gives no line after a last newline
        lines = []
        line_numbers = []
        for n, line in enumerate(pieces, 1):
            if line.endswith("\r"):
                line = line[:-1]
            if n == 1 and line.startswith("\xef\xbb\xbf"):
                line = line[3:]
            if trim(line) == "":
                continue
            lines.append(split_csv_line(line))
            line_numbers.append(n)
        if not lines:
            err("ERROR - No header row in " + fname + "\n")
            return 0

        header = lines[0]
        col_map = [-1] * len(header)
        ticker_field = -1
        has_index_column = 0
        has_number_column = 0
        for fi, h in enumerate(header):
            name = trim(h)
            if fi == 0 and name == "":
                has_index_column = 1
                continue
            if name == "No." or name == "No":
                has_number_column = 1
                continue
            if name == "":
                continue
            d = self.find_column_def(name)
            if d:
                key = d[0]
            else:
                key = "".join(c_tolower(c) if c_isalnum(c) else "_" for c in name)
            idx = self.column_index(key)
            if idx < 0:
                if d:
                    idx = self.add_column(key, d[1], d[2], d[3])
                else:
                    idx = self.add_column(key, name, FV_AUTO, 1)
            if key == "ticker":
                ticker_field = fi
            col_map[fi] = idx
        if ticker_field < 0:
            err("ERROR - No Ticker column in " + fname + ": not a Finviz table\n")
            return 0

        table = self.detect_table(col_map)
        if expected_table and expected_table != table:
            err("WARNING - " + fname + " was given as a " + expected_table +
                " table but its columns look like " + table + "; reading the columns it has\n")
            tdef = self.find_table_def(expected_table)
            mapped = set(col_map)
            for c in split_list(tdef[1], ","):
                idx = self.column_index(c)
                if not (idx >= 0 and idx in mapped):
                    err("WARNING - " + expected_table + " column " + c + " is missing\n")
        self.loaded_tables.append(table)

        source = self.source
        if source == SRC_AUTO:
            base = fname
            slash = base.rfind("/")
            if slash >= 0:
                base = base[slash + 1:]
            if has_index_column or "finvizfinance_" in base:
                source = SRC_FINVIZFINANCE
            elif has_number_column:
                has_suffix_values = has_magnitude_values = 0
                for fields in lines[1:]:
                    for fi in range(min(len(fields), len(col_map))):
                        if col_map[fi] < 0:
                            continue
                        if self.columns[col_map[fi]].export_scale == 1:
                            continue
                        ok, _, _, sfx = self.parse_number(fields[fi])
                        if ok:
                            has_magnitude_values = 1
                            if sfx:
                                has_suffix_values = 1
                source = SRC_ELITE_EXPORT if (has_magnitude_values and not has_suffix_values) else SRC_FINVIZ
            else:
                source = SRC_ELITE
        err("INFO - " + fname + ": " + table + " table, " + SOURCE_NAMES[source] + " format\n")

        num_read = 0
        ticker_col = self.column_index("ticker")
        for li in range(1, len(lines)):
            fields = lines[li]
            if len(fields) != len(header):
                err("ERROR - Parse error on line %d of %s: %d fields, header has %d\n"
                    % (line_numbers[li], fname, len(fields), len(header)))
                continue
            ticker = trim(fields[ticker_field])
            if ticker == "" or ticker == "Ticker":
                continue
            ticker = c_toupper(ticker)
            ri = self.row_index.get(ticker)
            if ri is None:
                self.rows.append(Row(ticker, len(self.columns)))
                ri = len(self.rows) - 1
                self.row_index[ticker] = ri
            row = self.rows[ri]
            for fi, raw in enumerate(fields):
                ci = col_map[fi]
                if ci < 0:
                    continue
                col = self.columns[ci]
                cell = row.cells[ci]
                if cell.has_value or cell.text != "":
                    continue  # An earlier file wins
                value = Cell()
                value.text = trim(raw)
                if col.kind == FV_TEXT:
                    if value.text == "-":
                        value.text = ""
                else:
                    ok, v, pct, sfx = self.parse_number(value.text)
                    if ok:
                        if col.kind == FV_PERCENT and not pct and source == SRC_FINVIZFINANCE:
                            v *= 100
                        if col.kind in (FV_DOLLARS, FV_SHARES) and not sfx and source == SRC_ELITE_EXPORT:
                            v *= col.export_scale
                        value.value = v
                        value.has_value = 1
                row.cells[ci] = value
            row.cells[ticker_col].text = ticker
            num_read += 1

        err("INFO - CSV file read complete, %d stocks\n" % num_read)
        return 1

    def find_latest_file(self, table):
        d = self.data_dir
        if d == "":
            env = os.environb if hasattr(os, "environb") else {}

            def getenv(name):
                v = env.get(name.encode())
                return v.decode("latin-1") if v is not None else None
            proc = getenv("OSAproc")
            data = getenv("OSAdata")
            home = getenv("HOME")
            var = getenv("OSAvar")
            root = data if data else (home if home is not None else ".") + "/osa_data"
            vdir = (var if var else root + "/var") + "/stock_market_data"
            pdir = (proc if proc else root + "/proc") + "/stock_market_data"
            d = vdir if (_stat_ok(vdir) or not _stat_ok(pdir)) else pdir
        try:
            names = os.listdir(d.encode("latin-1"))
        except OSError:
            err("ERROR - Cannot open data directory " + d + "\n")
            return None
        elite = "finvizelite_" + table + "_stock_table_"
        scrape = "finvizfinance_" + table + "_stock_table_"
        newest = 0
        newest_name = ""
        for bname in names:
            name = bname.decode("latin-1")
            if len(name) < 4 or not name.endswith(".csv"):
                continue
            if not (name.startswith(elite) or name.startswith(scrape)):
                continue
            path = d + "/" + name
            try:
                st = os.stat(path.encode("latin-1"))
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            mtime = st.st_mtime_ns // 1000000000
            if newest_name == "" or mtime > newest or (mtime == newest and name > newest_name):
                newest = mtime
                newest_name = name
        if newest_name == "":
            err("ERROR - No " + table + " table in " + d + "\n")
            return None
        return d + "/" + newest_name

    # ---------------- filters and sorting ----------------
    def row_passes_filters(self, row):
        for key, value, is_max in self.filters:
            cell = row.cells[self.column_index(key)]
            if not cell.has_value:
                return 0
            if is_max:
                if cell.value > value:
                    return 0
            else:
                if cell.value < value:
                    return 0
        if self.match_change:
            cell = row.cells[self.column_index("change")]
            if not cell.has_value:
                return 0
            ch = self.change
            if ch > 0 and cell.value < ch:
                return 0
            if ch < 0 and cell.value > ch:
                return 0
            if ch == 0 and cell.value != 0:
                return 0
        return 1

    def sort_rows(self, rows, col, descending):
        # RowLess is a strict total order (tickers are unique), so a
        # key sort gives the same order as the C++ std::stable_sort.
        kind = self.columns[col].kind

        def key(r):
            x = r.cells[col]
            if kind == FV_TEXT:
                return (0, x.text, 0.0, r.ticker)
            if kind == FV_AUTO and not x.has_value:
                # Auto column: rows with a value first, then by text
                return (1, x.text, 0.0, r.ticker)
            if x.has_value:
                return (0, "", x.value, r.ticker)
            return (1, "", 0.0, r.ticker)
        rows.sort(key=key)
        if descending:
            mid = 0
            while mid < len(rows) and (rows[mid].cells[col].has_value or kind == FV_TEXT):
                mid += 1
            rows[:mid] = rows[:mid][::-1]

    # ---------------- output ----------------
    def build_output_columns(self, first_key):
        out_cols = []
        if self.output_columns:
            keys = list(self.output_columns)
        else:
            keys = [first_key]
            for t in self.loaded_tables:
                tdef = self.find_table_def(t)
                if not tdef:
                    continue
                keys.extend(split_list(tdef[3], ","))
            keys.extend(c.key for c in self.columns)
        for k in keys:
            idx = self.column_index(k)
            if idx < 0 or k == "ticker":
                continue
            if idx in out_cols:
                continue
            out_cols.append(idx)
        return out_cols

    @staticmethod
    def format_short(value):
        suffix = ["", "K", "M", "B", "T"]
        a = abs(value)
        s = 0
        while a >= 1000 and s < 4:
            a /= 1000
            s += 1
        if s == 0:
            buf = "%.0f" % abs(value)
        else:
            buf = strip_zeros("%.2f" % a) + suffix[s]
        return ("-" if value < 0 else "") + buf

    def format_value(self, col, cell):
        if col.kind == FV_TEXT or (col.kind == FV_AUTO and not cell.has_value):
            return cell.text if cell.text else "-"
        if not cell.has_value:
            return "-"
        kind = col.kind
        if kind == FV_PRICE:
            digits = "%.2f" % abs(cell.value)
            dot = digits.find(".")
            whole = digits[:dot]
            i = len(whole) - 3
            while i > 0:
                whole = whole[:i] + "," + whole[i:]
                i -= 3
            return ("-$" if cell.value < 0 else "$") + whole + digits[dot:]
        if kind in (FV_DOLLARS, FV_SHARES):
            return self.format_short(cell.value)
        if kind == FV_PERCENT:
            s = strip_zeros("%.2f" % cell.value)
            if s == "-0":
                s = "0"
            return s + "%"
        if kind == FV_AUTO:
            return cell.text
        return "%.2f" % cell.value

    def print_rows(self, rows, out_cols, limit):
        for i, r in enumerate(rows):
            if i >= limit:
                break
            self.print_row(r, out_cols, "#FFFF33" if i % 2 == 0 else "#FFFFFF")

    def print_row(self, row, out_cols, bgcolor):
        w = self.out.write
        if self.output_html:
            w("<tr>\n")
            w('<td bgcolor="' + bgcolor + '" valign="middle">\n')
            if self.use_quote_link:
                w('<p align="center"> <a href="' + _cstr(self.quote_link) + html_escape(row.ticker) + '">'
                  + html_escape(row.ticker) + "</a></td>\n")
            else:
                w('<p align="center">' + html_escape(row.ticker) + "</td>\n")
            for ci in out_cols:
                w('<td bgcolor="' + bgcolor + '" valign="middle">\n')
                w('<p align="center">' + html_escape(self.format_value(self.columns[ci], row.cells[ci]))
                  + "</td>\n")
            w("</tr>\n")
            return
        if self.output_csv:
            parts = [csv_quote(row.ticker)]
            for ci in out_cols:
                col = self.columns[ci]
                cell = row.cells[ci]
                parts.append(",")
                if col.kind == FV_TEXT or (col.kind == FV_AUTO and not cell.has_value):
                    parts.append(csv_quote(cell.text))
                elif not cell.has_value:
                    continue
                else:
                    num = strip_zeros("%.4f" % cell.value)
                    parts.append("0" if num == "-0" else num)
            parts.append("\n")
            w("".join(parts))
            return
        parts = [row.ticker]
        for ci in out_cols:
            col = self.columns[ci]
            item = col.label + " = " + self.format_value(col, row.cells[ci])
            if col.kind == FV_PRICE:
                item = '"' + item + '"'
            parts.append(", " + item)
        parts.append("\n")
        w("".join(parts))

    def print_csv_header(self, out_cols):
        self.out.write("Ticker" + "".join("," + csv_quote(self.columns[ci].label) for ci in out_cols) + "\n")

    def print_html_table_header(self, out_cols):
        title = self.html_table_title
        if title == "":
            title = "Finviz Data"
        if self.html_table_date != "":
            title += "&nbsp;" + self.html_table_date
        w = self.out.write
        w('<p><table border="1" cellspacing=1 bordercolor="#000000" cellpadding="1" width="100%">\n')
        w("<tr>\n")
        w('<td bgcolor="A0CFF"><font face="Arial,Helvetica,Sans-serif"><b>&nbsp;' + _cstr(title)
          + "</b></font></td>\n")
        w("</tr>\n")
        w('<table border="1" cellspacing=1 bordercolor="#000000" cellpadding="1" width="100%">\n')
        w("<tr>\n")
        w('<th valign="middle">\n')
        w('<p align="center">Ticker</th>\n')
        for ci in out_cols:
            w('<th valign="middle">\n')
            w('<p align="center">' + html_escape(self.columns[ci].label) + "</th>\n")
        w("</tr>\n")

    def print_html_table_footer(self):
        self.out.write("</table>\n")
        self.out.write("</table></p>\n")

    def print_top_list(self, all_rows):
        key = self.top_key if self.top_key else "change"
        col = self.column_index(key)
        if col < 0:
            err("ERROR - Cannot rank by " + key + ": no such column in the input table\n")
            return 1
        rows = [r for r in all_rows if r.cells[col].has_value]
        out_cols = self.build_output_columns(key)
        user_input_title = self.html_table_title
        if key == "change":
            high_title = "Top %d Gainers" % self.top_count
            low_title = "Top %d losers" % self.top_count
        else:
            high_title = "Top %d Highest %s" % (self.top_count, self.columns[col].label)
            low_title = "Top %d Lowest %s" % (self.top_count, self.columns[col].label)
        for p in range(2):
            self.sort_rows(rows, col, p == 0)
            part = high_title if p == 0 else low_title
            if user_input_title:
                self.html_table_title = user_input_title + "&nbsp;" + part
            else:
                self.html_table_title = part
            if self.output_html:
                self.print_html_table_header(out_cols)
            if self.output_csv:
                self.print_csv_header(out_cols)
            self.print_rows(rows, out_cols, self.top_count)
            if self.output_html:
                self.print_html_table_footer()
        return 0

    def print_column_list(self):
        w = self.out.write
        w("Tables: " + ", ".join(self.loaded_tables))
        w("\nStocks: %d\n" % len(self.rows))
        w("Columns (key, label, type, rows with a value):\n")
        for c, col in enumerate(self.columns):
            n = 0
            for r in self.rows:
                if r.cells[c].has_value or r.cells[c].text != "":
                    n += 1
            w("  " + col.key + ", " + col.label + ", " + KIND_NAMES[col.kind] + ", %d\n" % n)

    # ---------------- command line ----------------
    def version_message(self):
        w = self.out.write
        w("\n")
        w(PROGRAM_DESCRIPTION + " version " + VERSION_STRING + "\n")
        w("Produced by: " + PRODUCED_BY + "\n")
        w("\n")
        self.out.flush()

    def help_message(self, short_help_menu=0):
        w = self.out.write
        if short_help_menu:
            if self.num_command_line_args > 0:
                w("Starting program with command line arguments.\n")
            else:
                w("Starting program using default arguments.\n")
            w("Run with the --help argument for list of switches.\n")
            w("\n")
            self.out.flush()
            return
        w("Usage: " + PROGRAM_NAME + " [args] [file.csv ...]\n")
        w(HELP_TEXT)
        self.out.flush()

    @staticmethod
    def sort_key(name):
        n = c_tolower(name)
        if n == "cap":
            return "market_cap"
        d = Program.find_column_def(n)
        return d[0] if d else n

    def error_out(self, s):
        self.out.write(s)
        self.out.flush()

    def parse_filter_arg(self, arg, equal_arg, is_max):
        spec = equal_arg
        colon = spec.find(":")
        if colon < 0:
            colon = spec.find("=")
        ok = 0
        value = 0.0
        if colon >= 0:
            ok, value = self.parse_limit(spec[colon + 1:])
        if colon < 0 or not ok:
            self.error_out("ERROR - The " + _cstr(arg) + " switch needs column:value, e.g. --" + _cstr(arg)
                           + "=rsi:70\n")
            return 0
        self.filters.append([self.sort_key(trim(spec[:colon])), value, is_max])
        return 1

    def process_dash_dash_arg(self, arg):
        equal_arg = ""
        eq = arg.find("=")
        if eq >= 0:
            equal_arg = arg[eq + 1:]
            arg = arg[:eq]
            equal_arg = equal_arg.lstrip(" ").rstrip(" ")
            equal_arg = equal_arg.lstrip('"').rstrip('"')
            equal_arg = equal_arg.lstrip("'").rstrip("'")
        arg = c_tolower(arg).replace("-", "_")
        valid = 0

        if arg == "help" or arg == "?":
            self.help_message()
            return 0
        if arg == "version" or arg == "ver":
            self.version_message()
            return 0
        if arg == "debug":
            self.debug = 1
            if equal_arg:
                self.debug_level = c_atoi(equal_arg)
            valid = 1
        if arg == "verbose":
            self.verbose = 1
            valid = 1
        if arg == "html":
            self.output_html = 1
            self.output_csv = 0
            valid = 1
        if arg == "csv":
            self.output_csv = 1
            self.output_html = 0
            valid = 1
        if arg == "list_columns":
            self.list_columns = 1
            valid = 1
        if arg == "html_title":
            if not equal_arg:
                self.error_out("ERROR - The html_title switch requires an input argument\n")
                return 0
            self.html_table_title = equal_arg
            valid = 1
        if arg == "html_date":
            if not equal_arg:
                self.error_out("ERROR - The html_date switch requires an input argument\n")
                return 0
            self.html_table_date = equal_arg
            valid = 1
        if arg == "quote_link":
            if equal_arg:
                self.quote_link = equal_arg
            self.use_quote_link = 1
            valid = 1
        if arg == "table" or arg == "tables":
            if not equal_arg:
                self.error_out("ERROR - The table switch requires an input argument\n")
                return 0
            for name in split_list(c_tolower(_cstr(equal_arg)), ","):
                if name == "all":
                    self.tables_arg.extend(t[0] for t in TABLE_DEFS)
                    continue
                if not self.find_table_def(name):
                    self.error_out("ERROR - Unknown table type " + _cstr(name)
                                   + ": use overview, valuation, financial, ownership, performance, technical or all\n")
                    return 0
                self.tables_arg.append(name)
            valid = 1
        if arg == "latest":
            self.find_latest = 1
            valid = 1
        if arg == "data_dir":
            if not equal_arg:
                self.error_out("ERROR - The data_dir switch requires an input argument\n")
                return 0
            self.data_dir = _cstr(equal_arg)
            valid = 1
        if arg == "source":
            name = c_tolower(_cstr(equal_arg))
            found = 0
            for s, sname in enumerate(SOURCE_NAMES):
                if name == sname:
                    self.source = s
                    found = 1
            if not found:
                self.error_out("ERROR - Unknown source " + _cstr(name)
                               + ": use auto, finvizfinance, elite, elite_export or finviz\n")
                return 0
            valid = 1
        if arg == "top10":
            self.top_count = 10
            valid = 1
        if arg == "top":
            self.top_count = 10 if not equal_arg else c_atoi(equal_arg)
            if self.top_count < 1:
                self.error_out("ERROR - The top switch requires a count of 1 or more\n")
                return 0
            valid = 1
        if arg == "top_by":
            if not equal_arg:
                self.error_out("ERROR - The top_by switch requires an input argument\n")
                return 0
            self.top_key = self.sort_key(_cstr(equal_arg))
            valid = 1
        if arg == "columns":
            if not equal_arg:
                self.error_out("ERROR - The columns switch requires an input argument\n")
                return 0
            for name in split_list(_cstr(equal_arg), ","):
                self.output_columns.append(self.sort_key(name))
            valid = 1
        if arg == "min":
            if not self.parse_filter_arg(arg, equal_arg, 0):
                return 0
            valid = 1
        if arg == "max":
            if not self.parse_filter_arg(arg, equal_arg, 1):
                return 0
            valid = 1
        if arg == "upper_volume":
            ok = 0
            v = 0.0
            if equal_arg:
                ok, v = self.parse_limit(_cstr(equal_arg))
            if not equal_arg or not ok:
                self.error_out("ERROR - The upper_volume switch requires an input argument\n")
                return 0
            self.filters.append(["volume", v, 0])
            valid = 1
        if arg == "change":
            if not equal_arg:
                self.error_out("ERROR - The change switch requires an input argument\n")
                return 0
            self.match_change = 1
            self.change = c_atof(_cstr(equal_arg))
            valid = 1
        if arg == "lower_price":
            ok = 0
            v = 0.0
            if equal_arg:
                ok, v = self.parse_limit(_cstr(equal_arg))
            if not equal_arg or not ok:
                self.error_out("ERROR - The lower_price switch requires an input argument\n")
                return 0
            self.filters.append(["price", v, 1])
            valid = 1
        if arg == "descending":
            self.sort_descending = 1
            valid = 1
        if arg == "sortby":
            if not equal_arg:
                self.error_out("ERROR - The sortby switch requires an input argument\n")
                return 0
            self.sortby_key = self.sort_key(_cstr(equal_arg))
            valid = 1
        if not valid:
            self.error_out("ERROR - Unknown command line switch --" + arg + "\n")
        return valid

    # ---------------- main ----------------
    def main(self, argv):
        for a in argv[1:]:
            if a == "":
                continue
            if a[0] == "-" and len(a) > 1:
                if a[1] == "?":
                    self.help_message()
                    return 1
                if a[1] != "-":
                    self.error_out("Error unknown command line switch " + _cstr(a) + "\n")
                    return 1
                sbuf = _cstr(a[2:]).lstrip("-")
                if not self.process_dash_dash_arg(sbuf):
                    return 1
                self.num_command_line_args += 1
            else:
                self.input_files.append(_cstr(a))

        if self.verbose == 1:
            err("Verbose mode is on\n")
        if self.debug == 1:
            err("Debug mode is on\n")
            err("debug_level = %d\n" % self.debug_level)

        if self.find_latest:
            if not self.tables_arg:
                err("ERROR - The latest switch requires --table\n")
                return 1
            for t in self.tables_arg:
                fname = self.find_latest_file(t)
                if fname is None:
                    return 1
                self.input_files.append(fname)

        if not self.input_files:
            err("ERROR - You must input a CSV file name or use --table with --latest\n")
            self.version_message()
            self.help_message(1)
            return 1

        for i, fname in enumerate(self.input_files):
            expected = ""
            if len(self.tables_arg) == len(self.input_files):
                expected = self.tables_arg[i]
            elif len(self.tables_arg) == 1 and len(self.input_files) == 1:
                expected = self.tables_arg[0]
            if not self.load_file(fname, expected):
                return 1

        if self.list_columns:
            self.print_column_list()
            return 0

        if self.column_index(self.sortby_key) < 0:
            err("ERROR - Cannot sort by " + self.sortby_key + ": no such column in the input table\n")
            return 1
        for flt in self.filters:
            if self.column_index(flt[0]) < 0:
                err("ERROR - Cannot filter on " + flt[0] + ": no such column in the input table\n")
                return 1
        for c in self.output_columns:
            if self.column_index(c) < 0:
                err("ERROR - Cannot output " + c + ": no such column in the input table\n")
                return 1

        rows = [r for r in self.rows if self.row_passes_filters(r)]
        if self.verbose:
            err("INFO - %d of %d stocks passed the filters\n" % (len(rows), len(self.rows)))

        if self.top_count > 0:
            return self.print_top_list(rows)

        out_cols = self.build_output_columns(self.sortby_key)
        self.sort_rows(rows, self.column_index(self.sortby_key), self.sort_descending)
        if self.output_html:
            self.print_html_table_header(out_cols)
        if self.output_csv:
            self.print_csv_header(out_cols)
        self.print_rows(rows, out_cols, len(rows))
        if self.output_html:
            self.print_html_table_footer()
        return 0


HELP_TEXT = (
    "Reads Finviz Overview, Valuation, Financial, Ownership, Performance and Technical\n"
    "tables from finvizfinance or Finviz Elite. Several files are joined by ticker.\n"
    "args: \n"
    "     --help                Print help message and exit\n"
    "     --version             Print version number and exit\n"
    "     --debug               Enable debug mode default level --debug=1\n"
    "     --verbose             Turn on verbose messaging to stderr\n"
    "     --table               Table type(s): overview, valuation, financial, ownership, performance,\n"
    "                           technical, or all. Checks the input against it (default: detect).\n"
    "                           Comma list, one per input file, e.g. --table=overview,technical\n"
    "     --latest              Read the newest finvizelite_ or finvizfinance_ file of each --table\n"
    "     --data_dir            Directory for --latest (default: $OSAvar/stock_market_data)\n"
    "     --source              Input format: auto, finvizfinance, elite, elite_export, finviz (default: auto)\n"
    "     --list_columns        Print the tables and columns read, then exit\n"
    "     --sortby              Sort by any column key: ticker, volume, change, price, cap, pe, company,\n"
    "                           sector, industry, country, rsi, perf_week, short_float, ... (see --list_columns)\n"
    "     --descending          Sort from highest to lowest\n"
    "     --columns             Output columns, comma list of keys (default: the table's columns)\n"
    "     --min                 Keep rows with column >= value: --min=rsi:70, --min=avg_volume:2M\n"
    "     --max                 Keep rows with column <= value: --max=pe:15, --max=price:20\n"
    "     --change              Filter by specified percent of change amount: 10 (over 10%), -10 (under 10%), etc\n"
    "     --upper_volume        Filter by specified upper volume amount: 10M, 100M, etc\n"
    "     --lower_price         Filter by specified lower price amount: 15 (under 15 dollars), etc\n"
    "     --html                Output HTML table instead of CSV listing\n"
    "     --csv                 Output a CSV table with a header row (numbers in base units)\n"
    "     --html_title          Title string for HTML table\n"
    "     --html_date           Date string for HTML table\n"
    "     --quote_link          Use default quote link or provide custom link\n"
    "     --top10               Output list of top 10 gainers and top 10 losers\n"
    "     --top                 Output the top N highest and lowest: --top=20\n"
    "     --top_by              Column the top lists rank by (default: change)\n"
    "\n"
)


def _cstr(s):
    """A C string stops at the first NUL (.c_str() and char * output)."""
    n = s.find("\0")
    return s if n < 0 else s[:n]


def _stat_ok(path):
    try:
        os.stat(path.encode("latin-1"))
        return True
    except (OSError, ValueError):
        return False


def split_csv_line(line):
    fields = []
    field = []
    in_quotes = False
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if in_quotes:
            if c == '"':
                if i + 1 < n and line[i + 1] == '"':
                    field.append('"')
                    i += 1
                else:
                    in_quotes = False
            else:
                field.append(c)
        elif c == '"':
            in_quotes = True
        elif c == ",":
            fields.append("".join(field))
            field = []
        else:
            field.append(c)
        i += 1
    fields.append("".join(field))
    return fields


def html_escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def csv_quote(s):
    if "," not in s and '"' not in s and "\n" not in s:
        return s
    return '"' + s.replace('"', '""') + '"'


def main(argv=None):
    if argv is None:
        argv = [os.fsencode(a).decode("latin-1") for a in sys.argv]
    prog = Program()
    try:
        rv = prog.main(argv)
    finally:
        prog.out.flush()
    return rv


if __name__ == "__main__":
    sys.exit(main())

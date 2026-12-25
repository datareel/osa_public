# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""derived: A226, the web host's derived-only copies of the SIP run's report files (the engine's sip_derived.h;
docs/osa_outputs.md "Derived-only public copies"). Derived stats and OSA's own calculations may be posted, never the
vendor's values 1 for 1. Beside each top-level file of screeners/sip/reports/ (the CSV lists and the page fragments)
the run also writes <stem>_derived.csv / <stem>_derived.inc.html: the same file without the vendor's columns as
received and without the texts that quote one of those values. The full files are unchanged."""
import re

from osa.core import pandas_csv as pd

VENDOR_COLUMNS = frozenset((
    "Float_Shares", "Shares_Float", "Short_Percent_Of_Float", "Days_To_Cover", "Shares_Short", "Short_Interest_Date",
    "Market_Cap", "PE", "Forward_PE", "EPS_TTM", "Float", "Outstanding",
    "Short_Float", "Short_Ratio", "Insider_Own", "Inst_Own", "Beta"))


def vendor_column(name):
    """the vendor's columns as received (the screener export, the fundamentals and short interest sources)"""
    return name in VENDOR_COLUMNS


_SQUEEZE = re.compile(r" ?\(short interest [0-9.,]+% of the float, float [0-9.,]+[KMBT]?\)")
_CAP = re.compile(r"; market cap \$[0-9.,]+[KMBT]?")
_ITEM = r"(?:short interest [0-9.,]+% of float|short float [0-9.,]+%)"
_AFTER = re.compile(r"(?:; |, )" + _ITEM)
_BEFORE = re.compile(_ITEM + r"(?:; |, )")
_ALONE = re.compile(_ITEM)
_EMPTY = re.compile(r" ?\(\)")


def vendor_free_text(s):
    """a text without the pieces that quote a vendor value (a list item goes with its "; " or ", " separator; an
    empty "()" left behind goes too)"""
    if "float" not in s and "market cap $" not in s:
        return s
    for rx in (_SQUEEZE, _CAP, _AFTER, _BEFORE, _ALONE):
        s = rx.sub("", s)
    return _EMPTY.sub("", s)


def vendor_free_value(v):
    """a text scrubbed, a list's texts scrubbed (an item left empty goes), anything else as it is"""
    if isinstance(v, str):
        return vendor_free_text(v)
    if isinstance(v, list):
        out = []
        for x in v:
            if not isinstance(x, str):
                out.append(x)
                continue
            t = vendor_free_text(x)
            if t:
                out.append(t)
        return out
    return v


def derived_table(t):
    """the derived copy of a written table (pandas_csv.Table): the vendor columns out, every text scrubbed"""
    cols = []
    for c in t.cols:
        if vendor_column(c.name):
            continue
        cells = [vendor_free_value(v) for v in c.cells] if c.dtype == pd.OBJECT else list(c.cells)
        cols.append(pd.Column(c.name, c.dtype, cells))
    return pd.Table(cols, t.rows)


def derived_rows(rows):
    """the derived rows of a page: the vendor keys out, every text scrubbed"""
    return [{k: vendor_free_value(v) for k, v in r.items() if not vendor_column(k)} for r in rows]


def derived_name(rel):
    """<stem>_derived.csv, <stem>_derived.inc.html"""
    for ext in (".inc.html", ".csv"):
        if len(rel) > len(ext) and rel.endswith(ext):
            return rel[:-len(ext)] + "_derived" + ext
    return rel + "_derived"

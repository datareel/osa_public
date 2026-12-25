# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The HTML helpers of the TAM / FAM pages: number formats, badges, breadcrumbs, the include fragment, the
stand-alone page, the sortable table. The website includes these pages, so their text is kept byte for byte."""
import math

from osa.data.hold_data import text as T
from osa.data.hold_data.pyfmt import commas, esc, fixed, jget, num, pctf, py_repr, py_str, truthy


def stylesheet_text():
    return T.STYLESHEET


def money(v):
    x = num(v)
    return commas(fixed(x, 2)) if x is not None else "&ndash;"


def price_text(v):
    x = num(v)
    if x is None:
        return "&ndash;"
    return commas(fixed(x, 2)) if abs(x) >= 1 else fixed(x, 4)


def whole(v):
    x = num(v)
    return commas(fixed(x, 0)) if x is not None else "&ndash;"


def big(v):
    x = num(v)
    if x is None:
        return "&ndash;"
    for f, s in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(x) >= f:
            return commas(fixed(x / f, 2)) + s
    return commas(fixed(x, 0))


def hpct(v, digits=1, sign=False):
    x = num(v)
    if x is None:
        return "&ndash;"
    t = pctf(x, digits, sign)
    if sign and x:
        return '<span class="' + ("osa-up" if x > 0 else "osa-down") + '">' + t + "</span>"
    return t


def escj(v):
    """esc(str(v)), '' for None"""
    return "" if v is None else esc(py_str(v))


_BADGE = {"BUY": "osa-buy", "SELL": "osa-sell", "SHORT SELL": "osa-short", "HOLD": "", "Bullish": "osa-buy",
          "Bearish": "osa-sell", "Mixed": "", "Sideways": "", "LONG WATCH": "osa-buy", "SHORT WATCH": "osa-short",
          "WATCH": "", "High": "osa-sell", "Moderate": "osa-warn", "Low": "", "Strong": "osa-buy", "Fair": "osa-warn",
          "Weak": "osa-sell", "Poor": "osa-sell"}


def is_missing(v):
    return v is None or (isinstance(v, float) and math.isnan(v))


def badge(text, cls=None):
    if text is None or text == "" or (isinstance(text, float) and math.isnan(text)):
        return ""
    c = cls if cls is not None else _BADGE.get(py_str(text), "")
    classes = "osa-badge" + (" " + c if c else "")
    return '<span class="' + classes + '">' + escj(text) + "</span>"


def crumbs(items):
    out = '<nav class="osa-crumbs" aria-label="Breadcrumb"><a href="' + T.SITE_URL + '">' + T.SITE_NAME + "</a>"
    for label, href in items:
        out += '<span aria-hidden="true">/</span>'
        out += ("<span>" + esc(label) + "</span>") if not href else ('<a href="' + esc(href) + '">' + esc(label) + "</a>")
    return out + "</nav>"


def fragment(kind, body, product, product_long):
    return ("<!-- " + product + " report (" + kind + "), " + T.VENDOR + ". Include file: style with " + T.CSS_FILE +
            "; see " + T.SITE_URL + ' -->\n<div class="osa osa-' + kind + '">\n' + body +
            '\n<p class="osa-footer"><a href="' + T.SITE_URL + '">' + product + "</a> (" + product_long + ") by " +
            T.VENDOR + ". " + esc(T.DISCLAIMER) + "</p>\n</div>\n")


def standalone_page(title, frag, css_href, description, product):
    return ('<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n<meta name="description" content="' +
            esc(description) + '">\n<meta name="robots" content="noindex">\n<meta name="author" content="' + T.VENDOR +
            '">\n<meta name="generator" content="' + product + '">\n<link rel="icon" href="' + T.ICON +
            '">\n<link rel="stylesheet" href="' + esc(css_href) + '">\n<title>' + esc(title) + " | " + product +
            '</title>\n</head>\n<body class="osa-standalone" data-osa-theme="auto">\n' + frag + "</body>\n</html>\n")


class Col3:
    def __init__(self, key, label, type_):
        self.key, self.label, self.type = key, label, type_


_NUMERIC = {"score", "money", "price", "pct", "spct", "int", "dec1", "dec2", "big"}


def _cell(c, row):
    value = jget(row, c.key)
    v = num(value)
    nanv = is_missing(value)
    if c.type in _NUMERIC:
        sortv = py_repr(v) if v is not None else ""
    elif nanv:
        sortv = ""
    else:
        sortv = escj(value)
    attr = ' data-v="' + sortv + '"'
    if c.type == "ticker":
        href = jget(row, "href")
        inner = ('<a href="' + escj(href) + '">' + escj(value) + "</a>") if truthy(href) else escj(value)
        return '<td class="osa-tick"' + attr + ">" + inner + "</td>"
    if c.type == "score":
        w = max(0.0, min(100.0, v)) if v is not None else 0.0
        t = fixed(v, 0) if v is not None else "&ndash;"
        return ('<td class="osa-scorecell"' + attr + '><div class="osa-meter"><div class="osa-meter-track">'
                '<div class="osa-meter-fill" style="width:' + fixed(w, 0) + '%"></div></div><span>' + t +
                "</span></div></td>")
    if c.type == "badge":
        return "<td" + attr + ">" + badge(value) + "</td>"
    fmt = True
    if c.type == "money":
        t = money(value)
    elif c.type == "price":
        t = price_text(value)
    elif c.type == "int":
        t = whole(value)
    elif c.type == "big":
        t = big(value)
    elif c.type == "pct":
        t = hpct(value)
    elif c.type == "spct":
        t = hpct(value, 1, True)
    elif c.type == "dec1":
        t = fixed(v, 1) if v is not None else "&ndash;"
    elif c.type == "dec2":
        t = fixed(v, 2) if v is not None else "&ndash;"
    else:
        fmt = False
    if fmt:
        return '<td class="osa-num"' + attr + ">" + t + "</td>"
    text = "" if nanv else py_str(value)
    if c.type == "date":
        text = text[:16]
    if c.type == "wrap":
        return '<td class="osa-wrap"' + attr + "><div>" + esc(text) + "</div></td>"
    return "<td" + attr + ">" + esc(text) + "</td>"


def sortable_table(id_, cols, rows, sort_key, descending=True, search=True, empty="No tickers.", detail=("", "")):
    order = "descending" if descending else "ascending"
    head = body = ""
    for c in cols:
        head += ('<th data-k="' + esc(c.key) + '"' + (' class="osa-num"' if c.type in _NUMERIC else "") +
                 ' aria-sort="' + (order if c.key == sort_key else "none") + '"><button type="button">' + esc(c.label) +
                 "</button></th>")
    for r in rows:
        body += "<tr>" + "".join(_cell(c, r) for c in cols) + "</tr>"
        if detail[0]:
            t = jget(r, detail[0])
            if isinstance(t, str) and t:
                body += ('<tr class="osa-detail"><td colspan="' + str(len(cols)) + '"><div><span class="osa-muted">' +
                         esc(detail[1]) + ":</span> " + escj(t) + "</div></td></tr>")
    if not rows:
        body = '<tr><td colspan="' + str(len(cols)) + '" class="osa-muted">' + esc(empty) + "</td></tr>"
    tools = ""
    if search and rows:
        tools = ('<div class="osa-toolbar"><input type="search" data-osa-filter="' + esc(id_) +
                 '" placeholder="Search..." aria-label="Search the table"><span class="osa-muted" data-osa-count="' +
                 esc(id_) + '">' + str(len(rows)) + " tickers</span></div>")
    return (tools + '<div class="osa-table-wrap"><table class="osa-sum osa-sortable" id="' + esc(id_) + '"><thead><tr>' +
            head + "</tr></thead><tbody>" + body + "</tbody></table></div>")

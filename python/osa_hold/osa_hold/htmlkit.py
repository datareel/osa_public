# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Shared HTML helpers of the OSA TAM swing trade and OSA FAM long hold pages (from OSA SIP).

Every report is built as a fragment: one <div class="osa"> with no <html>, <head> or <body>, so a
PHP page with its own header and top, left and bottom menus can include it. The look comes from
the separate stylesheet (every rule scoped to .osa). standalone_page() wraps a fragment into a
complete page for viewing straight from disk.

sortable_table() draws a table on the server, so it reads without JavaScript; TABLE_SCRIPT adds
sorting by any column heading and the search box above each table.
"""

from __future__ import annotations

import base64
import html
import json
import math
from pathlib import Path

SITE_URL = 'https://ocacore.com/stocks/'
SITE_NAME = 'OSA'
PRODUCT = 'OSA TAM'
PRODUCT_LONG = 'Open Stock Analysis Technical Analysis Model'
VENDOR = 'Datareel Software Development'
CSS_FILE = 'osa_hold.css'
CSS_SOURCE = Path(__file__).resolve().parent / 'static' / CSS_FILE

BADGE_CLASS = {'BUY': 'osa-buy', 'SELL': 'osa-sell', 'SHORT SELL': 'osa-short', 'HOLD': '',
               'Bullish': 'osa-buy', 'Bearish': 'osa-sell', 'Mixed': '', 'Sideways': '',
               'LONG WATCH': 'osa-buy', 'SHORT WATCH': 'osa-short', 'WATCH': '',
               'High': 'osa-sell', 'Moderate': 'osa-warn', 'Low': '',
               'Strong': 'osa-buy', 'Fair': 'osa-warn', 'Weak': 'osa-sell', 'Poor': 'osa-sell'}
DISCLAIMER = ("Rules based estimate from public market data. It is not financial advice and it cannot "
              "foresee events that move a stock. Do your own research.")
# The OSA icon (16, 32 and 48 pixels), embedded in each page so a report works as a single file
ICON = 'data:image/x-icon;base64,' + base64.b64encode(
    (Path(__file__).resolve().parent / 'static' / 'osa_favicon.ico').read_bytes()).decode('ascii')


def stylesheet_text() -> str:
    return CSS_SOURCE.read_text(encoding='utf-8')


def esc(value) -> str:
    return html.escape('' if value is None else str(value))


def num(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


def money(value) -> str:
    v = num(value)
    return '&ndash;' if v is None else f"{v:,.2f}"


def price(value) -> str:
    """A stock price: 2 decimals, 4 under $1."""
    v = num(value)
    if v is None:
        return '&ndash;'
    return f"{v:,.2f}" if abs(v) >= 1 else f"{v:.4f}"


def whole(value) -> str:
    v = num(value)
    return '&ndash;' if v is None else f"{v:,.0f}"


def big(value) -> str:
    """1234567 -> 1.23M"""
    v = num(value)
    if v is None:
        return '&ndash;'
    for limit, suffix in ((1e12, 'T'), (1e9, 'B'), (1e6, 'M'), (1e3, 'K')):
        if abs(v) >= limit:
            return f"{v / limit:,.2f}{suffix}"
    return f"{v:,.0f}"


def pct(value, digits: int = 1, signed: bool = False) -> str:
    """A fraction as a percentage: 0.153 -> 15.3%"""
    v = num(value)
    if v is None:
        return '&ndash;'
    text = f"{v:+.{digits}%}" if signed else f"{v:.{digits}%}"
    if signed and v:
        return f'<span class="{"osa-up" if v > 0 else "osa-down"}">{text}</span>'
    return text


def badge(text, cls: str | None = None, big_badge: bool = False) -> str:
    if text is None or text == '' or (isinstance(text, float) and math.isnan(text)):
        return ''
    cls = BADGE_CLASS.get(str(text), '') if cls is None else cls
    classes = ' '.join(c for c in ('osa-badge', cls, 'osa-big' if big_badge else '') if c)
    return f'<span class="{classes}">{esc(text)}</span>'


def meter(value, maximum: float, label: str) -> str:
    v = num(value)
    width = 0 if v is None else max(0.0, min(100.0, 100 * v / maximum))
    text = '&ndash;' if v is None else f"{v:g}/{maximum:g}"
    return (f'<div class="osa-meter" role="img" aria-label="{esc(label)} {text}"><div class="osa-meter-track">'
            f'<div class="osa-meter-fill" style="width:{width:.0f}%"></div></div><span>{text}</span></div>')


def json_for_script(data) -> str:
    """JSON that is safe inside a <script> element."""
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, default=str)
    return text.replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')


def clean_for_json(value):
    """NaN and infinity are not valid JSON: map them to None (recursively)."""
    if isinstance(value, dict):
        return {k: clean_for_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_for_json(v) for v in value]
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if hasattr(value, 'item'):   # numpy scalars
        return clean_for_json(value.item())
    return value


def crumbs(*items: tuple[str, str | None]) -> str:
    """Breadcrumb that always starts with the referring site, OSA (https://ocacore.com/stocks/)."""
    parts = [f'<a href="{SITE_URL}">{SITE_NAME}</a>']
    for text, href in items:
        parts.append(f'<a href="{esc(href)}">{esc(text)}</a>' if href else f'<span>{esc(text)}</span>')
    sep = '<span aria-hidden="true">/</span>'
    return f'<nav class="osa-crumbs" aria-label="Breadcrumb">{sep.join(parts)}</nav>'


def fragment(kind: str, body: str, product: str = PRODUCT, product_long: str = PRODUCT_LONG) -> str:
    """The include file: one .osa container, no <html>, <head> or <body>. TAM and FAM pass their own names."""
    return (f'<!-- {product} report ({kind}), {VENDOR}. Include file: style with {CSS_FILE}; see {SITE_URL} -->\n'
            f'<div class="osa osa-{kind}">\n{body}\n'
            f'<p class="osa-footer"><a href="{SITE_URL}">{product}</a> ({product_long}) by {VENDOR}. '
            f'{esc(DISCLAIMER)}</p>\n</div>\n')


def standalone_page(title: str, fragment_html: str, css_href: str, description: str = '',
                    product: str = PRODUCT) -> str:
    """A complete page around a fragment, for opening the report straight from disk."""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="{esc(description)}">
<meta name="robots" content="noindex">
<meta name="author" content="{VENDOR}">
<meta name="generator" content="{product}">
<link rel="icon" href="{ICON}">
<link rel="stylesheet" href="{esc(css_href)}">
<title>{esc(title)} | {product}</title>
</head>
<body class="osa-standalone" data-osa-theme="auto">
{fragment_html}</body>
</html>
"""


# Cell formats of sortable_table(): (key, label, type). Types:
#   ticker (link from the row's 'href'), score (0-100 meter), badge, money, pct (fraction), spct (signed
#   fraction), int, dec1, dec2, big (1.2M), text, wrap (text that wraps), date
NUMERIC_TYPES = {'score', 'money', 'price', 'pct', 'spct', 'int', 'dec1', 'dec2', 'big'}


def _cell(kind: str, key: str, row: dict) -> str:
    value = row.get(key)
    v = num(value)
    if kind in NUMERIC_TYPES:
        sort_value = '' if v is None else repr(v)
    elif value is None or (isinstance(value, float) and math.isnan(value)):
        sort_value = ''
    else:                              # text / badge / date / ticker: sort on the text, not on num()=None
        sort_value = esc(value)
    attr = f' data-v="{sort_value}"'
    if kind == 'ticker':
        href = row.get('href')
        inner = f'<a href="{esc(href)}">{esc(value)}</a>' if href else esc(value)
        return f'<td class="osa-tick"{attr}>{inner}</td>'
    if kind == 'score':
        width = 0 if v is None else max(0.0, min(100.0, v))
        text = '&ndash;' if v is None else f"{v:.0f}"
        return (f'<td class="osa-scorecell"{attr}><div class="osa-meter"><div class="osa-meter-track">'
                f'<div class="osa-meter-fill" style="width:{width:.0f}%"></div></div><span>{text}</span></div></td>')
    if kind == 'badge':
        return f'<td{attr}>{badge(value)}</td>'
    formats = {'money': money, 'price': price, 'int': whole, 'big': big, 'pct': pct, 'spct': lambda x: pct(x, signed=True),
               'dec1': lambda x: '&ndash;' if num(x) is None else f"{num(x):.1f}",
               'dec2': lambda x: '&ndash;' if num(x) is None else f"{num(x):.2f}"}
    if kind in formats:
        return f'<td class="osa-num"{attr}>{formats[kind](value)}</td>'
    text = '' if value is None or (isinstance(value, float) and math.isnan(value)) else str(value)
    if kind == 'date':
        text = text[:16]
    if kind == 'wrap':
        return f'<td class="osa-wrap"{attr}><div>{esc(text)}</div></td>'   # a div: cells ignore min-width
    return f'<td{attr}>{esc(text)}</td>'


def sortable_table(table_id: str, columns: list[tuple[str, str, str]], rows: list[dict], sort_key: str,
                   descending: bool = True, search: bool = True, empty: str = 'No tickers.',
                   detail: tuple[str, str] | None = None) -> str:
    """A table sorted by sort_key, with sortable column headings and an optional search box.
    detail=(key, label): that text goes on a full width line under each row (it moves with the row)."""
    order = 'descending' if descending else 'ascending'
    num_class = ' class="osa-num"'
    head = ''.join(
        f'<th data-k="{esc(k)}"{num_class if t in NUMERIC_TYPES else ""} aria-sort="'
        f'{order if k == sort_key else "none"}"><button type="button">{esc(label)}</button></th>'
        for k, label, t in columns)
    body = ''
    for r in rows:
        body += '<tr>' + ''.join(_cell(t, k, r) for k, _, t in columns) + '</tr>'
        text = r.get(detail[0]) if detail else None
        if isinstance(text, str) and text:
            body += (f'<tr class="osa-detail"><td colspan="{len(columns)}"><div><span class="osa-muted">'
                     f'{esc(detail[1])}:</span> {esc(text)}</div></td></tr>')
    if not rows:
        body = f'<tr><td colspan="{len(columns)}" class="osa-muted">{esc(empty)}</td></tr>'
    tools = ''
    if search and rows:
        tools = (f'<div class="osa-toolbar"><input type="search" data-osa-filter="{esc(table_id)}" '
                 f'placeholder="Search..." aria-label="Search the table"><span class="osa-muted" '
                 f'data-osa-count="{esc(table_id)}">{len(rows)} tickers</span></div>')
    return (f'{tools}<div class="osa-table-wrap"><table class="osa-sum osa-sortable" id="{esc(table_id)}">'
            f'<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>')


TABLE_SCRIPT = r"""<script>
(function () {
  'use strict';
  function val(td, numeric) {
    var v = td ? td.getAttribute('data-v') : '';
    if (v === null || v === '') return null;
    return numeric ? Number(v) : v.toLowerCase();
  }
  document.querySelectorAll('table.osa-sortable').forEach(function (table) {
    if (table.dataset.osaSortReady) return;   // a page can include several fragments, each with this
    table.dataset.osaSortReady = '1';         // script: bind every table only once
    var tbody = table.tBodies[0];
    table.tHead.addEventListener('click', function (e) {
      var th = e.target.closest('th'); if (!th) return;
      var ths = Array.prototype.slice.call(th.parentNode.children), i = ths.indexOf(th);
      var numeric = th.className.indexOf('osa-num') >= 0;
      var dir = th.getAttribute('aria-sort') === 'descending' ? 1 : th.getAttribute('aria-sort') === 'ascending' ? -1 : (numeric ? -1 : 1);
      ths.forEach(function (h) { h.setAttribute('aria-sort', 'none'); });
      th.setAttribute('aria-sort', dir < 0 ? 'descending' : 'ascending');
      var groups = [];   // a row and its detail line (tr.osa-detail) move together
      Array.prototype.forEach.call(tbody.rows, function (r) {
        if (r.className.indexOf('osa-detail') >= 0 && groups.length) groups[groups.length - 1].push(r);
        else groups.push([r]);
      });
      groups.sort(function (a, b) {
        var x = val(a[0].cells[i], numeric), y = val(b[0].cells[i], numeric);
        if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;   // blanks last
        return (numeric ? x - y : x.localeCompare(y, undefined, {numeric: true})) * dir;
      });
      groups.forEach(function (g) { g.forEach(function (r) { tbody.appendChild(r); }); });
    });
  });
  document.querySelectorAll('input[data-osa-filter]').forEach(function (input) {
    if (input.dataset.osaFilterReady) return;
    input.dataset.osaFilterReady = '1';
    var id = input.getAttribute('data-osa-filter'), table = document.getElementById(id);
    var count = document.querySelector('[data-osa-count="' + id + '"]');
    input.addEventListener('input', function () {
      var q = input.value.trim().toLowerCase(), shown = 0, total = 0, rows = table.tBodies[0].rows, hit = true;
      for (var i = 0; i < rows.length; i++) {
        if (rows[i].className.indexOf('osa-detail') >= 0) { rows[i].hidden = !hit; continue; }
        var next = rows[i + 1], text = rows[i].textContent;
        if (next && next.className.indexOf('osa-detail') >= 0) text += ' ' + next.textContent;
        hit = !q || text.toLowerCase().indexOf(q) >= 0;
        rows[i].hidden = !hit; total++; if (hit) shown++;
      }
      if (count) count.textContent = shown + ' of ' + total + ' tickers';
    });
  });
})();
</script>"""

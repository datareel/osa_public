# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Shared HTML helpers.

Every report is built as a fragment: one <div class="osa"> with no <html>, <head> or <body>, so a
PHP page with its own header and top, left and bottom menus can include it. The look comes from
the separate stylesheet osa_trend.css (every rule scoped to .osa). standalone_page() wraps a
fragment into a complete page for viewing straight from disk.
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
CSS_FILE = 'osa_trend.css'
CSS_SOURCE = Path(__file__).resolve().parent / 'static' / CSS_FILE

ACTION_CLASS = {'BUY': 'osa-buy', 'SELL': 'osa-sell', 'SHORT SELL': 'osa-short', 'HOLD': ''}
TREND_CLASS = {'Bullish': 'osa-buy', 'Bearish': 'osa-sell', 'Sideways': ''}
RISK_CLASS = {'High': 'osa-sell', 'Moderate': 'osa-warn', 'Low': ''}
BIAS_CLASS = {'Bullish': 'osa-buy', 'Bearish': 'osa-sell', 'Neutral': ''}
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


def whole(value) -> str:
    v = num(value)
    return '&ndash;' if v is None else f"{v:,.0f}"


def pct(value, digits: int = 1) -> str:
    v = num(value)
    return '&ndash;' if v is None else f"{v:.{digits}%}"


def pct_from(value, close) -> str:
    v, c = num(value), num(close)
    if v is None or not c:
        return ''
    change = v / c - 1
    cls = 'osa-up' if change > 0 else 'osa-down' if change < 0 else ''
    return f'<span class="{cls}">{change:+.1%}</span>'


def badge(text, cls: str = '', big: bool = False) -> str:
    classes = ' '.join(c for c in ('osa-badge', cls, 'osa-big' if big else '') if c)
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


def fragment(kind: str, body: str) -> str:
    """The include file: one .osa container, no <html>, <head> or <body>."""
    return (f'<!-- {PRODUCT} report ({kind}), {VENDOR}. Include file: style with {CSS_FILE}; see {SITE_URL} -->\n'
            f'<div class="osa osa-{kind}">\n{body}\n'
            f'<p class="osa-footer"><a href="{SITE_URL}">{PRODUCT}</a> ({PRODUCT_LONG}) by {VENDOR}. '
            f'{esc(DISCLAIMER)}</p>\n</div>\n')


def standalone_page(title: str, fragment_html: str, css_href: str, description: str = '') -> str:
    """A complete page around a fragment, for opening the report straight from disk."""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="{esc(description)}">
<meta name="robots" content="noindex">
<meta name="author" content="{VENDOR}">
<meta name="generator" content="{PRODUCT}">
<link rel="icon" href="{ICON}">
<link rel="stylesheet" href="{esc(css_href)}">
<title>{esc(title)} | {PRODUCT}</title>
</head>
<body class="osa-standalone" data-osa-theme="auto">
{fragment_html}</body>
</html>
"""

# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""html_text: the fixed texts of the SIP pages (html.py), byte for byte the reference engine's sip_html_text.h. The
page parity tests compare whole fragments, so a changed text here shows up as a failed byte-equal test."""

TABLE_SCRIPT = (

    '<script>\n'

    '(function () {\n'

    "  'use strict';\n"

    '  function val(td, numeric) {\n'

    "    var v = td ? td.getAttribute('data-v') : '';\n"

    "    if (v === null || v === '') return null;\n"

    '    return numeric ? Number(v) : v.toLowerCase();\n'

    '  }\n'

    "  document.querySelectorAll('table.osa-sortable').forEach(function (table) {\n"

    '    if (table.dataset.osaSortReady) return;   // a page can include several fragments, each with thi'

    's\n'

    "    table.dataset.osaSortReady = '1';         // script: bind every table only once\n"

    '    var tbody = table.tBodies[0];\n'

    "    table.tHead.addEventListener('click', function (e) {\n"

    "      var th = e.target.closest('th'); if (!th) return;\n"

    '      var ths = Array.prototype.slice.call(th.parentNode.children), i = ths.indexOf(th);\n'

    "      var numeric = th.className.indexOf('osa-num') >= 0;\n"

    "      var dir = th.getAttribute('aria-sort') === 'descending' ? 1 : th.getAttribute('aria-sort') ==="

    " 'ascending' ? -1 : (numeric ? -1 : 1);\n"

    "      ths.forEach(function (h) { h.setAttribute('aria-sort', 'none'); });\n"

    "      th.setAttribute('aria-sort', dir < 0 ? 'descending' : 'ascending');\n"

    '      var groups = [];   // a row and its detail line (tr.osa-detail) move together\n'

    '      Array.prototype.forEach.call(tbody.rows, function (r) {\n'

    "        if (r.className.indexOf('osa-detail') >= 0 && groups.length) groups[groups.length - 1].push("

    'r);\n'

    '        else groups.push([r]);\n'

    '      });\n'

    '      groups.sort(function (a, b) {\n'

    '        var x = val(a[0].cells[i], numeric), y = val(b[0].cells[i], numeric);\n'

    '        if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;   // blanks last\n'

    '        return (numeric ? x - y : x.localeCompare(y, undefined, {numeric: true})) * dir;\n'

    '      });\n'

    '      groups.forEach(function (g) { g.forEach(function (r) { tbody.appendChild(r); }); });\n'

    '    });\n'

    '  });\n'

    "  document.querySelectorAll('input[data-osa-filter]').forEach(function (input) {\n"

    '    if (input.dataset.osaFilterReady) return;\n'

    "    input.dataset.osaFilterReady = '1';\n"

    "    var id = input.getAttribute('data-osa-filter'), table = document.getElementById(id);\n"

    '    var count = document.querySelector(\'[data-osa-count="\' + id + \'"]\');\n'

    "    input.addEventListener('input', function () {\n"

    '      var q = input.value.trim().toLowerCase(), shown = 0, total = 0, rows = table.tBodies[0].rows, '

    'hit = true;\n'

    '      for (var i = 0; i < rows.length; i++) {\n'

    "        if (rows[i].className.indexOf('osa-detail') >= 0) { rows[i].hidden = !hit; continue; }\n"

    '        var next = rows[i + 1], text = rows[i].textContent;\n'

    "        if (next && next.className.indexOf('osa-detail') >= 0) text += ' ' + next.textContent;\n"

    '        hit = !q || text.toLowerCase().indexOf(q) >= 0;\n'

    '        rows[i].hidden = !hit; total++; if (hit) shown++;\n'

    '      }\n'

    "      if (count) count.textContent = shown + ' of ' + total + ' tickers';\n"

    '    });\n'

    '  });\n'

    '})();\n'

    '</script>'

)

ICON = (

    'data:image/x-icon;base64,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'

    'd2vwfZ4DQ5WjJ+RcAAAAASUVORK5CYII='

)

DISCLAIMER = (

    'Rules based estimate from public market data. It is not financial advice and it cannot foresee event'

    's that move a stock. Do your own research.'

)

SITE_URL = 'https://ocacore.com/stocks/'

SITE_NAME = 'OSA'

PRODUCT = 'OSA SIP'

PRODUCT_LONG = 'Open Stock Analysis Stocks In Play Model'

VENDOR = 'Datareel Software Development'

CSS_FILE = 'osa_sip.css'

REPORT_TITLE = 'Stocks in play'

REPORT_DESCRIPTION = 'Day trade top 10: stocks in play with buy, stop and sell targets for the next session'

SELL_SHARE = '25%'

STYLESHEET = (

    '/* OSA SIP (Open Stock Analysis Stocks In Play Model) report styles, from the OSA TAM styles.\n'

    ' * Datareel Software Development.\n'

    ' *\n'

    ' * Every rule is scoped to the .osa container (class names start with osa-), so the reports can be\n'

    ' * included in any page, for example a PHP page with its own header and top, left and bottom menus,\n'

    ' * without changing the rest of that page. The layout follows the width of the .osa container\n'

    ' * (container queries), so it works next to a left menu as well as full width, on desktop and phones'

    '.\n'

    ' *\n'

    ' * Dark mode: add data-osa-theme="auto" to <html> or <body> (or any parent of .osa) to follow the\n'

    " * reader's light / dark setting; without it the reports stay light.\n"

    ' *\n'

    ' * Written by osa_sip_analyzer.py into ~/osa_data/screeners/sip/css/osa_sip.css on every run.\n'

    ' */\n'

    '\n'

    '.osa {\n'

    '  --osa-bg: #f4f3ef; --osa-surface: #ffffff; --osa-surface-2: #f2f1ec; --osa-border: #e1dfd7;\n'

    '  --osa-text: #121211; --osa-text-2: #4d4c48; --osa-muted: #85837b;\n'

    '  --osa-accent: #1f6fd1; --osa-up: #0b7a0b; --osa-down: #c0392b;\n'

    '  --osa-buy-bg: #e1f3e1; --osa-buy-fg: #0b6b0b; --osa-sell-bg: #fbe4e1; --osa-sell-fg: #b03228;\n'

    '  --osa-short-bg: #f5d4cf; --osa-short-fg: #8e1f16; --osa-hold-bg: #ecebe6; --osa-hold-fg: #4a4945;\n'

    '  --osa-warn-bg: #fdf0d5; --osa-warn-fg: #8a5a00; --osa-bar: #1f6fd1; --osa-track: #e6e4dd;\n'

    '  --osa-shadow: 0 1px 2px rgba(20,20,10,.05), 0 2px 8px rgba(20,20,10,.05);\n'

    '  --osa-radius: 14px;\n'

    '  container: osa / inline-size;\n'

    '  box-sizing: border-box;\n'

    '  max-width: 1240px;\n'

    '  margin: 0 auto;\n'

    '  padding: 20px;\n'

    '  background: var(--osa-bg);\n'

    '  color: var(--osa-text);\n'

    '  font: 15px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;\n'

    '  text-align: left;\n'

    '  border-radius: var(--osa-radius);\n'

    '}\n'

    '@media (prefers-color-scheme: dark) {\n'

    '  [data-osa-theme="auto"] .osa, .osa[data-osa-theme="auto"] {\n'

    '    --osa-bg: #111211; --osa-surface: #1a1b1a; --osa-surface-2: #232422; --osa-border: #33342f;\n'

    '    --osa-text: #f0efea; --osa-text-2: #c6c5bc; --osa-muted: #8f8e86;\n'

    '    --osa-accent: #4b93eb; --osa-up: #57c957; --osa-down: #ef6b5e;\n'

    '    --osa-buy-bg: #163a16; --osa-buy-fg: #85de85; --osa-sell-bg: #45201c; --osa-sell-fg: #f3a197;\n'

    '    --osa-short-bg: #55221c; --osa-short-fg: #ffb6ab; --osa-hold-bg: #2b2c29; --osa-hold-fg: #c6c5bc'

    ';\n'

    '    --osa-warn-bg: #40321a; --osa-warn-fg: #f1c565; --osa-bar: #4b93eb; --osa-track: #33342f;\n'

    '    --osa-shadow: none;\n'

    '  }\n'

    '}\n'

    '[data-osa-theme="dark"] .osa, .osa[data-osa-theme="dark"] {\n'

    '  --osa-bg: #111211; --osa-surface: #1a1b1a; --osa-surface-2: #232422; --osa-border: #33342f;\n'

    '  --osa-text: #f0efea; --osa-text-2: #c6c5bc; --osa-muted: #8f8e86;\n'

    '  --osa-accent: #4b93eb; --osa-up: #57c957; --osa-down: #ef6b5e;\n'

    '  --osa-buy-bg: #163a16; --osa-buy-fg: #85de85; --osa-sell-bg: #45201c; --osa-sell-fg: #f3a197;\n'

    '  --osa-short-bg: #55221c; --osa-short-fg: #ffb6ab; --osa-hold-bg: #2b2c29; --osa-hold-fg: #c6c5bc;\n'

    '  --osa-warn-bg: #40321a; --osa-warn-fg: #f1c565; --osa-bar: #4b93eb; --osa-track: #33342f;\n'

    '  --osa-shadow: none;\n'

    '}\n'

    '.osa *, .osa *::before, .osa *::after { box-sizing: border-box; }\n'

    '.osa a { color: var(--osa-accent); text-decoration: none; }\n'

    '.osa a:hover { text-decoration: underline; }\n'

    '.osa h1, .osa h2, .osa p, .osa ul, .osa dl, .osa figure { margin: 0; padding: 0; }\n'

    '.osa h1 { font-size: 30px; line-height: 1.15; letter-spacing: -.02em; font-weight: 700; color: var(-'

    '-osa-text); }\n'

    '.osa h2 { font-size: 17px; line-height: 1.3; margin-bottom: 12px; font-weight: 650; color: var(--osa'

    '-text); }\n'

    '.osa img { max-width: 100%; height: auto; }\n'

    '.osa .osa-muted { color: var(--osa-muted); }\n'

    '.osa .osa-small { color: var(--osa-muted); font-size: 12.5px; margin-top: 3px; }\n'

    '.osa .osa-up { color: var(--osa-up); }\n'

    '.osa .osa-down { color: var(--osa-down); }\n'

    '\n'

    '/* Breadcrumb back to the site */\n'

    '.osa .osa-crumbs { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; font-size: 13.5px;'

    '\n'

    '  color: var(--osa-muted); margin-bottom: 14px; }\n'

    '.osa .osa-crumbs span[aria-hidden] { color: var(--osa-border); }\n'

    '\n'

    '/* Header card of a ticker report */\n'

    '.osa .osa-hero { display: grid; grid-template-columns: 1fr auto; gap: 18px; align-items: center;\n'

    '  background: var(--osa-surface); border: 1px solid var(--osa-border); border-radius: var(--osa-radi'

    'us);\n'

    '  box-shadow: var(--osa-shadow); padding: 22px 24px; margin-bottom: 18px; }\n'

    '.osa .osa-price { font-size: 26px; font-weight: 700; margin-top: 6px; font-variant-numeric: tabular-'

    'nums; }\n'

    '.osa .osa-price small { font-size: 14px; font-weight: 500; color: var(--osa-muted); margin-left: 8px'

    '; }\n'

    '.osa .osa-why { margin-top: 12px; color: var(--osa-text-2); max-width: 70ch; }\n'

    '.osa .osa-hero-side { text-align: right; display: grid; gap: 10px; justify-items: end; }\n'

    '.osa .osa-ring { --p: 50; width: 92px; height: 92px; border-radius: 50%; display: grid; place-items:'

    ' center;\n'

    '  background: conic-gradient(var(--osa-bar) calc(var(--p) * 1%), var(--osa-track) 0); }\n'

    '.osa .osa-ring > div { width: 72px; height: 72px; border-radius: 50%; background: var(--osa-surface)'

    ';\n'

    '  display: grid; place-items: center; align-content: center; gap: 2px; text-align: center; line-heig'

    'ht: 1.05; }\n'

    '.osa .osa-ring b { font-size: 24px; }\n'

    '/* Stacked and centered so the one-word label sits where the inner circle is widest, not on the ring'

    '. */\n'

    '.osa .osa-ring span { font-size: 10px; color: var(--osa-muted); white-space: nowrap; }\n'

    '\n'

    '/* Badges */\n'

    '.osa .osa-badge { display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 12.5px; '

    'font-weight: 650;\n'

    '  line-height: 1.5; white-space: nowrap; background: var(--osa-hold-bg); color: var(--osa-hold-fg); '

    '}\n'

    '.osa .osa-badge.osa-big { font-size: 17px; padding: 6px 16px; }\n'

    '.osa .osa-badge.osa-buy { background: var(--osa-buy-bg); color: var(--osa-buy-fg); }\n'

    '.osa .osa-badge.osa-sell { background: var(--osa-sell-bg); color: var(--osa-sell-fg); }\n'

    '.osa .osa-badge.osa-short { background: var(--osa-short-bg); color: var(--osa-short-fg); }\n'

    '.osa .osa-badge.osa-warn { background: var(--osa-warn-bg); color: var(--osa-warn-fg); }\n'

    '.osa .osa-badges { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }\n'

    '\n'

    '/* Cards */\n'

    '.osa .osa-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 16'

    'px; }\n'

    '.osa .osa-card { background: var(--osa-surface); border: 1px solid var(--osa-border); border-radius:'

    ' var(--osa-radius);\n'

    '  box-shadow: var(--osa-shadow); padding: 18px 20px; min-width: 0; }\n'

    '.osa .osa-wide { grid-column: 1 / -1; }\n'

    '.osa .osa-kv { display: grid; grid-template-columns: auto 1fr; gap: 6px 16px; }\n'

    '.osa .osa-kv dt { color: var(--osa-text-2); margin: 0; }\n'

    '.osa .osa-kv dd { margin: 0; text-align: right; font-variant-numeric: tabular-nums; }\n'

    '.osa .osa-note { margin-top: 10px; padding: 10px 12px; border-radius: 10px; background: var(--osa-su'

    'rface-2);\n'

    '  color: var(--osa-text-2); font-size: 14px; }\n'

    '.osa .osa-checks { margin: 10px 0 0; padding-left: 18px; color: var(--osa-text-2); font-size: 14px; '

    '}\n'

    '\n'

    '/* Tables */\n'

    '.osa table { border-collapse: collapse; width: 100%; margin: 0; font-variant-numeric: tabular-nums;\n'

    '  background: transparent; color: inherit; font-size: inherit; border: 0; }\n'

    '.osa th, .osa td { padding: 7px 8px; border: 0; border-bottom: 1px solid var(--osa-border); text-ali'

    'gn: left;\n'

    '  vertical-align: top; background: transparent; color: inherit; }\n'

    '.osa th { color: var(--osa-text-2); font-weight: 600; font-size: 13px; }\n'

    '.osa .osa-num { text-align: right; }\n'

    '.osa tr:last-child td { border-bottom: 0; }\n'

    '\n'

    '/* Meters */\n'

    '.osa .osa-meter { display: flex; align-items: center; gap: 10px; }\n'

    '.osa .osa-meter-track { flex: 1; height: 8px; border-radius: 99px; background: var(--osa-track); ove'

    'rflow: hidden;\n'

    '  min-width: 50px; }\n'

    '.osa .osa-meter-fill { height: 100%; background: var(--osa-bar); border-radius: 99px; }\n'

    '.osa .osa-meter span { font-size: 13px; color: var(--osa-text-2); min-width: 3.2em; text-align: righ'

    't; }\n'

    '\n'

    '/* Catalysts */\n'

    '.osa .osa-catalysts { list-style: none; }\n'

    '.osa .osa-catalysts li { display: grid; grid-template-columns: 2.4em 8em 1fr; gap: 8px; padding: 9px'

    ' 0;\n'

    '  border-bottom: 1px solid var(--osa-border); margin: 0; }\n'

    '.osa .osa-catalysts li:last-child { border-bottom: 0; }\n'

    '.osa .osa-catalysts .osa-n { color: var(--osa-muted); font-variant-numeric: tabular-nums; }\n'

    '.osa .osa-catalysts time { color: var(--osa-text-2); font-size: 13px; }\n'

    '.osa .osa-catalysts .osa-src { color: var(--osa-muted); font-size: 13px; }\n'

    '\n'

    '/* Charts */\n'

    '.osa figure img { display: block; width: 100%; height: auto; border-radius: 10px; border: 1px solid '

    'var(--osa-border);\n'

    '  background: #fff; }\n'

    '.osa figcaption { color: var(--osa-muted); font-size: 13px; margin-top: 6px; }\n'

    '.osa .osa-footer { margin-top: 20px; color: var(--osa-muted); font-size: 13px; }\n'

    '\n'

    '/* Summary table */\n'

    '.osa .osa-sub { color: var(--osa-text-2); margin-top: 4px; }\n'

    '.osa .osa-live { font-size: 12px; color: var(--osa-muted); }\n'

    '.osa .osa-stats { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }\n'

    '.osa .osa-toolbar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 16px 0 1'

    '2px; }\n'

    '.osa .osa-toolbar input, .osa .osa-toolbar select { font: inherit; color: var(--osa-text); backgroun'

    'd: var(--osa-surface);\n'

    '  border: 1px solid var(--osa-border); border-radius: 10px; padding: 8px 12px; margin: 0; height: au'

    'to; }\n'

    '.osa .osa-toolbar input { flex: 1 1 220px; max-width: 360px; }\n'

    '/* iPhone and iPad Safari zoom the page into a field with text under 16px: not on touch screens */\n'

    '@media (hover: none) and (pointer: coarse) {\n'

    '  .osa .osa-toolbar input, .osa .osa-toolbar select { font-size: 16px; }\n'

    '}\n'

    '.osa .osa-table-wrap { overflow-x: auto; background: var(--osa-surface); border: 1px solid var(--osa'

    '-border);\n'

    '  border-radius: var(--osa-radius); box-shadow: var(--osa-shadow); -webkit-overflow-scrolling: touch'

    '; }\n'

    '.osa .osa-sum th { position: sticky; top: 0; background: var(--osa-surface); white-space: nowrap; z-'

    'index: 2; }\n'

    '.osa .osa-sum th button { all: unset; cursor: pointer; display: inline-flex; gap: 4px; align-items: '

    'center; }\n'

    '.osa .osa-sum th button:focus-visible { outline: 2px solid var(--osa-accent); outline-offset: 2px; b'

    'order-radius: 4px; }\n'

    '.osa .osa-sum th[aria-sort="ascending"] button::after { content: "\\25B2"; font-size: 9px; color: var'

    '(--osa-accent); }\n'

    '.osa .osa-sum th[aria-sort="descending"] button::after { content: "\\25BC"; font-size: 9px; color: va'

    'r(--osa-accent); }\n'

    '.osa .osa-sum td { white-space: nowrap; }\n'

    '.osa .osa-sum tbody tr:hover td { background: var(--osa-surface-2); }\n'

    '.osa .osa-sum .osa-tick { position: sticky; left: 0; background: var(--osa-surface); font-weight: 70'

    '0; z-index: 1; }\n'

    '.osa .osa-sum tbody tr:hover .osa-tick { background: var(--osa-surface-2); }\n'

    '.osa .osa-sum .osa-scorecell { min-width: 120px; }\n'

    '.osa .osa-sum td.osa-wrap { white-space: normal; }\n'

    '.osa .osa-sum td.osa-wrap > div { min-width: 260px; max-width: 460px; }\n'

    '/* A full width line of text under a table row (sortable_table detail=...) */\n'

    '.osa .osa-sum tr:has(+ tr.osa-detail) td { border-bottom: 0; padding-bottom: 2px; }\n'

    '.osa .osa-sum tr.osa-detail td { white-space: normal; padding-top: 0; font-size: 13px; color: var(--'

    'osa-text-2); }\n'

    '.osa .osa-sum tbody tr.osa-detail:hover td { background: transparent; }\n'

    '/* keep the line inside the visible part of a table that scrolls sideways (narrow screens) */\n'

    '.osa .osa-sum tr.osa-detail td > div { position: sticky; left: 8px; max-width: calc(100cqw - 56px); '

    '}\n'

    '\n'

    '/* Watch list index: one collapsible section per watch list */\n'

    '.osa .osa-wl-tools { display: flex; flex-wrap: wrap; gap: 8px; margin: 16px 0 12px; }\n'

    '.osa .osa-wl-tools button { font: inherit; font-size: 13.5px; color: var(--osa-text); background: va'

    'r(--osa-surface);\n'

    '  border: 1px solid var(--osa-border); border-radius: 10px; padding: 6px 12px; cursor: pointer; marg'

    'in: 0; }\n'

    '.osa .osa-wl-tools button:hover { border-color: var(--osa-accent); }\n'

    '.osa .osa-wl { background: var(--osa-surface); border: 1px solid var(--osa-border); border-radius: v'

    'ar(--osa-radius);\n'

    '  box-shadow: var(--osa-shadow); margin: 0 0 12px; overflow: hidden; }\n'

    '.osa .osa-wl > summary { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; padding'

    ': 14px 18px;\n'

    '  cursor: pointer; list-style: none; }\n'

    '.osa .osa-wl > summary::-webkit-details-marker { display: none; }\n'

    '.osa .osa-wl > summary::before { content: "\\25B8"; display: inline-block; width: 1em; text-align: ce'

    'nter;\n'

    '  color: var(--osa-muted); }\n'

    '.osa .osa-wl[open] > summary::before { content: "\\25BE"; }\n'

    '.osa .osa-wl > summary:focus-visible { outline: 2px solid var(--osa-accent); outline-offset: -2px; }'

    '\n'

    '.osa .osa-wl-name { font-size: 16px; font-weight: 650; }\n'

    '.osa .osa-wl-count { color: var(--osa-muted); font-size: 13.5px; }\n'

    '.osa .osa-wl-badges { display: flex; flex-wrap: wrap; gap: 6px; }\n'

    '.osa .osa-wl-link { margin-left: auto; font-size: 13.5px; white-space: nowrap; }\n'

    '.osa .osa-wl-body { border-top: 1px solid var(--osa-border); overflow-x: auto; -webkit-overflow-scro'

    'lling: touch; }\n'

    '.osa .osa-wl-body .osa-note { margin: 10px 14px 14px; }\n'

    '.osa .osa-wl-table th, .osa .osa-wl-table td { white-space: nowrap; }\n'

    '.osa .osa-wl-table th:first-child, .osa .osa-wl-table td:first-child { padding-left: 18px; }\n'

    '.osa .osa-wl-table th:last-child, .osa .osa-wl-table td:last-child { padding-right: 18px; }\n'

    '.osa .osa-wl-table .osa-tick { font-weight: 700; }\n'

    '.osa .osa-wl-table tbody tr:hover td { background: var(--osa-surface-2); }\n'

    '.osa .osa-runinfo { margin-top: 6px; font-size: 13px; color: var(--osa-muted); }\n'

    '\n'

    '/* Day trade top 10 (OSA SIP): a card per stock with its buy, stop and sell levels */\n'

    '.osa .osa-dt-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap'

    ': 16px; }\n'

    '.osa .osa-dt h3 { margin: 0; font-size: 22px; font-weight: 700; }\n'

    '.osa .osa-dt-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 10px; }\n'

    '.osa .osa-dt-rank { color: var(--osa-muted); font-weight: 700; font-variant-numeric: tabular-nums; }'

    '\n'

    '.osa .osa-dt-company { font-size: 13.5px; flex: 1 1 auto; min-width: 0; overflow: hidden; text-overf'

    'low: ellipsis;\n'

    '  white-space: nowrap; }\n'

    '.osa .osa-dt-score { margin-left: auto; font-size: 20px; font-weight: 700; color: var(--osa-accent);'

    '\n'

    '  font-variant-numeric: tabular-nums; }\n'

    '.osa .osa-dt-score::after { content: "/100"; font-size: 12px; color: var(--osa-muted); font-weight: '

    '500; }\n'

    '.osa .osa-dt-plan { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 12px; }\n'

    '.osa .osa-dt-plan > div { border: 1px solid var(--osa-border); border-radius: 10px; padding: 10px 12'

    'px; }\n'

    '.osa .osa-dt-plan span { display: block; font-size: 12px; color: var(--osa-text-2); text-transform: '

    'uppercase;\n'

    '  letter-spacing: .03em; }\n'

    '.osa .osa-dt-plan b { display: block; font-size: 20px; font-variant-numeric: tabular-nums; margin-bo'

    'ttom: 6px; }\n'

    '.osa .osa-dt-buy { background: var(--osa-buy-bg); }\n'

    '.osa .osa-dt-stop { background: var(--osa-sell-bg); }\n'

    '.osa .osa-dt-sell { grid-column: 1 / -1; }\n'

    '.osa .osa-dt-sell ol { list-style: none; margin: 6px 0 0; padding: 0; display: grid;\n'

    '  grid-template-columns: repeat(4, 1fr); gap: 8px; }\n'

    '.osa .osa-dt-sell li { font-variant-numeric: tabular-nums; font-size: 15px; }\n'

    '.osa .osa-dt-sell li b { display: block; font-size: 12px; font-weight: 600; color: var(--osa-text-2)'

    '; margin: 0; }\n'

    '.osa .osa-dt-sell li .osa-up { display: block; font-size: 12.5px; }\n'

    '.osa .osa-dt-warn { margin-top: 12px; padding: 10px 12px; border-radius: 10px; background: var(--osa'

    '-sell-bg);\n'

    '  color: var(--osa-sell-fg); border: 1px solid currentColor; }\n'

    '.osa .osa-dt-warn b { text-transform: uppercase; letter-spacing: .04em; font-size: 12.5px; }\n'

    '.osa .osa-dt-warn ul, .osa .osa-dt-rules { margin: 6px 0 0; padding-left: 18px; font-size: 13.5px; }'

    '\n'

    '.osa .osa-dt-rules { color: var(--osa-text-2); margin-top: 10px; }\n'

    '.osa .osa-dt-total { font-weight: 700; font-variant-numeric: tabular-nums; }\n'

    '.osa .osa-dt-total.osa-up { color: var(--osa-up); }\n'

    '.osa .osa-dt-total.osa-down { color: var(--osa-down); }\n'

    '/* Intraday timing, live buy/chase state, trend cycle and charts */\n'

    '.osa .osa-dt-timing { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }\n'

    '.osa .osa-dt-timing > div { flex: 1 1 30%; min-width: 92px; border: 1px solid var(--osa-border);\n'

    '  border-radius: 10px; padding: 6px 10px; }\n'

    '.osa .osa-dt-timing span { display: block; font-size: 11px; color: var(--osa-text-2); text-transform'

    ': uppercase;\n'

    '  letter-spacing: .03em; }\n'

    '.osa .osa-dt-timing b { font-variant-numeric: tabular-nums; font-size: 14px; }\n'

    '.osa .osa-dt-state { margin: 10px 0 0; font-size: 13.5px; }\n'

    '.osa .osa-dt-cycle { margin: 6px 0 0; color: var(--osa-text-2); }\n'

    '.osa .osa-dt-chart, .osa .osa-dt-summary { margin: 12px 0 0; }\n'

    '.osa .osa-dt-chart img, .osa .osa-dt-summary img { width: 100%; height: auto; border: 1px solid var('

    '--osa-border);\n'

    '  border-radius: 10px; background: #fff; }\n'

    '.osa .osa-dt-summary { margin: 12px 0 18px; }\n'

    '.osa .osa-dt-extrap { margin: 8px 0 0; padding: 6px 10px; border-radius: 8px; font-size: 12.5px;\n'

    '  background: var(--osa-sell-bg); color: var(--osa-text-2); }\n'

    '.osa .osa-dt-style { margin: 10px 0 0; font-size: 13.5px; }\n'

    '.osa .osa-dt-timing-note { margin: 6px 0 0; color: var(--osa-text-2); }\n'

    '.osa .osa-zoom { cursor: zoom-in; }\n'

    '\n'

    '/* Paper trader page (osa_sip/broker/report.py): goal meters and the net P&L chart */\n'

    '.osa .osa-goal { margin: 10px 0 14px; }\n'

    '.osa .osa-goal-head { display: flex; justify-content: space-between; gap: 12px; font-size: 14px; mar'

    'gin-bottom: 6px;\n'

    '  font-variant-numeric: tabular-nums; }\n'

    '.osa .osa-goal .osa-meter-track { height: 10px; }\n'

    '.osa .osa-meter-fill.osa-goal-met { background: var(--osa-up); }\n'

    '.osa svg.osa-eq { display: block; width: 100%; height: auto; margin-top: 12px; }\n'

    '.osa .osa-eq-grid { stroke: var(--osa-border); stroke-width: 1; }\n'

    '.osa .osa-eq-zero { stroke: var(--osa-muted); stroke-width: 1.2; }\n'

    '.osa .osa-eq-label { fill: var(--osa-muted); font-size: 10.5px; font-variant-numeric: tabular-nums; '

    '}\n'

    '.osa .osa-eq-pnl { fill: none; stroke: var(--osa-accent); stroke-width: 2; stroke-linejoin: round; }'

    '\n'

    '.osa .osa-eq-dot { fill: var(--osa-accent); stroke: var(--osa-surface); stroke-width: 1.5; }\n'

    '.osa .osa-eq-goal { fill: none; stroke: var(--osa-up); stroke-width: 1.5; stroke-dasharray: 5 4; }\n'

    '.osa .osa-eq-key { display: inline-block; width: 18px; height: 0; vertical-align: middle; margin: 0 '

    '4px 0 10px;\n'

    '  border-top: 2px solid var(--osa-accent); }\n'

    '.osa .osa-eq-key:first-child { margin-left: 0; }\n'

    '.osa .osa-eq-key-goal { border-top: 2px dashed var(--osa-up); }\n'

    '\n'

    '/* Click-to-enlarge lightbox for the day trade charts (built by osa_all_pages.js on the site). The\n'

    '   overlay is appended to <body>, outside .osa, so these rules are not scoped under .osa. */\n'

    'body.osa-lightbox-open { overflow: hidden; }\n'

    '.osa-lightbox { position: fixed; inset: 0; z-index: 1200; display: flex; align-items: center;\n'

    '  justify-content: center; padding: 24px; background: rgba(12, 12, 12, .86); cursor: zoom-out; }\n'

    '.osa-lightbox[hidden] { display: none; }\n'

    '.osa-lightbox img { max-width: 96vw; max-height: 92vh; width: auto; height: auto; border-radius: 10p'

    'x;\n'

    '  background: #fff; box-shadow: 0 12px 48px rgba(0, 0, 0, .5); cursor: default; }\n'

    '.osa-lightbox-close { position: absolute; top: 14px; right: 18px; width: 40px; height: 40px; border:'

    ' 0;\n'

    '  border-radius: 50%; background: rgba(255, 255, 255, .16); color: #fff; font-size: 24px; line-heigh'

    't: 1;\n'

    '  cursor: pointer; }\n'

    '.osa-lightbox-close:hover { background: rgba(255, 255, 255, .3); }\n'

    '\n'

    '/* Narrow containers: phones, or a narrow column next to a left menu */\n'

    '@container osa (max-width: 720px) {\n'

    '  .osa h1 { font-size: 24px; }\n'

    '  .osa .osa-hero { grid-template-columns: 1fr; padding: 18px; }\n'

    '  .osa .osa-hero-side { text-align: left; justify-items: start; grid-auto-flow: column; align-items:'

    ' center; }\n'

    '  .osa .osa-grid { grid-template-columns: 1fr; }\n'

    '  .osa .osa-card { padding: 16px; }\n'

    '  .osa .osa-catalysts li { grid-template-columns: 2.2em 1fr; }\n'

    '  .osa .osa-catalysts li > div { grid-column: 1 / -1; }\n'

    '  .osa .osa-wl > summary { padding: 12px 14px; }\n'

    '  .osa .osa-wl-link { margin-left: 0; flex-basis: 100%; }\n'

    '  .osa .osa-dt-grid { grid-template-columns: 1fr; }\n'

    '  .osa .osa-dt-sell ol { grid-template-columns: repeat(2, 1fr); }\n'

    '}\n'

    '@media (max-width: 720px) {\n'

    '  .osa { padding: 12px; border-radius: 0; }\n'

    '}\n'

    '@media print {\n'

    '  .osa .osa-toolbar, .osa .osa-wl-tools { display: none; }\n'

    '  .osa .osa-card, .osa .osa-hero { box-shadow: none; }\n'

    '}\n'

    '\n'

    '/* Stand-alone pages (opened straight from disk): a plain page around the .osa container */\n'

    'body.osa-standalone { margin: 0; background: #f4f3ef; }\n'

    '@media (prefers-color-scheme: dark) { body.osa-standalone[data-osa-theme="auto"] { background: #1112'

    '11; } }\n'

    'body.osa-standalone .osa { border-radius: 0; }\n'

)

MOVERS_TITLE_PRE = 'Pre-market gainers'

MOVERS_INTRO_PRE = (

    "up the most ahead of the open (pre-market change), biggest gainer first - this morning's gap-ups and"

    ' the field the day trade list is chosen from.'

)

MOVERS_TITLE_REGULAR = 'Intraday gainers'

MOVERS_INTRO_REGULAR = 'up the most so far today, biggest gainer first.'

MOVERS_TITLE_POST = 'After-hours gainers'

MOVERS_INTRO_POST = (

    'up the most after the close (after-hours change), biggest gainer first - the post-close runners in p'

    "lay for tomorrow's pre-market."

)

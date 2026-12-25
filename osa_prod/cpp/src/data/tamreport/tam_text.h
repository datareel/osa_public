// SPDX-License-Identifier: GPL-3.0-or-later
// the old OSA cpp/osa_tam_report/tam_text.h (generated there by gen_tam_text.py from python/osa_tam: htmlkit, report_summary,
// watchlist, static/osa_trend.css), copied unchanged but for the namespace, the guard and
// the watch list index script (the watch list pages are not ported): the TAM pages' scripts,
// stylesheet, icon and site text, so the pages are the old OSA's byte for byte. Do not edit by hand.
#ifndef OSA_TAMR_TAM_TEXT_H
#define OSA_TAMR_TAM_TEXT_H

namespace osa::tamr::text {

static const char *ICON = R"OSA(data:image/x-icon;base64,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)OSA";
static const char *DISCLAIMER = R"OSA(Rules based estimate from public market data. It is not financial advice and it cannot foresee events that move a stock. Do your own research.)OSA";
static const char *SITE_URL = R"OSA(https://ocacore.com/stocks/)OSA";   // public-endpoint: the project site
static const char *SITE_NAME = R"OSA(OSA)OSA";
static const char *PRODUCT = R"OSA(OSA TAM)OSA";
static const char *PRODUCT_LONG = R"OSA(Open Stock Analysis Technical Analysis Model)OSA";
static const char *VENDOR = R"OSA(Datareel Software Development)OSA";
static const char *CSS_FILE = R"OSA(osa_trend.css)OSA";
static const char *SUMMARY_SCRIPT = R"OSA(
(function () {
  'use strict';
  var COLUMNS = [
    {k: 'Rank', l: '#', t: 'int'},
    {k: 'Ticker', l: 'Ticker', t: 'ticker'},
    {k: 'Bullish_Score', l: 'Bullish score', t: 'score'},
    {k: 'Final_Action', l: 'Action', t: 'action'},
    {k: 'Trend', l: 'Trend', t: 'trend'},
    {k: 'Close', l: 'Close', t: 'money'},
    {k: 'Buy_Target_1', l: 'Buy target', t: 'money'},
    {k: 'Sell_Target_1', l: 'Sell target', t: 'money'},
    {k: 'Stop', l: 'Stop', t: 'money'},
    {k: 'Squeeze_Target_1', l: 'Squeeze target', t: 'money'},
    {k: 'Trend_Age_Bars', l: 'Trend age', t: 'int'},
    {k: 'Expected_Remaining_Bars', l: 'Bars left', t: 'int'},
    {k: 'Expected_End', l: 'Expected end', t: 'date'},
    {k: 'Prob_Continue', l: 'Continue odds', t: 'pct'},
    {k: 'Score', l: 'Votes', t: 'signed'},
    {k: 'RSI_14', l: 'RSI', t: 'dec1'},
    {k: 'ADX_14', l: 'ADX', t: 'dec1'},
    {k: 'Options_Bias', l: 'Options', t: 'bias'},
    {k: 'Put_Call_Volume_Ratio', l: 'P/C vol', t: 'dec2'},
    {k: 'Gamma_Squeeze_Risk', l: 'Gamma squeeze', t: 'risk'},
    {k: 'Short_Squeeze_Risk', l: 'Short squeeze', t: 'risk'},
    {k: 'Short_Percent_Of_Float', l: 'Short % float', t: 'pct'},
    {k: 'Short_Interest_Pattern', l: 'Short interest', t: 'text'},
    {k: 'Next_Earnings', l: 'Earnings', t: 'date'},
    {k: 'As_Of', l: 'As of', t: 'date'}
  ];
  var CLS = {BUY: 'buy', SELL: 'sell', 'SHORT SELL': 'short', HOLD: 'hold',
             Bullish: 'buy', Bearish: 'sell', Sideways: 'hold', Neutral: 'hold',
             High: 'sell', Moderate: 'warn', Low: 'hold'};
  var NUMERIC = {int: 1, score: 1, money: 1, pct: 1, signed: 1, dec1: 1, dec2: 1};
  var rows = [], sortKey = 'Bullish_Score', sortDir = -1;
  function $(id) { return document.getElementById('osa-' + id); }
  var table = $('sum'), tbody = table.querySelector('tbody');
  var base = table.getAttribute('data-osa-base') || '../';   // path from this page to all_stocks/
  var search = $('q'), trendSel = $('trend'), actionSel = $('action'), count = $('count');

  function n(v) { if (v === null || v === undefined || v === '') return null; var x = Number(v); return isFinite(x) ? x : null; }
  function esc(s) { return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, function (c) {
    return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]; }); }
  function badge(v) { return v ? '<span class="osa-badge osa-' + (CLS[v] || 'hold') + '">' + esc(v) + '</span>' : ''; }
  function link(r) {
    if (window.OSA_TICKER_URL) return window.OSA_TICKER_URL + encodeURIComponent(r.Ticker);
    var rel = r.Report || (r.Ticker + '/' + r.Ticker + '.html');
    return base + rel.split('/').map(encodeURIComponent).join('/');
  }
  function cell(c, r) {
    var v = r[c.k], x = n(v);
    switch (c.t) {
      case 'ticker': return '<td class="osa-tick"><a href="' + esc(link(r)) + '">' + esc(v) + '</a></td>';
      case 'score': return '<td class="osa-scorecell"><div class="osa-meter"><div class="osa-meter-track"><div class="osa-meter-fill" style="width:' +
        (x === null ? 0 : Math.max(0, Math.min(100, x))) + '%"></div></div><span>' + (x === null ? '&ndash;' : x.toFixed(0)) + '</span></div></td>';
      case 'action': case 'trend': case 'bias': case 'risk': return '<td>' + badge(v) + '</td>';
      case 'money': return '<td class="osa-num">' + (x === null ? '&ndash;' : x.toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2})) + '</td>';
      case 'pct': return '<td class="osa-num">' + (x === null ? '&ndash;' : (x * 100).toFixed(c.k === 'Prob_Continue' ? 0 : 1) + '%') + '</td>';
      case 'int': return '<td class="osa-num">' + (x === null ? '&ndash;' : x.toFixed(0)) + '</td>';
      case 'signed': return '<td class="osa-num">' + (x === null ? '&ndash;' : (x > 0 ? '+' : '') + x.toFixed(0)) + '</td>';
      case 'dec1': return '<td class="osa-num">' + (x === null ? '&ndash;' : x.toFixed(1)) + '</td>';
      case 'dec2': return '<td class="osa-num">' + (x === null ? '&ndash;' : x.toFixed(2)) + '</td>';
      case 'date': return '<td>' + esc(String(v || '').slice(0, 16)) + '</td>';
      default: return '<td>' + esc(v) + '</td>';
    }
  }
  function compare(a, b) {
    var col = COLUMNS.filter(function (c) { return c.k === sortKey; })[0] || {t: 'text'};
    var va = a[sortKey], vb = b[sortKey];
    if (NUMERIC[col.t]) { va = n(va); vb = n(vb); }
    else { va = (va === null || va === undefined) ? '' : String(va); vb = (vb === null || vb === undefined) ? '' : String(vb); }
    var ea = va === null || va === '', eb = vb === null || vb === '';
    if (ea || eb) return ea === eb ? 0 : ea ? 1 : -1;     // blanks always last
    var d = NUMERIC[col.t] ? va - vb : va.localeCompare(vb, undefined, {numeric: true, sensitivity: 'base'});
    if (d !== 0) return d * sortDir;
    return (n(b.Bullish_Score) || 0) - (n(a.Bullish_Score) || 0);   // ties: most bullish first
  }
  function render() {
    var q = search.value.trim().toLowerCase(), tr = trendSel.value, ac = actionSel.value;
    var shown = rows.filter(function (r) {
      if (tr && r.Trend !== tr) return false;
      if (ac && r.Final_Action !== ac) return false;
      if (!q) return true;
      return [r.Ticker, r.Final_Action, r.Trend, r.Options_Bias, r.Latest_Catalyst].join(' ').toLowerCase().indexOf(q) >= 0;
    }).sort(compare);
    tbody.innerHTML = shown.map(function (r) {
      return '<tr>' + COLUMNS.map(function (c) { return cell(c, r); }).join('') + '</tr>';
    }).join('') || '<tr><td colspan="' + COLUMNS.length + '" class="osa-muted">No tickers match.</td></tr>';
    count.textContent = shown.length + ' of ' + rows.length + ' tickers';
    table.querySelectorAll('th').forEach(function (th) {
      th.setAttribute('aria-sort', th.dataset.k === sortKey ? (sortDir < 0 ? 'descending' : 'ascending') : 'none');
    });
  }
  function stats() {
    var c = {Bullish: 0, Bearish: 0, Sideways: 0};
    rows.forEach(function (r) { if (c[r.Trend] !== undefined) c[r.Trend]++; });
    $('stats').innerHTML = '<span class="osa-badge osa-buy">' + c.Bullish + ' bullish</span>' +
      '<span class="osa-badge osa-sell">' + c.Bearish + ' bearish</span><span class="osa-badge">' + c.Sideways + ' sideways</span>';
  }
  var only = null;   // a watch list page keeps to its own tickers, also with live rows
  function load(data, live) {
    rows = (data && data.rows) || [];
    if (only) rows = rows.filter(function (r) { return only[r.Ticker]; });
    if (data && data.generated) $('generated').textContent = data.generated;
    $('live').textContent = live ? 'Live data from the summary CSV' : 'Data from the last run';
    stats(); render();
  }
  table.querySelector('thead tr').innerHTML = COLUMNS.map(function (c) {
    return '<th data-k="' + c.k + '"' + (NUMERIC[c.t] ? ' class="osa-num"' : '') + ' aria-sort="none"><button type="button">' +
      esc(c.l) + '</button></th>';
  }).join('');
  table.querySelector('thead').addEventListener('click', function (e) {
    var th = e.target.closest('th'); if (!th) return;
    var col = COLUMNS.filter(function (c) { return c.k === th.dataset.k; })[0];
    if (sortKey === th.dataset.k) sortDir = -sortDir;
    else { sortKey = th.dataset.k; sortDir = NUMERIC[col.t] && col.k !== 'Rank' ? -1 : 1; }
    render();
  });
  [search, trendSel, actionSel].forEach(function (el) { el.addEventListener('input', render); });
  var embedded = JSON.parse($('summary-data').textContent);
  if (embedded.tickers) { only = {}; embedded.tickers.forEach(function (t) { only[t] = 1; }); }
  load(embedded, false);
  if (window.OSA_SUMMARY_URL && window.fetch) {
    fetch(window.OSA_SUMMARY_URL, {cache: 'no-store'}).then(function (res) {
      if (!res.ok) throw new Error('HTTP ' + res.status); return res.json();
    }).then(function (data) { if (data && data.rows) load(data, true); })
      .catch(function () { /* keep the embedded rows */ });
  }
})();
)OSA";
static const char *INDEX_SCRIPT = R"OSA((function () {
  var root = document.getElementById('osa-wl-index');
  if (!root) return;
  var tools = root.querySelector('.osa-wl-tools');
  tools.hidden = false;
  tools.addEventListener('click', function (e) {
    var b = e.target.closest('button'); if (!b) return;
    var open = b.getAttribute('data-osa-wl') === 'open';
    root.querySelectorAll('details.osa-wl').forEach(function (d) { d.open = open; });
  });
  // Sort a watch list table by a column heading, click again to reverse. Cells carry their sort value
  // in data-v ('' is blank, always last); ties keep the most bullish first order of the page.
  function key(td, num) {
    var v = td.hasAttribute('data-v') ? td.getAttribute('data-v') : td.textContent.trim();
    if (v === '') return null;
    if (!num) return v;
    var x = Number(v); return isFinite(x) ? x : null;
  }
  root.querySelectorAll('table.osa-wl-table').forEach(function (table) {
    var tbody = table.tBodies[0];
    Array.prototype.forEach.call(tbody.rows, function (tr, i) { tr.setAttribute('data-i', i); });
    table.tHead.addEventListener('click', function (e) {
      var th = e.target.closest('th'); if (!th) return;
      var col = th.cellIndex, num = th.getAttribute('data-sort') === 'num';
      var dir = th.getAttribute('aria-sort') === 'none' ? (num ? -1 : 1)
              : th.getAttribute('aria-sort') === 'ascending' ? -1 : 1;
      table.tHead.querySelectorAll('th').forEach(function (h) { h.setAttribute('aria-sort', 'none'); });
      th.setAttribute('aria-sort', dir < 0 ? 'descending' : 'ascending');
      var rows = Array.prototype.slice.call(tbody.rows);
      rows.sort(function (a, b) {
        var va = key(a.cells[col], num), vb = key(b.cells[col], num);
        var d = 0;
        if (va === null || vb === null) d = va === vb ? 0 : va === null ? 1 : -1;   // blanks last
        else d = (num ? va - vb : va.localeCompare(vb, undefined, {numeric: true, sensitivity: 'base'})) * dir;
        return d || a.getAttribute('data-i') - b.getAttribute('data-i');
      });
      rows.forEach(function (tr) { tbody.appendChild(tr); });
    });
  });
})();)OSA";
static const char *SUMMARY_TITLE = R"OSA(All stocks trend summary)OSA";
static const char *SUMMARY_DESCRIPTION = R"OSA(Sortable trend summary of every analyzed stock)OSA";
static const char *STYLESHEET_PARTS[] = {
R"OSA(/* OSA TAM (Open Stock Analysis Technical Analysis Model) report styles.
 * Datareel Software Development.
 *
 * Every rule is scoped to the .osa container (class names start with osa-), so the reports can be
 * included in any page, for example a PHP page with its own header and top, left and bottom menus,
 * without changing the rest of that page. The layout follows the width of the .osa container
 * (container queries), so it works next to a left menu as well as full width, on desktop and phones.
 *
 * Dark mode: add data-osa-theme="auto" to <html> or <body> (or any parent of .osa) to follow the
 * reader's light / dark setting; without it the reports stay light.
 *
 * Written by osa_trend_analyzer.py into ~/osa_data/all_stocks/css/osa_trend.css on every run.
 */

.osa {
  --osa-bg: #f4f3ef; --osa-surface: #ffffff; --osa-surface-2: #f2f1ec; --osa-border: #e1dfd7;
  --osa-text: #121211; --osa-text-2: #4d4c48; --osa-muted: #85837b;
  --osa-accent: #1f6fd1; --osa-up: #0b7a0b; --osa-down: #c0392b;
  --osa-buy-bg: #e1f3e1; --osa-buy-fg: #0b6b0b; --osa-sell-bg: #fbe4e1; --osa-sell-fg: #b03228;
  --osa-short-bg: #f5d4cf; --osa-short-fg: #8e1f16; --osa-hold-bg: #ecebe6; --osa-hold-fg: #4a4945;
  --osa-warn-bg: #fdf0d5; --osa-warn-fg: #8a5a00; --osa-bar: #1f6fd1; --osa-track: #e6e4dd;
  --osa-shadow: 0 1px 2px rgba(20,20,10,.05), 0 2px 8px rgba(20,20,10,.05);
  --osa-radius: 14px;
  container: osa / inline-size;
  box-sizing: border-box;
  max-width: 1240px;
  margin: 0 auto;
  padding: 20px;
  background: var(--osa-bg);
  color: var(--osa-text);
  font: 15px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  text-align: left;
  border-radius: var(--osa-radius);
}
@media (prefers-color-scheme: dark) {
  [data-osa-theme="auto"] .osa, .osa[data-osa-theme="auto"] {
    --osa-bg: #111211; --osa-surface: #1a1b1a; --osa-surface-2: #232422; --osa-border: #33342f;
    --osa-text: #f0efea; --osa-text-2: #c6c5bc; --osa-muted: #8f8e86;
    --osa-accent: #4b93eb; --osa-up: #57c957; --osa-down: #ef6b5e;
    --osa-buy-bg: #163a16; --osa-buy-fg: #85de85; --osa-sell-bg: #45201c; --osa-sell-fg: #f3a197;
    --osa-short-bg: #55221c; --osa-short-fg: #ffb6ab; --osa-hold-bg: #2b2c29; --osa-hold-fg: #c6c5bc;
    --osa-warn-bg: #40321a; --osa-warn-fg: #f1c565; --osa-bar: #4b93eb; --osa-track: #33342f;
    --osa-shadow: none;
  }
}
[data-osa-theme="dark"] .osa, .osa[data-osa-theme="dark"] {
  --osa-bg: #111211; --osa-surface: #1a1b1a; --osa-surface-2: #232422; --osa-border: #33342f;
  --osa-text: #f0efea; --osa-text-2: #c6c5bc; --osa-muted: #8f8e86;
  --osa-accent: #4b93eb; --osa-up: #57c957; --osa-down: #ef6b5e;
  --osa-buy-bg: #163a16; --osa-buy-fg: #85de85; --osa-sell-bg: #45201c; --osa-sell-fg: #f3a197;
  --osa-short-bg: #55221c; --osa-short-fg: #ffb6ab; --osa-hold-bg: #2b2c29; --osa-hold-fg: #c6c5bc;
  --osa-warn-bg: #40321a; --osa-warn-fg: #f1c565; --osa-bar: #4b93eb; --osa-track: #33342f;
  --osa-shadow: none;
}
.osa *, .osa *::before, .osa *::after { box-sizing: border-box; }
.osa a { color: var(--osa-accent); text-decoration: none; }
.osa a:hover { text-decoration: underline; }
.osa h1, .osa h2, .osa p, .osa ul, .osa dl, .osa figure { margin: 0; padding: 0; }
.osa h1 { font-size: 30px; line-height: 1.15; letter-spacing: -.02em; font-weight: 700; color: var(--osa-text); }
.osa h2 { font-size: 17px; line-height: 1.3; margin-bottom: 12px; font-weight: 650; color: var(--osa-text); }
.osa img { max-width: 100%; height: auto; }
.osa .osa-muted { color: var(--osa-muted); }
.osa .osa-small { color: var(--osa-muted); font-size: 12.5px; margin-top: 3px; }
.osa .osa-up { color: var(--osa-up); }
.osa .osa-down { color: var(--osa-down); }

/* Breadcrumb back to the site */
.osa .osa-crumbs { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; font-size: 13.5px;
  color: var(--osa-muted); margin-bottom: 14px; }
.osa .osa-crumbs span[aria-hidden] { color: var(--osa-border); }

/* Header card of a ticker report */
.osa .osa-hero { display: grid; grid-template-columns: 1fr auto; gap: 18px; align-items: center;
  background: var(--osa-surface); border: 1px solid var(--osa-border); border-radius: var(--osa-radius);
  box-shadow: var(--osa-shadow); padding: 22px 24px; margin-bottom: 18px; }
.osa .osa-price { font-size: 26px; font-weight: 700; margin-top: 6px; font-variant-numeric: tabular-nums; }
.osa .osa-price small { font-size: 14px; font-weight: 500; color: var(--osa-muted); margin-left: 8px; }
.osa .osa-why { margin-top: 12px; color: var(--osa-text-2); max-width: 70ch; }
.osa .osa-hero-side { text-align: right; display: grid; gap: 10px; justify-items: end; }
.osa .osa-ring { --p: 50; width: 92px; height: 92px; border-radius: 50%; display: grid; place-items: center;
  background: conic-gradient(var(--osa-bar) calc(var(--p) * 1%), var(--osa-track) 0); }
.osa .osa-ring > div { width: 72px; height: 72px; border-radius: 50%; background: var(--osa-surface);
  display: grid; place-items: center; text-align: center; line-height: 1.05; }
.osa .osa-ring b { font-size: 24px; }
.osa .osa-ring span { font-size: 11px; color: var(--osa-muted); }

/* Badges */
.osa .osa-badge { display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 12.5px; font-weight: 650;
  line-height: 1.5; white-space: nowrap; background: var(--osa-hold-bg); color: var(--osa-hold-fg); }
.osa .osa-badge.osa-big { font-size: 17px; padding: 6px 16px; }
.osa .osa-badge.osa-buy { background: var(--osa-buy-bg); color: var(--osa-buy-fg); }
.osa .osa-badge.osa-sell { background: var(--osa-sell-bg); color: var(--osa-sell-fg); }
.osa .osa-badge.osa-short { background: var(--osa-short-bg); color: var(--osa-short-fg); }
.osa .osa-badge.osa-warn { background: var(--osa-warn-bg); color: var(--osa-warn-fg); }
.osa .osa-badges { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }

/* Cards */
.osa .osa-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 16px; }
.osa .osa-card { background: var(--osa-surface); border: 1px solid var(--osa-border); border-radius: var(--osa-radius);
  box-shadow: var(--osa-shadow); padding: 18px 20px; min-width: 0; }
.osa .osa-wide { grid-column: 1 / -1; }
.osa .osa-kv { display: grid; grid-template-columns: auto 1fr; gap: 6px 16px; }
.osa .osa-kv dt { color: var(--osa-text-2); margin: 0; }
.osa .osa-kv dd { margin: 0; text-align: right; font-variant-numeric: tabular-nums; }
.osa .osa-note { margin-top: 10px; padding: 10px 12px; border-radius: 10px; background: var(--osa-surface-2);
  color: var(--osa-text-2); font-size: 14px; }
.osa .osa-checks { margin: 10px 0 0; padding-left: 18px; color: var(--osa-text-2); font-size: 14px; }

/* Tables */
.osa table { border-collapse: collapse; width: 100%; margin: 0; font-variant-numeric: tabular-nums;
  background: transparent; color: inherit; font-size: inherit; border: 0; }
.osa th, .osa td { padding: 7px 8px; border: 0; border-bottom: 1px solid var(--osa-border); text-align: left;
  vertical-align: top; background: transparent; color: inherit; }
.osa th { color: var(--osa-text-2); font-weight: 600; font-size: 13px; }
.osa .osa-num { text-align: right; }
.osa tr:last-child td { border-bottom: 0; }

/* Meters */
.osa .osa-meter { display: flex; align-items: center; gap: 10px; }
.osa .osa-meter-track { flex: 1; height: 8px; border-radius: 99px; background: var(--osa-track); overflow: hidden;
  min-width: 50px; }
.osa .osa-meter-fill { height: 100%; background: var(--osa-bar); border-radius: 99px; }
.osa .osa-meter span { font-size: 13px; color: var(--osa-text-2); min-width: 3.2em; text-align: right; }

/* Catalysts */
.osa .osa-catalysts { list-style: none; }
.osa .osa-catalysts li { display: grid; grid-template-columns: 2.4em 8em 1fr; gap: 8px; padding: 9px 0;
  border-bottom: 1px solid var(--osa-border); margin: 0; }
.osa .osa-catalysts li:last-child { border-bottom: 0; }
.osa .osa-catalysts .osa-n { color: var(--osa-muted); font-variant-numeric: tabular-nums; }
.osa .osa-catalysts time { color: var(--osa-text-2); font-size: 13px; }
.osa .osa-catalysts .osa-src { color: var(--osa-muted); font-size: 13px; }

/* Charts */
.osa figure img { display: block; width: 100%; height: auto; border-radius: 10px; border: 1px solid var(--osa-border);
  background: #fff; }
.osa figcaption { color: var(--osa-muted); font-size: 13px; margin-top: 6px; }
.osa .osa-footer { margin-top: 20px; color: var(--osa-muted); font-size: 13px; }

/* Summary table */
.osa .osa-sub { color: var(--osa-text-2); margin-top: 4px; }
.osa .osa-live { font-size: 12px; color: var(--osa-muted); }
.osa .osa-stats { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
.osa .osa-toolbar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 16px 0 12px; }
.osa .osa-toolbar input, .osa .osa-toolbar select { font: inherit; color: var(--osa-text); background: var(--osa-surface);
  border: 1px solid var(--osa-border); border-radius: 10px; padding: 8px 12px; margin: 0; height: auto; }
.osa .osa-toolbar input { flex: 1 1 220px; max-width: 360px; }
/* iPhone and iPad Safari zoom the page into a field with text under 16px: not on touch screens */
@media (hover: none) and (pointer: coarse) {
  .osa .osa-toolbar input, .osa .osa-toolbar select { font-size: 16px; }
}
.osa .osa-table-wrap { overflow-x: auto; background: var(--osa-surface); border: 1px solid var(--osa-border);
  border-radius: var(--osa-radius); box-shadow: var(--osa-shadow); -webkit-overflow-scrolling: touch; }
.osa .osa-sum th { position: sticky; top: 0; background: var(--osa-surface); white-space: nowrap; z-index: 2; }
.osa .osa-sum th button, .osa .osa-wl-table th button { all: unset; cursor: pointer; display: inline-flex; gap: 4px;
  align-items: center; }
.osa .osa-sum th button:focus-visible, .osa .osa-wl-table th button:focus-visible { outline: 2px solid var(--osa-accent);
  outline-offset: 2px; border-radius: 4px; }
.osa .osa-wl-table th button:hover { color: var(--osa-accent); }
.osa .osa-sum th[aria-sort="ascending"] button::after, .osa .osa-wl-table th[aria-sort="ascending"] button::after {
  content: "\25B2"; font-size: 9px; color: var(--osa-accent); }
.osa .osa-sum th[aria-sort="descending"] button::after, .osa .osa-wl-table th[aria-sort="descending"] button::after {
  content: "\25BC"; font-size: 9px; color: var(--osa-accent); }
.osa .osa-sum td { white-space: nowrap; }
.osa .osa-sum tbody tr:hover td { background: var(--osa-surface-2); }
.osa .osa-sum .osa-tick { position: sticky; left: 0; background: var(--osa-surface); font-weight: 700; z-index: 1; }
.osa .osa-sum tbody tr:hover .osa-tick { background: var(--osa-surface-2); }
.osa .osa-sum .osa-scorecell { min-width: 120px; }

/* Watch list index: one collapsible section per watch list */
.osa .osa-wl-tools { display: flex; flex-wrap: wrap; gap: 8px; margin: 16px 0 12px; }
.osa .osa-wl-tools button { font: inherit; font-size: 13.5px; color: var(--osa-text); background: var(--osa-surface);
  border: 1px solid var(--osa-border); border-radius: 10px; padding: 6px 12px; cursor: pointer; margin: 0; }
.osa .osa-wl-tools button:hover { border-color: var(--osa-accent); }
.osa .osa-wl { background: var(--osa-surface); border: 1px solid var(--osa-border); border-radius: var(--osa-radius);
  box-shadow: var(--osa-shadow); margin: 0 0 12px; overflow: hidden; }
.osa .osa-wl > summary { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; padding: 14px 18px;
  cursor: pointer; list-style: none; }
.osa .osa-wl > summary::-webkit-details-marker { display: none; }
.osa .osa-wl > summary::before { content: "\25B8"; display: inline-block; width: 1em; text-align: center;
  color: var(--osa-muted); }
.osa .osa-wl[open] > summary::before { content: "\25BE"; }
.osa .osa-wl > summary:focus-visible { outline: 2px solid var(--osa-accent); outline-offset: -2px; }
.osa .osa-wl-name { font-size: 16px; font-weight: 650; }
.osa .osa-wl-count { color: var(--osa-muted); font-size: 13.5px; }
.osa .osa-w)OSA",
R"OSA(l-badges { display: flex; flex-wrap: wrap; gap: 6px; }
.osa .osa-wl-link { margin-left: auto; font-size: 13.5px; white-space: nowrap; }
.osa .osa-wl-body { border-top: 1px solid var(--osa-border); overflow-x: auto; -webkit-overflow-scrolling: touch; }
.osa .osa-wl-body .osa-note { margin: 10px 14px 14px; }
.osa .osa-wl-table th, .osa .osa-wl-table td { white-space: nowrap; }
.osa .osa-wl-table th:first-child, .osa .osa-wl-table td:first-child { padding-left: 18px; }
.osa .osa-wl-table th:last-child, .osa .osa-wl-table td:last-child { padding-right: 18px; }
.osa .osa-wl-table .osa-tick { font-weight: 700; }
.osa .osa-wl-table tbody tr:hover td { background: var(--osa-surface-2); }
.osa .osa-runinfo { margin-top: 6px; font-size: 13px; color: var(--osa-muted); }

/* Narrow containers: phones, or a narrow column next to a left menu */
@container osa (max-width: 720px) {
  .osa h1 { font-size: 24px; }
  .osa .osa-hero { grid-template-columns: 1fr; padding: 18px; }
  .osa .osa-hero-side { text-align: left; justify-items: start; grid-auto-flow: column; align-items: center; }
  .osa .osa-grid { grid-template-columns: 1fr; }
  .osa .osa-card { padding: 16px; }
  .osa .osa-catalysts li { grid-template-columns: 2.2em 1fr; }
  .osa .osa-catalysts li > div { grid-column: 1 / -1; }
  .osa .osa-wl > summary { padding: 12px 14px; }
  .osa .osa-wl-link { margin-left: 0; flex-basis: 100%; }
}
@media (max-width: 720px) {
  .osa { padding: 12px; border-radius: 0; }
}
@media print {
  .osa .osa-toolbar, .osa .osa-wl-tools { display: none; }
  .osa .osa-card, .osa .osa-hero { box-shadow: none; }
}

/* Stand-alone pages (opened straight from disk): a plain page around the .osa container */
body.osa-standalone { margin: 0; background: #f4f3ef; }
@media (prefers-color-scheme: dark) { body.osa-standalone[data-osa-theme="auto"] { background: #111211; } }
body.osa-standalone .osa { border-radius: 0; }
)OSA",
nullptr};

}  // namespace osa::tamr::text

#endif

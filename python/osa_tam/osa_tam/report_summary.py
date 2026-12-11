# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Summary page of every ticker: a sortable table, most bullish first by default.

Written as an include fragment (all_stocks_summary.inc.html) for PHP pages with their own header
and menus, and as a stand-alone page (all_stocks_summary.html). The table is drawn in the browser
from JSON rows. The rows of the last run are embedded, so the page works straight from disk. A PHP
page that includes the fragment can set, before it:
  window.OSA_SUMMARY_URL  URL of data.php: the table then loads the current all_stocks_summary.csv
  window.OSA_TICKER_URL   ticker links go to OSA_TICKER_URL + symbol (for example "ticker.php?t=")

render_table_page() draws the same table for any list of tickers (the watch list reports).
"""

from __future__ import annotations

import pandas as pd

from .htmlkit import clean_for_json, crumbs, esc, fragment, json_for_script

# Columns sent to the page (same names as all_stocks_summary.csv; data.php sends the same)
PAGE_COLUMNS = ['Rank', 'Ticker', 'Report', 'Bullish_Score', 'Final_Action', 'Trend', 'Close', 'Buy_Target_1',
                'Sell_Target_1', 'Stop', 'Squeeze_Target_1', 'Trend_Age_Bars', 'Expected_Remaining_Bars',
                'Expected_End', 'Prob_Continue', 'Score', 'RSI_14', 'ADX_14', 'Options_Bias',
                'Put_Call_Volume_Ratio', 'Gamma_Squeeze_Risk', 'Short_Squeeze_Risk', 'Short_Percent_Of_Float',
                'Short_Interest_Pattern', 'Next_Earnings', 'Latest_Catalyst', 'As_Of', 'Generated']

SCRIPT = r"""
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
"""


def summary_rows(summary: pd.DataFrame) -> list[dict]:
    cols = [c for c in PAGE_COLUMNS if c in summary.columns]
    records = summary[cols].to_dict(orient='records')
    return [clean_for_json({k: (None if v is pd.NaT else v) for k, v in r.items()}) for r in records]


def render_summary_page(summary: pd.DataFrame, generated: str) -> str:
    """The summary as an include fragment (no <html>, <head> or <body>; styled by osa_trend.css)."""
    return render_table_page(summary, generated, SUMMARY_TITLE, crumbs(('All stocks', None)))


def render_table_page(summary: pd.DataFrame, generated: str, heading: str, crumbs_html: str,
                      ticker_base: str = '../', tickers: list[str] | None = None, kind: str = 'summary',
                      extra_html: str = '') -> str:
    """
    Sortable table of the summary rows as an include fragment. ticker_base is the path from the page
    to all_stocks/ (ticker report links). With tickers, only those rows are shown, live rows too.
    """
    data = {'generated': generated, 'rows': summary_rows(summary)}
    if tickers is not None:
        data['tickers'] = list(tickers)
    body = f"""{crumbs_html}
<div id="osa-summary">
<h1>{esc(heading)}</h1>
<p class="osa-sub">Most bullish first. Click any column heading to sort by it, click again to reverse.
Updated <span id="osa-generated">{esc(generated)}</span> &middot; <span class="osa-live" id="osa-live"></span></p>
<div class="osa-stats" id="osa-stats"></div>
<div class="osa-toolbar">
<input id="osa-q" type="search" placeholder="Search ticker, action, catalyst..." aria-label="Search">
<select id="osa-trend" aria-label="Trend"><option value="">All trends</option><option>Bullish</option>
<option>Sideways</option><option>Bearish</option></select>
<select id="osa-action" aria-label="Action"><option value="">All actions</option><option>BUY</option><option>HOLD</option>
<option>SELL</option><option>SHORT SELL</option></select>
<span class="osa-muted" id="osa-count"></span>
</div>
<div class="osa-table-wrap"><table class="osa-sum" id="osa-sum" data-osa-base="{esc(ticker_base)}"><thead><tr></tr></thead><tbody></tbody></table></div>
{extra_html}<p class="osa-note">Bullish score (0-100) combines the seven indicator votes, the confirmed trend, options call / put
volume, gamma and short squeeze scores and the short interest pattern. Action is after options and squeeze
confirmation. Buy targets are where to buy on a pull back or down trend, sell targets where to take profit on an
up trend. Open a ticker for its full report and charts.</p>
</div>
<script type="application/json" id="osa-summary-data">{json_for_script(data)}</script>
<script>{SCRIPT}</script>"""
    return fragment(kind, body)


SUMMARY_TITLE = 'All stocks trend summary'
SUMMARY_DESCRIPTION = 'Sortable trend summary of every analyzed stock'

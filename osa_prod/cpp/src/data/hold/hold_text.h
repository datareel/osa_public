// SPDX-License-Identifier: GPL-3.0-or-later
// hold_text.h: the fixed page text of the TAM / FAM pages (the sortable table script, the icon, the disclaimer, the site
// names, the stylesheet osa_hold.css), copied from the old OSA cpp/osa_hold/hold_text.h so the pages stay byte for byte.
#ifndef OSA_HDATA_HOLD_TEXT_H
#define OSA_HDATA_HOLD_TEXT_H

namespace osa::hdata {

inline const char *const TABLE_SCRIPT = R"OSA(<script>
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
</script>)OSA";
inline const char *const ICON = R"OSA(data:image/x-icon;base64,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)OSA";
inline const char *const DISCLAIMER = R"OSA(Rules based estimate from public market data. It is not financial advice and it cannot foresee events that move a stock. Do your own research.)OSA";
inline const char *const SITE_URL = R"OSA(https://ocacore.com/stocks/)OSA";   // public-endpoint: ocacore (the project site)
inline const char *const SITE_NAME = R"OSA(OSA)OSA";
inline const char *const VENDOR = R"OSA(Datareel Software Development)OSA";
inline const char *const CSS_FILE = R"OSA(osa_hold.css)OSA";
inline const char *const STYLESHEET_PARTS[] = {
R"OSA(/* OSA TAM (swing trades) and OSA FAM (long holds) plan page styles, from the OSA SIP styles.
 *
 * Every rule is scoped to .osa, so the reports can be included in a page with its own header and
 * menus without changing the rest of that page. Light by default; dark with data-osa-theme="dark"
 * (or "auto" to follow the reader's setting).
 *
 * Written by osa_tam_swing_trades.py and osa_fam_long_holds.py into ~/osa_data/screeners/<tam|fam>/css on
 * every run (python/osa_hold/osa_hold/static/osa_hold.css).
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
  display: grid; place-items: center; align-content: center; gap: 2px; text-align: center; line-height: 1.05; }
.osa .osa-ring b { font-size: 24px; }
/* Stacked and centered so the one-word label sits where the inner circle is widest, not on the ring. */
.osa .osa-ring span { font-size: 10px; color: var(--osa-muted); white-space: nowrap; }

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
.osa .osa-sum th button { all: unset; cursor: pointer; display: inline-flex; gap: 4px; align-items: center; }
.osa .osa-sum th button:focus-visible { outline: 2px solid var(--osa-accent); outline-offset: 2px; border-radius: 4px; }
.osa .osa-sum th[aria-sort="ascending"] button::after { content: "\25B2"; font-size: 9px; color: var(--osa-accent); }
.osa .osa-sum th[aria-sort="descending"] button::after { content: "\25BC"; font-size: 9px; color: var(--osa-accent); }
.osa .osa-sum td { white-space: nowrap; }
.osa .osa-sum tbody tr:hover td { background: var(--osa-surface-2); }
.osa .osa-sum .osa-tick { position: sticky; left: 0; background: var(--osa-surface); font-weight: 700; z-index: 1; }
.osa .osa-sum tbody tr:hover .osa-tick { background: var(--osa-surface-2); }
.osa .osa-sum .osa-scorecell { min-width: 120px; }
.osa .osa-sum td.osa-wrap { white-space: normal; }
.osa .osa-sum td.osa-wrap > div { min-width: 260px; max-width: 460px; }
/* A full width line of text under a table row (sortable_table detail=...) */
.osa .osa-sum tr:has(+ tr.osa-detail) td { border-bottom: 0; padding-bottom: 2px; }
.osa .osa-sum tr.osa-detail td { white-space: normal; padding-top: 0; font-size: 13px; color: var(--osa-text-2); }
.osa .osa-sum tbody tr.osa-detail:hover td { background: transparent; }
/* keep the line inside the visible part of a table that scrolls sideways (narrow screens) */
.osa .osa-sum tr.osa-detail td > div { position: sticky; left: 8px; max-width: calc(100cqw - 56px); }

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
  color: var(--osa-muted);)OSA",
R"OSA( }
.osa .osa-wl[open] > summary::before { content: "\25BE"; }
.osa .osa-wl > summary:focus-visible { outline: 2px solid var(--osa-accent); outline-offset: -2px; }
.osa .osa-wl-name { font-size: 16px; font-weight: 650; }
.osa .osa-wl-count { color: var(--osa-muted); font-size: 13.5px; }
.osa .osa-wl-badges { display: flex; flex-wrap: wrap; gap: 6px; }
.osa .osa-wl-link { margin-left: auto; font-size: 13.5px; white-space: nowrap; }
.osa .osa-wl-body { border-top: 1px solid var(--osa-border); overflow-x: auto; -webkit-overflow-scrolling: touch; }
.osa .osa-wl-body .osa-note { margin: 10px 14px 14px; }
.osa .osa-wl-table th, .osa .osa-wl-table td { white-space: nowrap; }
.osa .osa-wl-table th:first-child, .osa .osa-wl-table td:first-child { padding-left: 18px; }
.osa .osa-wl-table th:last-child, .osa .osa-wl-table td:last-child { padding-right: 18px; }
.osa .osa-wl-table .osa-tick { font-weight: 700; }
.osa .osa-wl-table tbody tr:hover td { background: var(--osa-surface-2); }
.osa .osa-runinfo { margin-top: 6px; font-size: 13px; color: var(--osa-muted); }

/* Day trade top 10 (OSA SIP): a card per stock with its buy, stop and sell levels */
.osa .osa-dt-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 16px; }
.osa .osa-dt h3 { margin: 0; font-size: 22px; font-weight: 700; }
.osa .osa-dt-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 10px; }
.osa .osa-dt-rank { color: var(--osa-muted); font-weight: 700; font-variant-numeric: tabular-nums; }
.osa .osa-dt-company { font-size: 13.5px; flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; }
.osa .osa-dt-score { margin-left: auto; font-size: 20px; font-weight: 700; color: var(--osa-accent);
  font-variant-numeric: tabular-nums; }
.osa .osa-dt-score::after { content: "/100"; font-size: 12px; color: var(--osa-muted); font-weight: 500; }
.osa .osa-dt-plan { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 12px; }
.osa .osa-dt-plan > div { border: 1px solid var(--osa-border); border-radius: 10px; padding: 10px 12px; }
.osa .osa-dt-plan span { display: block; font-size: 12px; color: var(--osa-text-2); text-transform: uppercase;
  letter-spacing: .03em; }
.osa .osa-dt-plan b { display: block; font-size: 20px; font-variant-numeric: tabular-nums; margin-bottom: 6px; }
.osa .osa-dt-buy { background: var(--osa-buy-bg); }
.osa .osa-dt-stop { background: var(--osa-sell-bg); }
.osa .osa-dt-sell { grid-column: 1 / -1; }
.osa .osa-dt-sell ol { list-style: none; margin: 6px 0 0; padding: 0; display: grid;
  grid-template-columns: repeat(4, 1fr); gap: 8px; }
.osa .osa-dt-sell li { font-variant-numeric: tabular-nums; font-size: 15px; }
.osa .osa-dt-sell li b { display: block; font-size: 12px; font-weight: 600; color: var(--osa-text-2); margin: 0; }
.osa .osa-dt-sell li .osa-up { display: block; font-size: 12.5px; }
.osa .osa-dt-warn { margin-top: 12px; padding: 10px 12px; border-radius: 10px; background: var(--osa-sell-bg);
  color: var(--osa-sell-fg); border: 1px solid currentColor; }
.osa .osa-dt-warn b { text-transform: uppercase; letter-spacing: .04em; font-size: 12.5px; }
.osa .osa-dt-warn ul, .osa .osa-dt-rules { margin: 6px 0 0; padding-left: 18px; font-size: 13.5px; }
.osa .osa-dt-rules { color: var(--osa-text-2); margin-top: 10px; }
.osa .osa-dt-total { font-weight: 700; font-variant-numeric: tabular-nums; }
.osa .osa-dt-total.osa-up { color: var(--osa-up); }
.osa .osa-dt-total.osa-down { color: var(--osa-down); }
/* Intraday timing, live buy/chase state, trend cycle and charts */
.osa .osa-dt-timing { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.osa .osa-dt-timing > div { flex: 1 1 30%; min-width: 92px; border: 1px solid var(--osa-border);
  border-radius: 10px; padding: 6px 10px; }
.osa .osa-dt-timing span { display: block; font-size: 11px; color: var(--osa-text-2); text-transform: uppercase;
  letter-spacing: .03em; }
.osa .osa-dt-timing b { font-variant-numeric: tabular-nums; font-size: 14px; }
.osa .osa-dt-state { margin: 10px 0 0; font-size: 13.5px; }
.osa .osa-dt-cycle { margin: 6px 0 0; color: var(--osa-text-2); }
.osa .osa-dt-chart, .osa .osa-dt-summary { margin: 12px 0 0; }
.osa .osa-dt-chart img, .osa .osa-dt-summary img { width: 100%; height: auto; border: 1px solid var(--osa-border);
  border-radius: 10px; background: #fff; }
.osa .osa-dt-summary { margin: 12px 0 18px; }
.osa .osa-dt-extrap { margin: 8px 0 0; padding: 6px 10px; border-radius: 8px; font-size: 12.5px;
  background: var(--osa-sell-bg); color: var(--osa-text-2); }
.osa .osa-dt-style { margin: 10px 0 0; font-size: 13.5px; }
.osa .osa-dt-timing-note { margin: 6px 0 0; color: var(--osa-text-2); }
.osa .osa-zoom { cursor: zoom-in; }

/* Click-to-enlarge lightbox for the day trade charts (built by osa_all_pages.js on the site). The
   overlay is appended to <body>, outside .osa, so these rules are not scoped under .osa. */
body.osa-lightbox-open { overflow: hidden; }
.osa-lightbox { position: fixed; inset: 0; z-index: 1200; display: flex; align-items: center;
  justify-content: center; padding: 24px; background: rgba(12, 12, 12, .86); cursor: zoom-out; }
.osa-lightbox[hidden] { display: none; }
.osa-lightbox img { max-width: 96vw; max-height: 92vh; width: auto; height: auto; border-radius: 10px;
  background: #fff; box-shadow: 0 12px 48px rgba(0, 0, 0, .5); cursor: default; }
.osa-lightbox-close { position: absolute; top: 14px; right: 18px; width: 40px; height: 40px; border: 0;
  border-radius: 50%; background: rgba(255, 255, 255, .16); color: #fff; font-size: 24px; line-height: 1;
  cursor: pointer; }
.osa-lightbox-close:hover { background: rgba(255, 255, 255, .3); }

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
  .osa .osa-dt-grid { grid-template-columns: 1fr; }
  .osa .osa-dt-sell ol { grid-template-columns: repeat(2, 1fr); }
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

/* Market context chips (TAM / FAM) */
.osa .osa-session { display: inline-flex; gap: 6px; align-items: center; font-size: 13px; color: var(--osa-text-2);
  background: var(--osa-surface); border: 1px solid var(--osa-border); border-radius: 999px; padding: 3px 10px; }
.osa .osa-session b { color: var(--osa-accent); }

/* Swing trade and long hold plans */
.osa .osa-hp-now { margin: 10px 0 0; font-size: 14.5px; }
.osa .osa-hp-plan em { display: block; font-style: normal; font-size: 13.5px; font-variant-numeric: tabular-nums; }
.osa .osa-hp-adds { grid-column: 1 / -1; }
.osa .osa-hp-adds ol { list-style: none; margin: 6px 0 0; padding: 0; display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px; }
.osa .osa-hp-adds li, .osa .osa-hp .osa-dt-sell li { font-variant-numeric: tabular-nums; font-size: 15px;
  overflow-wrap: anywhere; min-width: 0; }
.osa .osa-hp-adds li b { display: block; font-size: 12px; font-weight: 600; color: var(--osa-text-2); }
.osa .osa-hp .osa-dt-sell ol { grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); }
.osa .osa-hp-eta, .osa .osa-hp-hit { display: block; font-size: 12.5px; color: var(--osa-text-2); }
.osa .osa-hp-hit { color: var(--osa-up); }
.osa .osa-hp-runner { margin: 8px 0 0; }
.osa .osa-hp-times { list-style: none; margin: 10px 0 0; padding: 0; font-size: 13.5px; display: grid; gap: 3px; }
.osa .osa-hp-times span { color: var(--osa-text-2); font-weight: 600; margin-right: 4px; }
.osa .osa-hp-warn li { margin: 3px 0; }
.osa .osa-hp-calm { margin-top: 12px; padding: 10px 12px; border-radius: 10px; background: var(--osa-surface-2);
  font-size: 13.5px; }
.osa .osa-hp-calm b { text-transform: uppercase; letter-spacing: .04em; font-size: 12.5px; }
.osa .osa-hp-calm ul { margin: 6px 0 0; padding-left: 18px; }
.osa .osa-hp-log { margin-top: 10px; font-size: 13px; }
.osa .osa-hp-log summary { cursor: pointer; color: var(--osa-text-2); }
.osa .osa-hp-log ol { margin: 6px 0 0; padding-left: 18px; max-height: 220px; overflow-y: auto; }
.osa .osa-hp-log li span { color: var(--osa-muted); font-variant-numeric: tabular-nums; margin-right: 4px; }
.osa .osa-hp-grid { margin-top: 14px; }
.osa .osa-hp-links { margin: 10px 0 0; display: flex; flex-wrap: wrap; gap: 6px 14px; }
.osa .osa-hp-links a { font-weight: 600; }
)OSA",
nullptr};

}  // namespace osa::hdata

#endif

// SPDX-License-Identifier: GPL-3.0-or-later
// trader_page_script.h: the sort / filter script every the old OSA report fragment ends with (the old OSA
// cpp/osa_sip_run/sip_run_html_text.h TABLE_SCRIPT, the same text), for the trader page (site_export.h)
#ifndef OSA_TRADER_PAGE_SCRIPT_H
#define OSA_TRADER_PAGE_SCRIPT_H

namespace osa {
static const char *const TRADER_TABLE_SCRIPT = R"OSA(<script>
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

// The trader page's Every trade days (site_export.cpp build_trader_page): one search over every day's trades, open /
// close all days. The days and the 30 / 60 day window work without it (details elements, osa_sip.css); the tools
// stay hidden when scripts do not run.
static const char *const TRADER_DAYS_SCRIPT = R"OSA(<script>
(function () {
  'use strict';
  document.querySelectorAll('.osa-trader-daytools').forEach(function (tools) {
    if (tools.dataset.osaDaysReady) return;
    tools.dataset.osaDaysReady = '1';
    var list = tools.parentNode.querySelector('.osa-trader-daylist'); if (!list) return;
    var days = Array.prototype.slice.call(list.querySelectorAll('details.osa-trader-day'));
    var input = tools.querySelector('input[data-osa-day-filter]'), count = tools.querySelector('[data-osa-day-count]');
    tools.hidden = false;
    tools.querySelectorAll('button[data-osa-days]').forEach(function (b) {
      b.addEventListener('click', function () {
        var open = b.getAttribute('data-osa-days') === 'open';
        days.forEach(function (d) { d.open = open; });
      });
    });
    input.addEventListener('input', function () {
      var q = input.value.trim().toLowerCase(), shown = 0, total = 0;
      days.forEach(function (d) {
        var hits = 0, rows = d.querySelectorAll('tbody tr');
        rows.forEach(function (r) {
          var hit = !q || r.textContent.toLowerCase().indexOf(q) >= 0;
          r.hidden = !hit; total++; if (hit) { hits++; shown++; }
        });
        d.hidden = q !== '' && hits === 0;
        if (q && hits) d.open = true;
      });
      if (count) count.textContent = q ? shown + ' of ' + total + ' trades' : '';
    });
  });
})();
</script>)OSA";
}  // namespace osa

#endif

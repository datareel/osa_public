// OSA local documentation: phone menu, page filter, sortable tables, wide table scrolling. No libraries.
(function () {
  'use strict';
  var body = document.body;
  var btn = document.querySelector('.menu-btn');
  if (btn) {
    btn.addEventListener('click', function () {
      var open = body.classList.toggle('menu-open');
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    document.addEventListener('click', function (e) {
      if (body.classList.contains('menu-open') && !e.target.closest('nav.side') && !e.target.closest('.menu-btn')) {
        body.classList.remove('menu-open');
        btn.setAttribute('aria-expanded', 'false');
      }
    });
  }

  var filter = document.querySelector('.nav-filter');
  if (filter) {
    filter.addEventListener('input', function () {
      var q = filter.value.toLowerCase();
      document.querySelectorAll('nav.side li').forEach(function (li) {
        li.style.display = li.textContent.toLowerCase().indexOf(q) >= 0 ? '' : 'none';
      });
    });
  }

  // Wrap every table so a wide one scrolls on its own instead of widening the page
  document.querySelectorAll('article table').forEach(function (t) {
    if (t.parentNode.classList.contains('table-wrap')) return;
    var w = document.createElement('div');
    w.className = 'table-wrap';
    t.parentNode.insertBefore(w, t);
    w.appendChild(t);
  });

  // Click a heading of a table.sortable to sort by it (numbers numerically, text alphabetically)
  function cellValue(row, i) {
    var c = row.cells[i];
    return c ? (c.getAttribute('data-sort') || c.textContent).trim() : '';
  }
  function asNumber(text) {
    var n = parseFloat(text.replace(/[$,%x]/g, ''));
    return isNaN(n) ? null : n;
  }
  document.querySelectorAll('table.sortable').forEach(function (table) {
    var heads = table.tHead ? table.tHead.rows[0].cells : table.rows[0].cells;
    Array.prototype.forEach.call(heads, function (th, i) {
      th.setAttribute('title', 'Sort by ' + th.textContent.trim());
      th.addEventListener('click', function () {
        var tbody = table.tBodies[0];
        var rows = Array.prototype.slice.call(tbody.rows);
        var asc = !th.classList.contains('asc');
        Array.prototype.forEach.call(heads, function (h) { h.classList.remove('asc', 'desc'); });
        th.classList.add(asc ? 'asc' : 'desc');
        rows.sort(function (a, b) {
          var x = cellValue(a, i), y = cellValue(b, i);
          var nx = asNumber(x), ny = asNumber(y), r;
          if (nx !== null && ny !== null) { r = nx - ny; } else { r = x.localeCompare(y, undefined, {sensitivity: 'base'}); }
          return asc ? r : -r;
        });
        rows.forEach(function (r) { tbody.appendChild(r); });
      });
    });
  });
})();

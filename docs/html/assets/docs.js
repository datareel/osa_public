/* OSA public docs: copy buttons, tabs (remembered), the contents highlight, the search, the phone menu */
(function () {
  "use strict";
  var store = {
    get: function (k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } },
    set: function (k, v) { try { window.localStorage.setItem(k, v); } catch (e) { /* private mode */ } }
  };

  // copy buttons
  document.querySelectorAll(".copy").forEach(function (b) {
    b.addEventListener("click", function () {
      var box = b.closest(".code, .term");
      var text = box ? box.querySelector("pre").innerText : "";
      var done = function () { b.textContent = "Copied"; b.classList.add("done"); setTimeout(function () { b.textContent = "Copy"; b.classList.remove("done"); }, 1400); };
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).then(done, function () { fallback(text); done(); });
      } else { fallback(text); done(); }
    });
  });
  function fallback(text) {
    var t = document.createElement("textarea");
    t.value = text; t.setAttribute("readonly", ""); t.style.position = "fixed"; t.style.opacity = "0";
    document.body.appendChild(t); t.select();
    try { document.execCommand("copy"); } catch (e) { /* nothing more to try */ }
    document.body.removeChild(t);
  }

  // Linux / Windows tabs: one choice for every tab group on every page
  function setOs(os) {
    document.querySelectorAll('.tabs[data-tabs="os"]').forEach(function (g) {
      g.querySelectorAll("[data-os]").forEach(function (el) {
        var on = el.getAttribute("data-os") === os;
        el.classList.toggle("on", on);
        if (el.tagName === "BUTTON") { el.setAttribute("aria-selected", on ? "true" : "false"); el.tabIndex = on ? 0 : -1; }
      });
    });
    store.set("osa-docs-os", os);
  }
  var guess = /Windows/i.test(navigator.userAgent) ? "windows" : "linux";
  setOs(store.get("osa-docs-os") || guess);
  document.querySelectorAll(".tab-row").forEach(function (row) {
    row.addEventListener("click", function (e) {
      var b = e.target.closest("button[data-os]");
      if (b) setOs(b.getAttribute("data-os"));
    });
    row.addEventListener("keydown", function (e) {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      var bs = Array.prototype.slice.call(row.querySelectorAll("button"));
      var i = bs.indexOf(document.activeElement);
      var n = bs[(i + (e.key === "ArrowRight" ? 1 : bs.length - 1)) % bs.length];
      setOs(n.getAttribute("data-os")); n.focus(); e.preventDefault();
    });
  });

  // the phone menu
  var menu = document.querySelector(".docs-menu"), side = document.getElementById("docs-side");
  if (menu && side) menu.addEventListener("click", function () {
    var open = side.classList.toggle("open");
    menu.setAttribute("aria-expanded", open ? "true" : "false");
  });

  // "On this page": the section in view
  var links = document.querySelectorAll(".docs-toc a");
  if (links.length && "IntersectionObserver" in window) {
    var map = {};
    links.forEach(function (a) { map[decodeURIComponent(a.getAttribute("href").slice(1))] = a; });
    var obs = new IntersectionObserver(function (es) {
      es.forEach(function (e) {
        if (!e.isIntersecting || !map[e.target.id]) return;
        links.forEach(function (a) { a.classList.remove("on"); });
        map[e.target.id].classList.add("on");
      });
    }, { rootMargin: "-80px 0px -70% 0px" });
    document.querySelectorAll(".docs-main h2[id], .docs-main h3[id]").forEach(function (h) { obs.observe(h); });
  }

  // the search: every page's title, headings and text (search_index.js), in the browser
  var q = document.getElementById("docs-q"), hits = document.getElementById("docs-hits");
  var idx = window.DOCS_INDEX || [];
  if (!q || !hits) return;
  var sel = -1;
  function esc(s) { return s.replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function mark(s, words) {
    var out = esc(s);
    words.forEach(function (w) { if (w.length > 1) out = out.replace(new RegExp("(" + w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + ")", "ig"), "<mark>$1</mark>"); });
    return out;
  }
  function search() {
    var words = q.value.toLowerCase().split(/\s+/).filter(Boolean);
    sel = -1;
    if (!words.length) { hits.hidden = true; hits.innerHTML = ""; return; }
    var res = [];
    idx.forEach(function (p) {
      var hay = (p.t + " " + p.d + " " + p.x).toLowerCase();
      if (!words.every(function (w) { return hay.indexOf(w) >= 0; })) return;
      var score = 0;
      words.forEach(function (w) { if (p.t.toLowerCase().indexOf(w) >= 0) score += 10; });
      var best = null;
      p.h.forEach(function (h) {
        var s = h[1].toLowerCase();
        var n = words.filter(function (w) { return s.indexOf(w) >= 0; }).length;
        if (n && (!best || n > best.n)) best = { n: n, h: h };
      });
      if (best) score += best.n * 4;
      var at = hay.indexOf(words[0]), snip = "";
      if (at >= 0) { var x = p.x.toLowerCase().indexOf(words[0]); if (x >= 0) snip = (x > 40 ? "..." : "") + p.x.substr(Math.max(0, x - 40), 130) + "..."; }
      res.push({ p: p, score: score, h: best ? best.h : null, snip: snip });
    });
    res.sort(function (a, b) { return b.score - a.score; });
    res = res.slice(0, 12);
    hits.innerHTML = res.length ? res.map(function (r) {
      var href = (window.DOCS_ROOT || "") + r.p.u + (r.h ? "#" + r.h[0] : "");
      return '<a href="' + esc(href) + '"><b>' + mark(r.p.t + (r.h ? " - " + r.h[1] : ""), words) + "</b><small>" + mark(r.snip || r.p.d, words) + "</small></a>";
    }).join("") : '<a aria-disabled="true"><small>Nothing found</small></a>';
    hits.hidden = false;
  }
  q.addEventListener("input", search);
  q.addEventListener("keydown", function (e) {
    var as = hits.querySelectorAll("a[href]");
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!as.length) return;
      sel = (sel + (e.key === "ArrowDown" ? 1 : as.length - 1)) % as.length;
      as.forEach(function (a, i) { a.classList.toggle("sel", i === sel); });
      as[sel].scrollIntoView({ block: "nearest" }); e.preventDefault();
    } else if (e.key === "Enter") {
      var a = as[sel >= 0 ? sel : 0];
      if (a) { window.location.href = a.getAttribute("href"); e.preventDefault(); }
    } else if (e.key === "Escape") { q.value = ""; search(); q.blur(); }
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "/" && document.activeElement !== q && !/INPUT|TEXTAREA/.test(document.activeElement.tagName)) { q.focus(); e.preventDefault(); }
  });
  document.addEventListener("click", function (e) { if (!e.target.closest(".docs-search")) hits.hidden = true; });
})();

/* ocacore.com: menu, reveal-on-scroll, network background, demo console feed */
(function () {
  "use strict";
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // mobile menu
  var toggle = document.querySelector(".nav-toggle");
  var menu = document.querySelector(".menu");
  if (toggle && menu) {
    toggle.addEventListener("click", function () {
      var open = menu.classList.toggle("open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  // reveal on scroll
  var items = document.querySelectorAll(".reveal");
  if ("IntersectionObserver" in window && !reduce) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); }
      });
    }, { rootMargin: "0px 0px -8% 0px" });
    items.forEach(function (el) { io.observe(el); });
  } else {
    items.forEach(function (el) { el.classList.add("in"); });
  }

  // footer year
  var y = document.getElementById("year");
  if (y) y.textContent = new Date().getFullYear();

  // network background
  var cv = document.getElementById("net");
  if (cv && cv.getContext) {
    var ctx = cv.getContext("2d");
    var W, H, dpr, pts = [];
    var colors = ["34,211,238", "167,139,250", "244,114,182", "251,191,36"];
    function resize() {
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      W = window.innerWidth; H = window.innerHeight;
      cv.width = W * dpr; cv.height = H * dpr;
      cv.style.width = W + "px"; cv.style.height = H + "px";
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      var n = Math.round(Math.min(90, (W * H) / 18000));
      pts = [];
      for (var i = 0; i < n; i++) {
        pts.push({
          x: Math.random() * W, y: Math.random() * H,
          vx: (Math.random() - 0.5) * 0.25, vy: (Math.random() - 0.5) * 0.25,
          c: colors[i % colors.length], r: Math.random() * 1.6 + 0.6
        });
      }
    }
    function frame() {
      ctx.clearRect(0, 0, W, H);
      for (var i = 0; i < pts.length; i++) {
        var p = pts[i];
        p.x += p.vx; p.y += p.vy;
        if (p.x < 0 || p.x > W) p.vx *= -1;
        if (p.y < 0 || p.y > H) p.vy *= -1;
        for (var j = i + 1; j < pts.length; j++) {
          var q = pts[j], dx = p.x - q.x, dy = p.y - q.y, d = dx * dx + dy * dy;
          if (d < 140 * 140) {
            ctx.strokeStyle = "rgba(" + p.c + "," + (0.16 * (1 - Math.sqrt(d) / 140)).toFixed(3) + ")";
            ctx.lineWidth = 1;
            ctx.beginPath(); ctx.moveTo(p.x, p.y); ctx.lineTo(q.x, q.y); ctx.stroke();
          }
        }
        ctx.fillStyle = "rgba(" + p.c + ",0.8)";
        ctx.beginPath(); ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2); ctx.fill();
      }
      if (!reduce) requestAnimationFrame(frame);
    }
    resize(); frame();
    window.addEventListener("resize", resize);
  }

  // illustrative console feed (sample messages, not live data)
  var feed = document.getElementById("feed");
  if (feed) {
    var lines = [
      ['c', 'OSA SIP', 'ranked day trade top 10: rel volume, gap, VWAP, RSI'],
      ['a', 'OCA CIP', 'coins in play refreshed (15 min cycle, peak hours)'],
      ['v', 'OOA', 'IV surface rebuilt; Greeks + payoff for vertical spread'],
      ['g', 'RISK', 'entry, stop and targets set before any virtual order'],
      ['c', 'OSA TAM', 'trend end check: ADX, SAR, MACD, SMA 50/200'],
      ['a', 'OCA AI', 'policy core: plan reviewed by risk gate, size capped'],
      ['v', 'OOA AI', 'virtual fill at the ask, never the mid; journal written'],
      ['g', 'LEDGER', 'decision record saved with the reason for every trade']
    ];
    var k = 0;
    function pad(n) { return (n < 10 ? "0" : "") + n; }
    function push() {
      var d = new Date();
      var t = pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
      var l = lines[k++ % lines.length];
      var div = document.createElement("div");
      div.className = "ln";
      div.innerHTML = '<span class="t">' + t + '</span> <span class="' + l[0] + '">' + l[1] + '</span> ' + l[2];
      feed.appendChild(div);
      while (feed.children.length > 3) feed.removeChild(feed.firstChild);
    }
    push(); push(); push();
    if (!reduce) setInterval(push, 2600);
  }
})();

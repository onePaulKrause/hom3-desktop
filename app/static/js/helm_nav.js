/* Nav station dashboard.
   Renders the Helm nav panel: tide curve (canvas), live instrument
   tiles, almanac, route legs, anchor watch. Consumes JSON from the
   /helm/nav/* endpoints. All predicted data is drawn with the PREDICTED
   badge -- it is display-only and never sealed (Helm G3 rule).
   Cards are movable: drag by the card title; order persists via
   POST /helm/nav/layout. Vanilla JS, no deps. Respects
   prefers-reduced-motion. ASCII-only. */

(function () {
  "use strict";

  var TAU = Math.PI * 2;

  function el(id) { return document.getElementById(id); }
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function hm(ts, tzoff) {
    if (ts == null) return "--:--";
    var d = new Date((ts + (tzoff || 0) * 3600) * 1000);
    return pad(d.getUTCHours()) + ":" + pad(d.getUTCMinutes());
  }
  function mm2m(mm) { return (mm / 1000).toFixed(2); }

  /* ---- tide curve on canvas ---- */
  function drawTide(canvas, series, extrema, nowTs, tzoff) {
    if (!canvas || !series || series.length < 2) return;
    var dpr = window.devicePixelRatio || 1;
    var W = canvas.clientWidth, H = canvas.clientHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    var ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, W, H);

    var pad = { l: 34, r: 12, t: 14, b: 22 };
    var t0 = series[0][0], t1 = series[series.length - 1][0];
    var lo = Infinity, hi = -Infinity;
    series.forEach(function (p) { if (p[1] < lo) lo = p[1]; if (p[1] > hi) hi = p[1]; });
    var padv = (hi - lo) * 0.15 || 100; lo -= padv; hi += padv;

    function X(t) { return pad.l + (t - t0) / (t1 - t0) * (W - pad.l - pad.r); }
    function Y(v) { return pad.t + (1 - (v - lo) / (hi - lo)) * (H - pad.t - pad.b); }

    // datum grid (every ~0.25 m)
    ctx.strokeStyle = "rgba(180,214,240,0.10)";
    ctx.fillStyle = "rgba(200,220,235,0.55)";
    ctx.font = "10px ui-monospace,monospace";
    ctx.lineWidth = 1;
    var stepM = 250; // mm
    var startM = Math.ceil(lo / stepM) * stepM;
    for (var v = startM; v <= hi; v += stepM) {
      var y = Y(v);
      ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(W - pad.r, y); ctx.stroke();
      ctx.fillText(mm2m(v), 2, y + 3);
    }
    // hour ticks
    for (var t = t0; t <= t1; t += 3 * 3600) {
      var x = X(t);
      ctx.strokeStyle = "rgba(180,214,240,0.08)";
      ctx.beginPath(); ctx.moveTo(x, pad.t); ctx.lineTo(x, H - pad.b); ctx.stroke();
      ctx.fillText(hm(t, tzoff), x - 12, H - 6);
    }

    // filled water body
    ctx.beginPath();
    ctx.moveTo(X(series[0][0]), Y(series[0][1]));
    series.forEach(function (p) { ctx.lineTo(X(p[0]), Y(p[1])); });
    ctx.lineTo(X(series[series.length - 1][0]), H - pad.b);
    ctx.lineTo(X(series[0][0]), H - pad.b);
    ctx.closePath();
    var grad = ctx.createLinearGradient(0, pad.t, 0, H - pad.b);
    grad.addColorStop(0, "rgba(93,169,224,0.30)");
    grad.addColorStop(1, "rgba(7,21,35,0.55)");
    ctx.fillStyle = grad; ctx.fill();

    // curve stroke
    ctx.beginPath();
    ctx.moveTo(X(series[0][0]), Y(series[0][1]));
    series.forEach(function (p) { ctx.lineTo(X(p[0]), Y(p[1])); });
    ctx.strokeStyle = "#7fc4e8"; ctx.lineWidth = 2; ctx.stroke();

    // extrema markers
    (extrema || []).forEach(function (e) {
      var x = X(e.ts), y = Y(e.level_mm);
      ctx.fillStyle = e.kind === "H" ? "#d9a441" : "#5da9e0";
      ctx.beginPath(); ctx.arc(x, y, 3, 0, TAU); ctx.fill();
      ctx.fillStyle = "rgba(230,240,248,0.85)";
      ctx.fillText(e.kind + " " + hm(e.ts, tzoff), x - 14, y + (e.kind === "H" ? -8 : 16));
    });

    // now line
    if (nowTs && nowTs >= t0 && nowTs <= t1) {
      var nx = X(nowTs);
      ctx.strokeStyle = "rgba(217,164,65,0.8)"; ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.moveTo(nx, pad.t); ctx.lineTo(nx, H - pad.b); ctx.stroke();
      ctx.setLineDash([]);
    }
  }

  /* ---- instrument tiles ---- */
  function setTile(id, val, unit) {
    var e = el(id); if (!e) return;
    e.querySelector(".tile-val").textContent = (val == null ? "--" : val);
    if (unit) { var u = e.querySelector(".tile-unit"); if (u) u.textContent = unit; }
  }

  /* ---- compass rose heading ---- */
  function setHeading(deg) {
    var e = el("nav-compass-needle");
    if (e && deg != null) e.style.transform = "rotate(" + deg + "deg)";
    var lbl = el("nav-compass-label");
    if (lbl) lbl.textContent = (deg == null ? "---" : pad(Math.round(deg))) + "T";
  }

  /* ---- fetch + paint ---- */
  function refresh() {
    var stationSel = el("nav-tide-station");
    var station = stationSel ? stationSel.value : "";
    var q = station ? ("?station=" + encodeURIComponent(station)) : "";
    fetch("/helm/nav/state" + q, { headers: { "Accept": "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var tz = d.tz_offset || 0;
        fillStations(d.stations, d.station);
        applyLayout(d.layout);
        // instruments (measured)
        var i = d.instruments || {};
        setTile("tile-sog", i.sog_kn, "kn");
        setTile("tile-cog", i.cog_deg, "T");
        setTile("tile-sow", i.sow_kn, "kn");
        setTile("tile-depth", i.depth_m, "m");
        setTile("tile-wind", i.wind_kn, "kn");
        setTile("tile-winddir", i.wind_dir_deg, "T");
        setTile("tile-water", i.water_temp_c, "C");
        setTile("tile-pos", i.position || "no fix", "");
        setHeading(i.cog_deg);
        // tide (predicted)
        drawTide(el("nav-tide-canvas"), d.tide_series, d.tide_extrema,
                 d.now_ts, tz);
        renderExtremaList(d.tide_extrema, tz, d.station_name);
        // almanac
        renderAlmanac(d.almanac, tz);
        // route
        renderRoute(d.route);
        // anchor watch
        renderAnchor(d.anchor);
        var stamp = el("nav-updated");
        if (stamp) stamp.textContent = "updated " + hm(d.now_ts, tz);
      })
      .catch(function () {
        var stamp = el("nav-updated");
        if (stamp) stamp.textContent = "offline";
      });
  }

  function renderExtremaList(ex, tz, stationName) {
    var box = el("nav-tide-extrema"); if (!box) return;
    if (!ex || !ex.length) {
      box.innerHTML = '<div class="dim">No station loaded. Add a ' +
        'harmonic table under data/tides/stations to see tides.</div>';
      return;
    }
    var rows = ex.slice(0, 6).map(function (e) {
      return '<div class="tide-row"><span class="tide-k tide-' +
        H3E(e.kind) + '">' + (e.kind === "H" ? "High" : "Low") +
        '</span><span class="tide-t">' + H3E(hm(e.ts, tz)) +
        '</span><span class="tide-h">' + mm2m(e.level_mm) + ' m</span></div>';
    }).join("");
    box.innerHTML = rows;
  }

  function renderAlmanac(a, tz) {
    var box = el("nav-almanac"); if (!box || !a) return;
    box.innerHTML =
      row("Sunrise", hm(a.sunrise, tz)) +
      row("Sunset", hm(a.sunset, tz)) +
      row("Naut. dawn", hm(a.nautical_dawn, tz)) +
      row("Naut. dusk", hm(a.nautical_dusk, tz)) +
      row("Moon", a.moon_phase + " (" + a.moon_illum_pct + "%)");
    function row(k, v) {
      return '<div class="alm-row"><span>' + k + '</span><span>' + H3E(v) +
        '</span></div>';
    }
  }

  function renderRoute(r) {
    var box = el("nav-route"); if (!box) return;
    if (!r || !r.legs || !r.legs.length) {
      box.innerHTML = '<div class="dim">No active route.</div>';
      return;
    }
    var head = '<div class="leg leg-head"><span>Leg</span>' +
      '<span>BRG</span><span>Dist</span><span>ETA</span></div>';
    var rows = r.legs.map(function (l) {
      return '<div class="leg"><span>' + H3E(l.from) + " &rarr; " + H3E(l.to) +
        '</span><span>' + l.bearing_deg.toFixed(0) + 'T</span><span>' +
        l.dist_nm.toFixed(1) + ' nm</span><span>' +
        (l.eta_min != null ? H3E(l.eta_min) + "m" : "--") + '</span></div>';
    }).join("");
    var foot = '<div class="leg leg-foot"><span>Total</span><span></span>' +
      '<span>' + r.total_nm.toFixed(1) + ' nm</span><span>' +
      (r.eta_total_min != null ? H3E(r.eta_total_min) + "m" : "--") + '</span></div>';
    box.innerHTML = head + rows + foot;
  }

  function renderAnchor(a) {
    var box = el("nav-anchor"); if (!box) return;
    if (!a || !a.set) {
      box.innerHTML = '<div class="dim">Anchor not set. ' +
        '<button id="nav-anchor-set" class="btn-mini">Set here</button></div>';
      wireAnchorSet();
      return;
    }
    var cls = a.dragging ? "anchor-alarm" : "anchor-ok";
    box.innerHTML = '<div class="' + cls + '">' +
      '<div class="anchor-big">' + H3E(a.distance_m) + ' m</div>' +
      '<div class="anchor-sub">from set point &middot; radius ' +
      H3E(a.radius_m) + ' m</div>' +
      '<div class="anchor-state">' + (a.dragging ? "DRAGGING" :
      "holding &middot; " + H3E(a.margin_m) + " m margin") + '</div>' +
      '<button id="nav-anchor-clear" class="btn-mini">Clear</button></div>';
    wireAnchorClear();
  }

  function wireAnchorSet() {
    var b = el("nav-anchor-set");
    if (b) b.addEventListener("click", function () {
      fetch("/helm/nav/anchor/set", { method: "POST" }).then(refresh);
    });
  }
  function wireAnchorClear() {
    var b = el("nav-anchor-clear");
    if (b) b.addEventListener("click", function () {
      fetch("/helm/nav/anchor/clear", { method: "POST" }).then(refresh);
    });
  }


  function fillStations(list, current) {
    var sel = el("nav-tide-station");
    if (!sel || !list) return;
    var want = list.join("|");
    if (sel.getAttribute("data-opts") !== want) {
      sel.innerHTML = "";
      list.forEach(function (id) {
        var o = document.createElement("option");
        o.value = id; o.textContent = id;
        sel.appendChild(o);
      });
      sel.setAttribute("data-opts", want);
    }
    if (current && sel.value !== current) sel.value = current;
  }

  /* ---- movable cards: drag by title, order persists ---- */
  function cards() {
    return Array.prototype.slice.call(
      document.querySelectorAll(".navstation .nav-card[data-card]"));
  }
  function currentOrder() {
    return cards()
      .sort(function (a, b) {
        return (parseInt(a.style.order || 0, 10)) -
               (parseInt(b.style.order || 0, 10));
      })
      .map(function (c) { return c.getAttribute("data-card"); });
  }
  function applyLayout(order) {
    if (!order || !order.length) return;
    var pos = {};
    order.forEach(function (id, i) { pos[id] = i + 1; });
    cards().forEach(function (c) {
      var id = c.getAttribute("data-card");
      if (pos[id]) c.style.order = pos[id];
    });
  }
  function persistLayout() {
    fetch("/helm/nav/layout", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ order: currentOrder() }) });
  }
  function wireDrag() {
    var dragging = null;
    cards().forEach(function (card, i) {
      if (!card.style.order) card.style.order = i + 1;
      var handle = card.querySelector("h3");
      if (!handle) return;
      handle.addEventListener("pointerdown", function (ev) {
        if (ev.button !== 0) return;
        if (ev.target && (ev.target.tagName === "SELECT" ||
            ev.target.tagName === "BUTTON")) return;
        dragging = card;
        card.classList.add("dragging");
        handle.setPointerCapture(ev.pointerId);
        ev.preventDefault();
      });
      handle.addEventListener("pointermove", function (ev) {
        if (!dragging) return;
        var under = document.elementFromPoint(ev.clientX, ev.clientY);
        var over = under && under.closest ?
          under.closest(".nav-card[data-card]") : null;
        if (over && over !== dragging) {
          var a = parseInt(dragging.style.order || 0, 10);
          var b = parseInt(over.style.order || 0, 10);
          dragging.style.order = b;
          over.style.order = a;
        }
      });
      function drop(ev) {
        if (!dragging) return;
        dragging.classList.remove("dragging");
        dragging = null;
        persistLayout();
      }
      handle.addEventListener("pointerup", drop);
      handle.addEventListener("pointercancel", drop);
    });
  }

  function init() {
    var sel = el("nav-tide-station");
    if (sel) sel.addEventListener("change", refresh);
    wireDrag();
    refresh();
    var reduced = window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (!reduced) setInterval(refresh, 15000);
    window.addEventListener("resize", function () {
      clearTimeout(window.__navrz);
      window.__navrz = setTimeout(refresh, 200);
    });
  }

  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", init);
  else init();
})();

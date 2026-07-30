/* HOM3 v4p -- CELESTIAL fx. Three duties, all reversible:
   1. STARFIELD: the screensaver's stars as the living background --
      persistent field with twinkle, slow drift, occasional shooting
      stars. Pauses when hidden; static under reduced motion.
   2. MOON: a REAL computed phase (synodic epoch math, correct
      terminator geometry) that REPLACES the anchor glyph in its
      slot while this theme is active; the anchor returns the moment
      you switch away. Tooltip: phase name, illumination, lunar day.
   3. HOUSE MARK: the three-block HOM3 house renders gold -- inline
      SVG marks recolor via CSS; image/text lockups are swapped for
      the gold SVG house and restored on switch. ASCII-only. */
(function () {
  "use strict";
  var host = null, cv = null, ctx = null, stars = [], shots = [];
  var raf = 0, running = false, lastShot = 0;

  function reduced() {
    try { return window.matchMedia && window.matchMedia(
      "(prefers-reduced-motion: reduce)").matches;
    } catch (e) { return false; }
  }
  function on() {
    return document.documentElement.classList
      .contains("theme-celestial");
  }

  /* ---------------- moon math (real) ---------------- */
  var SYNODIC = 29.530588853;                 /* days */
  var EPOCH = Date.UTC(2000, 0, 6, 18, 14);   /* known new moon */
  function calc(t) {
    var days = (t - EPOCH) / 86400000;
    var age = ((days % SYNODIC) + SYNODIC) % SYNODIC;
    var p = age / SYNODIC;                    /* 0 new .. .5 full */
    var frac = (1 - Math.cos(2 * Math.PI * p)) / 2;
    var names = ["New Moon", "Waxing Crescent", "First Quarter",
                 "Waxing Gibbous", "Full Moon", "Waning Gibbous",
                 "Last Quarter", "Waning Crescent"];
    return { p: p, age: age, frac: frac,
             waxing: p < 0.5,
             name: names[Math.round(p * 8) % 8] };
  }

  function renderMoon(canvas, p) {
    /* lit region = lit-side HALF-DISC, then the terminator ellipse
       (rx=|cos(2*pi*p)|) is ADDED when gibbous or ERASED when
       crescent. Exact at new (all dark), quarters (clean halves),
       and full (whole disc lit). */
    var s = canvas.width;
    var g = canvas.getContext("2d");
    var c = s / 2, r = s / 2 - 2;
    g.clearRect(0, 0, s, s);
    g.beginPath(); g.arc(c, c, r, 0, 6.2832);
    g.fillStyle = "#16283f"; g.fill();
    g.lineWidth = 1.4; g.strokeStyle = "rgba(232,240,250,.5)";
    g.stroke();
    var cosT = Math.cos(2 * Math.PI * p);
    var frac = (1 - cosT) / 2;
    if (frac <= 0.004) return;
    var right = p < 0.5;             /* lit limb side */
    var rx = Math.max(Math.abs(cosT) * (r - 0.6), 0.01);
    /* paint lit shape on an offscreen, then clip-composite in */
    var off = document.createElement("canvas");
    off.width = off.height = s;
    var o = off.getContext("2d");
    o.beginPath();                   /* lit half-disc */
    if (right) o.arc(c, c, r - 0.6, -Math.PI / 2, Math.PI / 2);
    else o.arc(c, c, r - 0.6, Math.PI / 2, Math.PI * 1.5);
    o.closePath();
    o.fillStyle = "#f2ead2"; o.fill();
    o.beginPath();
    o.ellipse(c, c, rx, r - 0.6, 0, 0, 6.2832);
    if (cosT < 0) {                  /* gibbous: add the bulge */
      o.fill();
    } else {                         /* crescent: carve it out */
      o.globalCompositeOperation = "destination-out";
      o.fill();
      o.globalCompositeOperation = "source-over";
    }
    /* craters, only atop the lit surface */
    o.globalCompositeOperation = "source-atop";
    o.globalAlpha = 0.16; o.fillStyle = "#8a7f66";
    [[0.3, -0.25, 0.16], [-0.15, 0.3, 0.12],
     [0.05, 0.02, 0.09]].forEach(function (k) {
      o.beginPath();
      o.arc(c + k[0] * r, c + k[1] * r, k[2] * r, 0, 6.2832);
      o.fill();
    });
    o.globalAlpha = 1;
    o.globalCompositeOperation = "source-over";
    g.save();
    g.beginPath(); g.arc(c, c, r - 0.6, 0, 6.2832); g.clip();
    g.drawImage(off, 0, 0);
    g.restore();
  }

  /* ---- moon: renders into the server-placed slot next to the
     tabs (#hom3-moon-slot). No discovery, no swapping -- the slot
     is in _base.html and the theme class shows or hides it. ---- */
  function mountMoon() {
    var slot = document.getElementById("hom3-moon-slot");
    if (!slot || slot.querySelector("canvas")) return;
    var m = calc(Date.now());
    slot.title = m.name + " -- " + Math.round(m.frac * 100) +
      "% lit -- day " + m.age.toFixed(1) + " of " +
      SYNODIC.toFixed(1);
    var mc = document.createElement("canvas");
    var px = 22;
    mc.width = px * 2; mc.height = px * 2;
    mc.style.width = px + "px"; mc.style.height = px + "px";
    slot.appendChild(mc);
    renderMoon(mc, m.p);
    try { window.__ceMoon = m; } catch (e) {}
  }

  /* -------------- starfield -------------- */
  function mountSky() {
    if (host) return;
    host = document.createElement("div");
    host.className = "ce-fx";
    cv = document.createElement("canvas");
    host.appendChild(cv);
    document.body.appendChild(host);
    ctx = cv.getContext("2d");
    resize();
    window.addEventListener("resize", resize);
  }
  function resize() {
    if (!cv) return;
    cv.width = Math.floor(window.innerWidth / 2);
    cv.height = Math.floor(window.innerHeight / 2);
    seed();
  }
  function seed() {
    stars = [];
    var n = Math.max(60, Math.floor(cv.width * cv.height / 4200));
    for (var i = 0; i < n; i++) {
      stars.push({ x: Math.random() * cv.width,
        y: Math.random() * cv.height,
        r: 0.4 + Math.random() * 1.1,
        a: 0.35 + Math.random() * 0.5,
        tw: Math.random() * 6.28,
        ts: 0.008 + Math.random() * 0.02,
        warm: Math.random() < 0.18 });
    }
    if (reduced() && ctx) drawStatic();
  }
  function drawStatic() {
    ctx.clearRect(0, 0, cv.width, cv.height);
    stars.forEach(function (s) {
      ctx.beginPath();
      ctx.fillStyle = s.warm ?
        "rgba(255,231,170," + s.a + ")" :
        "rgba(230,240,255," + s.a + ")";
      ctx.arc(s.x, s.y, s.r, 0, 6.2832);
      ctx.fill();
    });
  }
  function step(t) {
    raf = 0;
    if (!running) return;
    ctx.clearRect(0, 0, cv.width, cv.height);
    for (var i = 0; i < stars.length; i++) {
      var s = stars[i];
      s.tw += s.ts;
      s.x -= 0.012;                          /* slow drift */
      if (s.x < -2) s.x = cv.width + 2;
      var a = s.a * (0.72 + 0.28 * Math.sin(s.tw));
      ctx.beginPath();
      ctx.fillStyle = s.warm ?
        "rgba(255,231,170," + a + ")" :
        "rgba(230,240,255," + a + ")";
      ctx.arc(s.x, s.y, s.r, 0, 6.2832);
      ctx.fill();
    }
    if (t - lastShot > 7000 + Math.random() * 9000) {
      lastShot = t;
      shots.push({ x: Math.random() * cv.width * 0.7,
        y: Math.random() * cv.height * 0.35,
        vx: 2.6 + Math.random() * 1.6, vy: 1.1, life: 1 });
    }
    for (var j = shots.length - 1; j >= 0; j--) {
      var sh = shots[j];
      sh.x += sh.vx; sh.y += sh.vy; sh.life -= 0.02;
      if (sh.life <= 0) { shots.splice(j, 1); continue; }
      var grad = ctx.createLinearGradient(
        sh.x - sh.vx * 8, sh.y - sh.vy * 8, sh.x, sh.y);
      grad.addColorStop(0, "rgba(230,240,255,0)");
      grad.addColorStop(1, "rgba(255,246,214," +
        (0.85 * sh.life) + ")");
      ctx.strokeStyle = grad; ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(sh.x - sh.vx * 8, sh.y - sh.vy * 8);
      ctx.lineTo(sh.x, sh.y); ctx.stroke();
    }
    raf = requestAnimationFrame(step);
  }
  function setRunning(v) {
    v = v && on() && !reduced() && !document.hidden;
    if (v === running) return;
    running = v;
    if (running && !raf) raf = requestAnimationFrame(step);
  }

  function sync() {
    if (on()) {
      mountSky();
      if (reduced()) drawStatic(); else setRunning(true);
      mountMoon();
    } else {
      setRunning(false);
      if (ctx && cv) ctx.clearRect(0, 0, cv.width, cv.height);
    }
  }
  document.addEventListener("visibilitychange", function () {
    setRunning(!document.hidden);
  });
  new MutationObserver(sync).observe(document.documentElement,
    { attributes: true, attributeFilter: ["class"] });
  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", sync);
  else sync();

  window.__ceFx = {
    stars: function () { return stars.length; },
    running: function () { return running; },
    calc: calc,
    render: function (p, size) {
      var c = document.createElement("canvas");
      c.width = c.height = (size || 22) * 2;
      renderMoon(c, p);
      return c;
    }
  };
})();

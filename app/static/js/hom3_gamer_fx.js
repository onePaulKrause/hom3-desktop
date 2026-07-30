/* HOM3 v4n -- GAMER theme FX layer. Ember particles rising through a
   scanline field with a breathing vignette. Mounts only under
   html.theme-gamer; pauses when the tab hides; disabled entirely
   under prefers-reduced-motion. Pointer-events none -- never in the
   way. ASCII-only. */
(function () {
  "use strict";
  var host = null, cv = null, ctx = null, parts = [], raf = 0;
  var running = false;

  function reduced() {
    try {
      return window.matchMedia &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    } catch (e) { return false; }
  }
  function isGamer() {
    return document.documentElement.classList.contains("theme-gamer");
  }

  function mount() {
    if (host) return;
    host = document.createElement("div");
    host.className = "gm-fx";
    host.innerHTML = '<div class="gm-scan"></div>' +
      '<div class="gm-vign"></div>';
    cv = document.createElement("canvas");
    host.insertBefore(cv, host.firstChild);
    document.body.appendChild(host);
    ctx = cv.getContext("2d");
    resize();
    window.addEventListener("resize", resize);
  }

  function resize() {
    if (!cv) return;
    cv.width = Math.floor(window.innerWidth / 2);
    cv.height = Math.floor(window.innerHeight / 2);
  }

  function spawn() {
    var w = cv.width, h = cv.height;
    return {
      x: Math.random() * w,
      y: h + 6 + Math.random() * 20,
      r: 0.6 + Math.random() * 1.8,
      vy: 0.25 + Math.random() * 0.7,
      vx: (Math.random() - 0.5) * 0.25,
      hue: Math.random() < 0.8 ? 350 : 18,   /* blood or ember */
      life: 0.6 + Math.random() * 0.4
    };
  }

  function step() {
    raf = 0;
    if (!running) return;
    var w = cv.width, h = cv.height;
    ctx.clearRect(0, 0, w, h);
    if (parts.length < 46 && Math.random() < 0.5)
      parts.push(spawn());
    for (var i = parts.length - 1; i >= 0; i--) {
      var p = parts[i];
      p.y -= p.vy;
      p.x += p.vx + Math.sin((p.y + i) * 0.02) * 0.15;
      p.life -= 0.0022;
      if (p.y < -8 || p.life <= 0) { parts.splice(i, 1); continue; }
      var a = Math.max(0, Math.min(0.8, p.life));
      ctx.beginPath();
      ctx.fillStyle = "hsla(" + p.hue + ",95%,60%," + a + ")";
      ctx.shadowColor = "hsla(" + p.hue + ",95%,55%," + a + ")";
      ctx.shadowBlur = 6;
      ctx.arc(p.x, p.y, p.r, 0, 6.2832);
      ctx.fill();
    }
    ctx.shadowBlur = 0;
    raf = requestAnimationFrame(step);
  }

  function setRunning(on) {
    on = on && isGamer() && !reduced() && !document.hidden;
    if (on === running) return;
    running = on;
    if (running && !raf) raf = requestAnimationFrame(step);
  }

  function sync() {
    if (isGamer() && !reduced()) {
      mount();
      setRunning(true);
    } else {
      setRunning(false);
      if (ctx && cv) ctx.clearRect(0, 0, cv.width, cv.height);
    }
  }

  document.addEventListener("visibilitychange", function () {
    setRunning(!document.hidden);
  });
  /* react to live theme switches */
  var mo = new MutationObserver(sync);
  mo.observe(document.documentElement,
             { attributes: true, attributeFilter: ["class"] });

  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", sync);
  else sync();
  window.__gmFx = { count: function () { return parts.length; },
                    running: function () { return running; } };
})();

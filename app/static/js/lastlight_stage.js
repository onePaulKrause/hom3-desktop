/* HOM3 v4j -- LastLight stage. Locates the EXISTING game's play
   surface (largest canvas; fixed-size game container as fallback),
   wraps it IN PLACE (same node -- engine references intact), enlarges
   to ~3x centered with fullscreen + scale nudger (persisted), and
   stops arrows/space from scrolling the page during play. Everything
   else on the page stays exactly where it was, above or below.
   If no surface is found within 5s it does nothing and says so. */
(function () {
  "use strict";
  function ready(fn) {
    if (document.readyState === "loading")
      document.addEventListener("DOMContentLoaded", fn);
    else fn();
  }

  function pickSurface() {
    // Prefer the known game canvas by id -- avoids wrapping a preview or
    // minimap canvas, which is what left the enlarged stage blank while the
    // real game kept rendering in its original small position.
    var named = document.getElementById("ll-canvas");
    if (named && named.tagName === "CANVAS")
      return { el: named, kind: "canvas" };
    var best = null, area = 0;
    var cs = document.querySelectorAll("canvas");
    for (var i = 0; i < cs.length; i++) {
      var r = cs[i].getBoundingClientRect();
      var a = r.width * r.height;
      if (a > area) { area = a; best = cs[i]; }
    }
    if (best) return { el: best, kind: "canvas" };
    var sel = document.querySelectorAll(
      '[class*="game"],[class*="stage"],[class*="board"],' +
      '[id*="game"],[id*="lastlight"]');
    for (var j = 0; j < sel.length; j++) {
      if (sel[j].closest(".ll-stage")) continue;
      var r2 = sel[j].getBoundingClientRect();
      if (r2.width >= 200 && r2.height >= 150)
        return { el: sel[j], kind: "box" };
    }
    return null;
  }

  function build(surface) {
    if (document.querySelector(".ll-stage")) return;
    var el = surface.el;
    var stage = document.createElement("div");
    stage.className = "ll-stage";
    stage.tabIndex = 0;
    el.parentNode.insertBefore(stage, el);
    var bar = document.createElement("div");
    bar.className = "ll-bar";
    bar.innerHTML =
      '<span class="ll-title">Lastlight</span>' +
      '<span class="ll-hint">play area enlarged -- options and info' +
      ' remain above/below</span>' +
      '<span class="ll-ctl">' +
      '<button type="button" data-ll="minus" title="smaller">-' +
      '</button>' +
      '<button type="button" data-ll="plus" title="larger">+' +
      '</button>' +
      '<button type="button" data-ll="fs" title="fullscreen">' +
      '&#x26F6;</button></span>';
    stage.appendChild(bar);
    var frame = document.createElement("div");
    frame.className = "ll-frame";
    stage.appendChild(frame);

    if (surface.kind === "canvas") {
      frame.appendChild(el);
      el.classList.add("ll-canvas");
      var ar = (el.width && el.height) ? (el.width / el.height) : 1.5;
      stage.style.setProperty("--ll-ar", String(ar));
    } else {
      // fixed-size container: visual scale, space reserved
      var wrap = document.createElement("div");
      wrap.className = "ll-scalewrap";
      frame.appendChild(wrap);
      wrap.appendChild(el);
      var base = el.getBoundingClientRect();
      var rescale = function () {
        var fw = frame.clientWidth - 2;
        var k = base.width ? fw / base.width : 1;
        wrap.style.transform = "scale(" + k.toFixed(3) + ")";
        wrap.style.height = Math.round(base.height * k) + "px";
        wrap.style.width = Math.round(base.width) + "px";
        wrap.style.margin = "0 auto";
      };
      rescale();
      window.addEventListener("resize", rescale);
      stage.__rescale = rescale;
    }

    var KEY = "hom3_ll_width";
    var w = 0;
    try { w = parseInt(localStorage.getItem(KEY) || "0", 10); }
    catch (e) {}
    if (!w) w = Math.min(window.innerWidth * 0.96, 1100);
    function apply() {
      stage.style.maxWidth = Math.round(w) + "px";
      try { localStorage.setItem(KEY, String(Math.round(w))); }
      catch (e) {}
      if (stage.__rescale) stage.__rescale();
    }
    apply();
    bar.addEventListener("click", function (e) {
      var t = e.target;
      var op = t.getAttribute && t.getAttribute("data-ll");
      if (!op) return;
      if (op === "plus")
        w = Math.min(w * 1.15, window.innerWidth * 0.98);
      else if (op === "minus")
        w = Math.max(w / 1.15, 360);
      else if (op === "fs") {
        var fn = stage.requestFullscreen ||
          stage.webkitRequestFullscreen;
        if (fn) try { fn.call(stage); } catch (er) {}
        return;
      }
      apply();
    });

    window.addEventListener("keydown", function (e) {
      var keys = ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
                  " "];
      if (keys.indexOf(e.key) < 0) return;
      var tag = (e.target && e.target.tagName || "").toLowerCase();
      if (tag !== "input" && tag !== "textarea" && tag !== "select")
        e.preventDefault();   // page never scrolls mid-play;
                              // game listeners still receive the key
    }, { passive: false });
    el.addEventListener("click", function () {
      try { el.focus && el.focus(); } catch (er) {}
    });
    try { console.log("[ll-stage] play surface enlarged (" +
                      surface.kind + ")"); } catch (er) {}
  }

  ready(function () {
    var tries = 0;
    var t = setInterval(function () {
      tries += 1;
      var s = pickSurface();
      if (s) { clearInterval(t); build(s); }
      else if (tries >= 20) {
        clearInterval(t);
        try { console.warn(
          "[ll-stage] no game surface found -- stage idle"); }
        catch (er) {}
      }
    }, 250);
  });
})();

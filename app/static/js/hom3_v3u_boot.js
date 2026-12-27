/* The theme layer, on every page (from _base.html): the banner lockup
   around the brand, the nautical fx nodes, the theme's own files, and the
   agents panel inside Settings. ASCII-only. */
(function () {
  "use strict";
  function ready(fn) {
    if (document.readyState === "loading")
      document.addEventListener("DOMContentLoaded", fn);
    else fn();
  }

  function ensureTheme() {
    var root = document.documentElement, body = document.body;
    if (/theme-/.test(root.className) || /theme-/.test(body.className))
      return;
    var OK = ["cyber", "corporate", "nautical", "gamer", "celestial"];
    var srv = null;
    try { srv = body ? body.getAttribute("data-theme") : null; } catch (e) {}
    var saved = null;
    try { saved = localStorage.getItem("hom3_theme"); } catch (e) {}
    var key = (OK.indexOf(srv) >= 0) ? srv :
              ((OK.indexOf(saved) >= 0) ? saved : "nautical");
    if (srv && key === srv && saved !== srv) {
      try { localStorage.setItem("hom3_theme", srv); } catch (e) {}
    }
    root.classList.add("theme-" + key);
  }

  function wrapBanner() {
    if (document.querySelector(".hom3-banner")) return;
    var walker = document.createTreeWalker(
      document.body, NodeFilter.SHOW_TEXT, null);
    var node = null;
    while (walker.nextNode()) {
      var v = walker.currentNode.nodeValue;
      if (v && /\bHOM3\b/.test(v) && v.trim().length < 60) {
        node = walker.currentNode; break;
      }
    }
    if (!node) return;
    var host = node.parentElement;
    var idx = node.nodeValue.indexOf("HOM3");
    var before = node.nodeValue.slice(0, idx);
    var after = node.nodeValue.slice(idx + 4);
    var banner = document.createElement("span");
    banner.className = "hom3-banner";
    var svg = host.querySelector("svg");
    if (svg) {
      var mark = document.createElement("span");
      mark.className = "mark";
      mark.appendChild(svg);
      banner.appendChild(mark);
    }
    var word = document.createElement("span");
    word.className = "hom3-wordmark";
    word.textContent = "HOM3";
    banner.appendChild(word);
    var frag = document.createDocumentFragment();
    if (before) frag.appendChild(document.createTextNode(before));
    frag.appendChild(banner);
    if (after) frag.appendChild(document.createTextNode(after));
    host.replaceChild(frag, node);
  }

  function fxNodes() {
    var fx = document.getElementById("theme-fx");
    if (!fx) {
      fx = document.createElement("div");
      fx.id = "theme-fx";
      fx.style.cssText =
        "position:fixed;inset:0;pointer-events:none;z-index:0";
      document.body.appendChild(fx);
    }
    ["fx-caustic-2", "fx-motes"].forEach(function (c) {
      if (!fx.querySelector("." + c)) {
        var d = document.createElement("div");
        d.className = c;
        fx.appendChild(d);
      }
    });
  }

  function mountAgents() {
    if (location.pathname.replace(/\/+$/, "") !== "/settings") return;
    fetch("/agents/fragment")
      .then(function (r) { return r.text(); })
      .then(function (html) {
        var host = document.querySelector("main") || document.body;
        var box = document.createElement("div");
        box.className = "span-12";
        box.innerHTML = html;
        host.insertBefore(box, host.firstChild);
        Array.prototype.forEach.call(box.querySelectorAll("script"), function (sc) {
          var n = document.createElement("script");
          if (sc.src) n.src = sc.src; else n.text = sc.text;
          document.body.appendChild(n);
        });
      }).catch(function () {});
  }

  ready(function () {
    try { ensureTheme(); } catch (e) {}
    try { wrapBanner(); } catch (e) {}
    try { fxNodes(); } catch (e) {}

  /* ---- theme asset loader ONLY. No buttons, no pickers,
     no theme logic -- just guarantees the two theme stylesheets and
     fx are present on every page, same effect as shipping them in
     the base template. Idempotent by element id. ---- */
  function hom3ThemeAssets() {
    [["link", "hom3-gamer-css", "/static/css/hom3_gamer.css"],
     ["link", "hom3-celestial-css",
      "/static/css/hom3_celestial.css"],
     ["script", "hom3-gamer-fx", "/static/js/hom3_gamer_fx.js"],
     ["script", "hom3-celestial-fx",
      "/static/js/hom3_celestial_fx.js"]
    ].forEach(function (t) {
      if (document.getElementById(t[1])) return;
      var e = document.createElement(t[0]);
      e.id = t[1];
      if (t[0] === "link") {
        e.rel = "stylesheet"; e.href = t[2];
        document.head.appendChild(e);
      } else {
        e.src = t[2];
        (document.body || document.head).appendChild(e);
      }
    });
  }
  try { hom3ThemeAssets(); } catch (e) {}
    try { mountAgents(); } catch (e) {}
  });
})();

/* HOM3 v3y -- in-app integration for the v3u theme layer. Runs from
   _base.html on every page: banner lockup around the existing brand,
   nautical fx nodes, per-theme tab filtering, and mounts the Appearance
   controls inside Settings. No template surgery beyond the one asset
   block; behavior lives here. ASCII-only. */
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

  function navHrefs() {
    return Array.prototype.map.call(
      document.querySelectorAll("a.tab-link"),
      function (a) { return a.getAttribute("href"); }
    ).filter(Boolean);
  }

  function filterTabs() {
    var hrefs = navHrefs();
    if (!hrefs.length) return;
    fetch("/api/ui/tab-visibility?hrefs=" +
          encodeURIComponent(hrefs.join(",")))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || !d.visible) return;
        var vis = {};
        d.visible.forEach(function (h) { vis[h] = 1; });
        document.querySelectorAll("a.tab-link").forEach(function (a) {
          var h = a.getAttribute("href");
          if (h && h !== "/lock" && !vis[h]) a.style.display = "none";
        });
      }).catch(function () {});
  }

  function mountSettings() {
    if (location.pathname.replace(/\/+$/, "") !== "/settings") return;
    var q = "?hrefs=" + encodeURIComponent(navHrefs().join(","));
    fetch("/api/ui/appearance-fragment" + q)
      .then(function (r) { return r.text(); })
      .then(function (html) {
        var host = document.querySelector("main") ||
          document.querySelector(".content") || document.body;
        var box = document.createElement("div");
        box.innerHTML = html;
        host.insertBefore(box, host.firstChild);
        wireAppearance(box);
        fetch("/agents/fragment")
          .then(function (r) { return r.text(); })
          .then(function (html) {
            var ag = document.createElement("div");
            ag.innerHTML = html;
            box.appendChild(ag);
            var scripts = ag.querySelectorAll("script");
            Array.prototype.forEach.call(scripts, function (sc) {
              var n = document.createElement("script");
              if (sc.src) n.src = sc.src; else n.text = sc.text;
              document.body.appendChild(n);
            });
          }).catch(function () {});
      }).catch(function () {});
  }

  function mountTeamPill() {
    var path = location.pathname.replace(/\/+$/, "");
    if (path !== "/projects" && path !== "/research") return;
    var ctx = "tab:" + path.slice(1);
    fetch("/agents/resolve?context=" + encodeURIComponent(ctx))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || !d.agents || !d.agents.length) return;
        var bar = document.createElement("div");
        bar.className = "hom3-teampill";
        var label = d.team ? d.team.name : d.agents[0].name;
        bar.innerHTML = '<span class="tp-name">TEAM ' +
          label.replace(/[&<>]/g, "") + "</span>" +
          d.agents.map(function (a) {
            return '<span class="ag-chip">' +
              String(a.name).replace(/[&<>]/g, "") + "</span>";
          }).join("") +
          '<a href="/settings" title="manage agents">&#9881;</a>';
        var css = document.createElement("link");
        css.rel = "stylesheet"; css.href = "/static/css/agents.css";
        document.head.appendChild(css);
        var host = document.querySelector("main") ||
          document.querySelector(".content") || document.body;
        host.insertBefore(bar, host.firstChild);
      }).catch(function () {});
  }

  function wireAppearance(box) {
    box.querySelectorAll("[data-theme-radio]").forEach(function (r) {
      r.addEventListener("change", function () {
        if (!r.checked) return;
        try { localStorage.setItem("hom3_theme", r.value); } catch (e) {}
        fetch("/api/ui/theme", { method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ theme: r.value }) })
          .then(function () { location.reload(); },
                function () { location.reload(); });
      });
    });
    function theme() {
      var c = box.querySelector("[data-theme-radio]:checked");
      return c ? c.value : "";
    }
    var status = box.querySelector("[data-tab-status]");
    var save = box.querySelector("[data-tab-save]");
    if (save) save.addEventListener("click", function () {
      var tabs = [];
      box.querySelectorAll("[data-tab-check]").forEach(function (c) {
        if (c.checked) tabs.push(c.value);
      });
      fetch("/api/ui/tab-visibility", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ theme: theme(), tabs: tabs }) })
        .then(function () {
          if (status) { status.textContent = "Saved.";
            setTimeout(function () { status.textContent = ""; }, 1600); }
          filterTabs();
        });
    });
    var reset = box.querySelector("[data-tab-reset]");
    if (reset) reset.addEventListener("click", function () {
      fetch("/api/ui/tab-visibility/reset", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ theme: theme() }) })
        .then(function () { location.reload(); });
    });
  }

  ready(function () {
    try { ensureTheme(); } catch (e) {}
    try { wrapBanner(); } catch (e) {}
    try { fxNodes(); } catch (e) {}
    try { filterTabs(); } catch (e) {}

  /* ---- v4r: theme asset loader ONLY. No buttons, no pickers,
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
    try { mountSettings(); } catch (e) {}
    try { mountTeamPill(); } catch (e) {}
  });
})();

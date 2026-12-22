/* HOM3 bottom-bar glyphs (app line).
 * The overlay's bottom bar (static/overlay/narrownav.js) draws only its own
 * eight icons, by name. This paints each page's own glyph into the bar and
 * the menu the overlay built, keyed by the item id the overlay stamps on
 * each link (data-h3-id) or, in the menu, by the link's path
 * (data-h3-match). Additive and optional: without it the bar still works
 * and shows the overlay's nearest icon. No network, no storage, no cookies.
 *
 * Also sets html.h3-cover-on while the launch screen or the
 * screensaver shows, so the bar steps aside (css/hom3_overlay_theme.css,
 * rule 6, does the same with :has() where the browser has it).
 *
 * GENERATED from app/navbar_theme.py CATALOG. Do not hand-edit the two
 * tables: tests/test_navbar_theme.py fails if they differ from the catalog.
 */
(function () {
  "use strict";
  /*GLYPHS-BEGIN*/
  var GLYPHS = {
    "dashboard": "<rect x='8' y='2.5' width='8' height='8' rx='1.4' fill='currentColor' stroke='none'/><rect x='3' y='13' width='8' height='8' rx='1.4' fill='currentColor' stroke='none'/><rect x='13' y='13' width='8' height='8' rx='1.4' fill='currentColor' stroke='none'/>",
    "parlor": "<rect x='9' y='3' width='6' height='11' rx='3'/><path d='M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3M8.5 21h7'/>",
    "paul": "<path d='M3 17l6-6 4 4 8-8'/><path d='M15 7h6v6'/>",
    "paulie": "<rect x='5' y='9' width='14' height='10' rx='2'/><circle cx='12' cy='4.2' r='1.2'/><path d='M12 9V5.4M9.5 13.5v1M14.5 13.5v1M2.5 13v3M21.5 13v3'/>",
    "arby": "<path d='M4 8h15M15 4l4 4-4 4M20 16H5M9 12l-4 4 4 4'/>",
    "research": "<circle cx='11' cy='11' r='6.5'/><path d='M16 16l5 5'/>",
    "vc": "<rect x='3' y='7.5' width='18' height='12.5' rx='2'/><path d='M9 7.5v-2a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2M3 13h18'/>",
    "projects": "<rect x='5' y='4.5' width='14' height='16.5' rx='2'/><path d='M9 4.5v-1a.5.5 0 0 1 .5-.5h5a.5.5 0 0 1 .5.5v1M8.5 11l1.5 1.5 2.5-2.5M8.5 16l1.5 1.5 2.5-2.5M15 11.5h1M15 16.5h1'/>",
    "library": "<path d='M5 19.5V6a2 2 0 0 1 2-2h12v14H7a2 2 0 0 0-2 2z'/><path d='M5 19.5A2.5 2.5 0 0 0 7.5 22H19'/>",
    "vault": "<rect x='5' y='10.5' width='14' height='10' rx='2'/><path d='M8 10.5v-3a4 4 0 0 1 8 0v3M12 14.5V17'/>",
    "stars": "<path d='M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z'/>",
    "audit": "<path d='M6 3h8.5L19 7.5V21H6z'/><path d='M14 3v5h5M9 14.5l2 2 4-4'/>",
    "sandbox": "<path d='M12 3l8 4.5v9L12 21l-8-4.5v-9z'/><path d='M4 7.5l8 4.5 8-4.5M12 12v9'/>",
    "lastlight": "<path d='M12 3c.5 3 4.5 5 4.5 10a4.5 4.5 0 0 1-9 0c0-2 1-3.5 2-4.5.3 1.5 1 2.5 2 2.5 0-3-1-5 .5-8z'/>",
    "terminal": "<rect x='3' y='4.5' width='18' height='15' rx='2'/><path d='M7 9.5l3 2.5-3 2.5M12.5 15H17'/>",
    "portal": "<circle cx='12' cy='12' r='8.5'/><path d='M3.5 12h17M12 3.5c2.8 2.8 2.8 14.2 0 17M12 3.5c-2.8 2.8-2.8 14.2 0 17'/>",
    "media": "<rect x='3' y='5' width='18' height='14' rx='2'/><path d='M10 9.2v5.6l4.8-2.8z'/>",
    "stream": "<circle cx='12' cy='12' r='1.8'/><path d='M8.2 8.2a5.4 5.4 0 0 0 0 7.6M15.8 8.2a5.4 5.4 0 0 1 0 7.6M5.3 5.3a9.5 9.5 0 0 0 0 13.4M18.7 5.3a9.5 9.5 0 0 1 0 13.4'/>",
    "music": "<circle cx='7' cy='17.5' r='2.4' fill='currentColor' stroke='none'/><circle cx='17' cy='15.5' r='2.4' fill='currentColor' stroke='none'/><path d='M9.4 17.5V6.2l10-2.2v11.5'/><path d='M9.4 9.6l10-2.2'/>",
    "creator": "<circle cx='12' cy='12' r='8.5'/><circle cx='12' cy='12' r='2.4'/><path d='M12 6.2a5.8 5.8 0 0 1 5.8 5.8'/>",
    "marketing": "<path d='M4 20l4-1L19 8l-3-3L5 16l-1 4z'/><path d='M13 7l3 3'/>",
    "arcade": "<rect x='2.5' y='7.5' width='19' height='10' rx='5'/><path d='M7.5 10.5v4M5.5 12.5h4M15 11.5h.01M17.5 13.5h.01'/>",
    "nft": "<path d='M12 3l7.8 4.5v9L12 21l-7.8-4.5v-9z'/><path d='M12 8.5l3 3.5-3 3.5-3-3.5z'/>",
    "memorabilia": "<circle cx='12' cy='15.5' r='5'/><path d='M8 3h8M8 3l2.3 7.8M16 3l-2.3 7.8'/>",
    "security": "<path d='M12 3l7.5 2.8v5.7c0 4.3-3.2 7.6-7.5 8.9-4.3-1.3-7.5-4.6-7.5-8.9V5.8z'/><path d='M9 12l2.2 2.2 4-4.2'/>",
    "sales": "<circle cx='12' cy='12' r='8.5'/><path d='M14.8 9.2c-.5-1-1.5-1.5-2.8-1.5-1.6 0-2.8.9-2.8 2.1 0 1.3 1.1 1.8 2.8 2.2s2.8 1 2.8 2.3c0 1.2-1.2 2.1-2.8 2.1-1.3 0-2.4-.6-2.9-1.6M12 6v1.700M12 16.4V18'/>",
    "messages": "<rect x='3' y='5.5' width='18' height='13' rx='2'/><path d='M3.5 7.5l8.5 6 8.5-6'/>",
    "comms": "<path d='M4 5h16v11H9l-5 4V5z'/>",
    "solsurfer": "<path d='M3 9c2.2 0 2.2-2.5 4.5-2.5S9.8 9 12 9s2.2-2.5 4.5-2.5S18.8 9 21 9M3 15.5c2.2 0 2.2-2.5 4.5-2.5S9.8 15.5 12 15.5s2.2-2.5 4.5-2.5S18.8 15.5 21 15.5'/>",
    "legacy": "<circle cx='12' cy='5' r='2.2'/><circle cx='6' cy='18.5' r='2.2'/><circle cx='18' cy='18.5' r='2.2'/><path d='M12 7.2V11M6 16.3V14a3 3 0 0 1 3-3h6a3 3 0 0 1 3 3v2.3'/>",
    "helm": "<circle cx='12' cy='12' r='7'/><circle cx='12' cy='12' r='2.4'/><path d='M12 3v4M12 17v4M3 12h4M17 12h4M6.2 6.2l2.6 2.6M17.8 6.2l-2.6 2.6M6.2 17.8l2.6-2.6M17.8 17.8l-2.6-2.6'/>",
    "ethos": "<path d='M12 4v16M8 20h8M5.5 7.5h13M5.5 7.5L3 13.5a2.7 2.7 0 0 0 5 0zM18.5 7.5L16 13.5a2.7 2.7 0 0 0 5 0z'/>",
    "settings": "<circle cx='12' cy='12' r='3.4'/><path d='M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5 5l2.1 2.1M16.9 16.9L19 19M19 5l-2.1 2.1M7.1 16.9L5 19'/>"
  };
  /*GLYPHS-END*/
  /*HREFS-BEGIN*/
  var BY_HREF = {
    "/": "dashboard",
    "/parlor": "parlor",
    "/paul": "paul",
    "/paulie": "paulie",
    "/arby": "arby",
    "/research": "research",
    "/vc": "vc",
    "/projects": "projects",
    "/library": "library",
    "/vault": "vault",
    "/stars": "stars",
    "/audit": "audit",
    "/sandbox": "sandbox",
    "/lastlight": "lastlight",
    "/terminal": "terminal",
    "/portal": "portal",
    "/media": "media",
    "/stream": "stream",
    "/music": "music",
    "/creator": "creator",
    "/marketing": "marketing",
    "/arcade": "arcade",
    "/nft": "nft",
    "/memorabilia": "memorabilia",
    "/security": "security",
    "/sales": "sales",
    "/messages": "messages",
    "/comms": "comms",
    "/solsurfer": "solsurfer",
    "/legacy": "legacy",
    "/helm": "helm",
    "/ethos": "ethos",
    "/settings": "settings"
  };
  /*HREFS-END*/
  var d = document;

  function paintLink(a) {
    var id = a.getAttribute("data-h3-id");
    if (!id || !GLYPHS[id]) { id = BY_HREF[a.getAttribute("data-h3-match") || ""]; }
    if (!id || !GLYPHS[id]) { return; }
    var s = a.querySelector("svg");
    if (!s || s.getAttribute("data-hom3-glyph") === id) { return; }
    s.innerHTML = GLYPHS[id];
    s.setAttribute("data-hom3-glyph", id);
  }

  function paint() {
    var list;
    try { list = d.querySelectorAll(".h3-navbar a.h3-nav-item, .h3-drawer a[data-h3-match]"); }
    catch (e) { return; }
    for (var i = 0; i < list.length; i++) {
      try { paintLink(list[i]); } catch (e2) { /* one bad link never stops the rest */ }
    }
  }

  /* The overlay builds its bar after a fetch and its menu on a tap; a
   * front end without MutationObserver gets a few timed passes instead. */
  function soon() {
    paint();
    [0, 150, 600, 1500].forEach(function (ms) { setTimeout(paint, ms); });
  }

  /* The launch screen and the screensaver are shown by taking their
   * "hidden" class away (static/app.js); the bar steps aside meanwhile. */
  function covers() {
    var root = d.documentElement, els = [];
    ["launch-overlay", "screensaver"].forEach(function (id) {
      var el = d.getElementById(id);
      if (el) { els.push(el); }
    });
    if (!els.length || !root) { return; }
    function sync() {
      var on = false;
      for (var i = 0; i < els.length; i++) {
        if (!els[i].classList.contains("hidden")) { on = true; }
      }
      root.classList.toggle("h3-cover-on", on);
    }
    sync();
    if (window.MutationObserver) {
      try {
        var mo = new MutationObserver(sync);
        els.forEach(function (el) { mo.observe(el, { attributes: true, attributeFilter: ["class"] }); });
      } catch (e) {}
    } else {
      setInterval(sync, 500);
    }
  }

  function start() {
    try { covers(); } catch (e) { /* the glyphs never depend on this */ }
    paint();
    if (window.MutationObserver && d.body) {
      try { new MutationObserver(paint).observe(d.body, { childList: true }); } catch (e) {}
    }
    ["h3:ready", "h3:capschange", "h3:settingschange"].forEach(function (ev) {
      d.addEventListener(ev, soon);
    });
    d.addEventListener("click", function (e) {
      var t = e.target;
      if (t && t.closest && t.closest(".h3-nav-menu")) { soon(); }
    }, true);
  }

  if (d.readyState === "loading") { d.addEventListener("DOMContentLoaded", start); }
  else { start(); }
})();

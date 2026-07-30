/* HOM3 overlay loader (v5a)
 * Deferred. Builds the full capability profile (user override > /api/caps
 * OS hint > live browser heuristics), maintains the overlay settings store
 * (localStorage, explicit user choices only), and mounts/unmounts additive
 * modules from a static allowlist. No cookies. No cached detection: the
 * /api/caps fetch is no-store and heuristics re-run every load and on
 * capability change events (hotplug, first trusted keydown, override flip).
 * Module contract: window.H3.reg(id, { mount(caps), unmount() }) - additive
 * only, idempotent, never forks templates.
 */
(function () {
  "use strict";
  var d = document, de = d.documentElement;
  var H3 = window.H3 = window.H3 || {};
  var boot = H3.boot || {};

  /* ---------- base path (derived from this script's src; no mount-name
   * assumptions about /static) ---------- */
  var BASE = (function () {
    var s = d.currentScript;
    if (!s) {
      var list = d.getElementsByTagName("script");
      for (var i = list.length - 1; i >= 0; i--) {
        if ((list[i].src || "").indexOf("overlay/loader.js") >= 0) { s = list[i]; break; }
      }
    }
    var src = (s && s.src) || "";
    if (!src) return "/static/overlay/";
    return src.replace(/loader\.js([?#].*)?$/, "");
  })();

  /* ---------- settings store (explicit user choices only) ---------- */
  var ls = null; try { ls = window.localStorage; } catch (e) {}
  function lsGet(k, dflt) {
    try { var v = ls ? ls.getItem(k) : null; return v === null || v === undefined ? dflt : v; }
    catch (e) { return dflt; }
  }
  function lsSet(k, v) {
    try { if (!ls) return; if (v === null || v === undefined) ls.removeItem(k); else ls.setItem(k, String(v)); }
    catch (e) {}
  }
  var S = H3.settings = {
    get kbdMode()   { return lsGet("h3.kbd.mode", "auto"); },        /* auto|on|off */
    get scramble()  { return lsGet("h3.kbd.scramble", "1") === "1"; },
    get haptic()    { return lsGet("h3.kbd.haptic", "1") === "1"; },
    get autocap()   { return lsGet("h3.kbd.autocap", "1") === "1"; },
    get dblspace()  { return lsGet("h3.kbd.dblspace", "1") === "1"; },
    get navMode()   { return lsGet("h3.nav.mode", "auto"); },        /* auto|off */
    get navAutohide(){ return lsGet("h3.nav.autohide", "0") === "1"; },
    get uiScale()   { var n = parseFloat(lsGet("h3.ui.scale", "1")); return isFinite(n) ? Math.min(1.5, Math.max(0.75, n)) : 1; },
    get motion()    { return lsGet("h3.motion", "auto"); },          /* auto|reduce */
    set: function (k, v) {
      lsSet(k, v);
      if (k === "h3.caps.override") {
        caps.override = (v === null || v === undefined || v === "" || v === "auto") ? null : String(v);
        if (caps.override === null) lsSet(k, null);
        capschange();
      }
      applyPrefs(); H3.emit("h3:settingschange", {}); evalMods();
    }
  };

  /* ---------- events ---------- */
  H3.emit = function (name, detail) {
    var ev;
    try { ev = new CustomEvent(name, { detail: detail || {} }); }
    catch (e) { ev = d.createEvent("Event"); ev.initEvent(name, false, false); }
    d.dispatchEvent(ev);
  };

  /* ---------- capability profile ---------- */
  function mq(q) { try { return !!(window.matchMedia && window.matchMedia(q).matches); } catch (e) { return false; } }

  var caps = H3.caps = {
    profile: boot.profile || "desktop",
    override: boot.override || null,
    touch: !!boot.touch, coarse: !!boot.coarse,
    narrow: !!boot.narrow, tiny: !!boot.tiny,
    physkbd: false,          /* inferred per-session; OS hint authoritative on Deck */
    deck: boot.profile === "deck",
    source: "heuristic"
  };

  function recompute() {
    var ov = caps.override;
    var deckUA = (navigator.userAgent || "").indexOf("HOM3Deck") >= 0;
    var touch = (navigator.maxTouchPoints || 0) > 0 || mq("(pointer: coarse)") || mq("(any-pointer: coarse)");
    var narrow = mq("(max-width: 560px)");
    var tiny = mq("(max-width: 400px)");
    var profile = "desktop";
    if (ov === "deck" || ov === "phone" || ov === "desktop") profile = ov;
    else if (deckUA || caps.source === "hom3os-deck") profile = "deck";
    else if (touch && narrow) profile = "phone";
    if (profile === "deck" || profile === "phone") { touch = true; narrow = true; }
    caps.profile = profile;
    caps.deck = profile === "deck";
    caps.touch = touch;
    caps.coarse = mq("(pointer: coarse)") || touch;
    caps.narrow = narrow;
    caps.tiny = tiny;
    paintClasses();
  }

  function paintClasses() {
    var map = {
      "h3-touch": caps.touch, "h3-notouch": !caps.touch,
      "h3-coarse": caps.coarse, "h3-fine": !caps.coarse,
      "h3-narrow": caps.narrow, "h3-tiny": caps.tiny,
      "h3-physkbd": caps.physkbd, "h3-rm": reducedMotion()
    };
    for (var k in map) { de.classList.toggle(k, !!map[k]); }
    ["deck", "phone", "desktop"].forEach(function (p) {
      de.classList.toggle("h3-p-" + p, caps.profile === p);
    });
    de.setAttribute("data-h3-profile", caps.profile);
  }

  function reducedMotion() {
    if (S.motion === "reduce") return true;
    return mq("(prefers-reduced-motion: reduce)");
  }

  function capschange() { recompute(); H3.emit("h3:capschange", { caps: caps }); evalMods(); }

  /* Live listeners: media flips (rotation, window resize across breakpoint,
   * pointer change on dock) and first trusted physical keydown. */
  ["(pointer: coarse)", "(max-width: 560px)", "(max-width: 400px)", "(prefers-reduced-motion: reduce)"]
    .forEach(function (q) {
      try {
        var m = window.matchMedia(q);
        if (m.addEventListener) m.addEventListener("change", capschange);
        else if (m.addListener) m.addListener(capschange);
      } catch (e) {}
    });

  d.addEventListener("keydown", function (e) {
    if (!e.isTrusted) return;                 /* ignore our own synthetics */
    if (e.key === "Unidentified") return;
    if (!caps.physkbd) { caps.physkbd = true; capschange(); }
  }, true);

  /* ---------- OS hint: /api/caps (no-store, short timeout, optional) ---------- */
  function fetchCaps() {
    if (!window.fetch) return;
    var ctl = null, t = null;
    try { ctl = new AbortController(); t = setTimeout(function () { ctl.abort(); }, 600); } catch (e) {}
    var url = new URL("api/caps", location.origin + "/").toString();
    fetch(url, { cache: "no-store", signal: ctl ? ctl.signal : undefined })
      .then(function (r) { if (t) clearTimeout(t); return r.ok ? r.json() : null; })
      .then(function (j) {
        if (!j || j.source === "none") return;
        caps.source = j.deck ? "hom3os-deck" : (j.source || "server");
        if (typeof j.physkbd === "boolean") caps.physkbd = j.physkbd;
        if (typeof j.touch === "boolean" && !caps.override) caps.touch = j.touch;
        capschange();
      })
      .catch(function () { /* absent endpoint is fine; heuristics stand */ });
  }

  /* ---------- preference application (scale, motion) ---------- */
  function applyPrefs() {
    var sc = S.uiScale;
    try {
      if (d.body && ("zoom" in d.body.style)) {
        d.body.style.zoom = sc === 1 ? "" : String(sc);
      } else {
        de.style.setProperty("--h3-scale", String(sc));
      }
    } catch (e) {}
    de.classList.toggle("h3-rm", reducedMotion());
    H3.emit("h3:motionpref", { reduce: reducedMotion() });
  }

  /* ---------- module system ---------- */
  var registry = {};   /* id -> api {mount,unmount} */
  var mounted = {};    /* id -> bool */
  var loading = {};    /* id -> bool */

  var MODS = [
    { id: "viewport", js: "viewport.js",            when: function () { return true; } },
    { id: "forms",    js: "forms.js",               when: function () { return true; } },
    { id: "settings", js: "settings.js",            when: function () { return true; } },
    { id: "coarse",   css: "coarse.css",            when: function (c) { return c.coarse; } },
    { id: "kbd",      js: "kbd/hom3kbd.js", css: "kbd/hom3kbd.css",
      when: function (c) { return S.kbdMode === "on" || (c.touch && S.kbdMode !== "off"); } },
    { id: "nav",      js: "narrownav.js",  css: "narrownav.css",
      when: function (c) { return c.narrow && S.navMode !== "off"; } }
  ];

  function addCSS(mod) {
    var id = "h3css-" + mod.id;
    var el = d.getElementById(id);
    if (el) { el.disabled = false; return; }
    el = d.createElement("link");
    el.id = id; el.rel = "stylesheet"; el.href = BASE + mod.css;
    d.head.appendChild(el);
  }
  function dropCSS(mod) {
    var el = d.getElementById("h3css-" + mod.id);
    if (el) el.disabled = true;
  }
  function addJS(mod) {
    if (loading[mod.id] || registry[mod.id]) return;
    loading[mod.id] = true;
    var el = d.createElement("script");
    el.src = BASE + mod.js; el.defer = true;
    el.onerror = function () { loading[mod.id] = false; };
    d.head.appendChild(el);
  }

  H3.reg = function (id, api) {
    registry[id] = api; loading[id] = false;
    evalOne(findMod(id));
  };
  function findMod(id) { for (var i = 0; i < MODS.length; i++) if (MODS[i].id === id) return MODS[i]; return null; }

  function evalOne(mod) {
    if (!mod) return;
    var want = false;
    try { want = !!mod.when(caps); } catch (e) { want = false; }
    if (want) {
      if (mod.css) addCSS(mod);
      if (mod.js) {
        if (!registry[mod.id]) { addJS(mod); return; }
        if (!mounted[mod.id]) {
          try { registry[mod.id].mount(caps); mounted[mod.id] = true; } catch (e) {}
        }
      }
    } else {
      if (mod.js && registry[mod.id] && mounted[mod.id]) {
        try { registry[mod.id].unmount(); } catch (e) {}
        mounted[mod.id] = false;
      }
      if (mod.css) dropCSS(mod);
    }
  }
  function evalMods() { for (var i = 0; i < MODS.length; i++) evalOne(MODS[i]); }

  H3.base = BASE;
  H3.openSettings = function () { if (registry.settings) { try { registry.settings.open(); } catch (e) {} } };

  /* ---------- go ---------- */
  function start() { recompute(); applyPrefs(); evalMods(); fetchCaps(); H3.emit("h3:ready", {}); }
  if (d.readyState === "loading") { d.addEventListener("DOMContentLoaded", start); }
  else { start(); }
})();

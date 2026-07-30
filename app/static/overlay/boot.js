/* HOM3 overlay boot (v5a)
 * Runs blocking in <head>. Sets capability classes on <html> before first
 * paint so overlay CSS can key off them with no flash.
 * Storage policy (Overwatch ruling): NO cookies, NO cached detection.
 * Detection is re-derived live on every load. The only localStorage writes
 * are explicit user choices (?caps= override, settings sheet).
 */
(function () {
  "use strict";
  var d = document, de = d.documentElement, ls = null;
  try { ls = window.localStorage; } catch (e) { ls = null; }

  function lsGet(k) { try { return ls ? ls.getItem(k) : null; } catch (e) { return null; } }
  function lsSet(k, v) {
    try {
      if (!ls) return;
      if (v === null || v === undefined) { ls.removeItem(k); } else { ls.setItem(k, v); }
    } catch (e) {}
  }

  /* Dev/demo override: ?caps=deck|phone|desktop|auto  (user action -> may persist) */
  var m = /[?&]caps=(deck|phone|desktop|auto)\b/.exec(location.search || "");
  if (m) {
    if (m[1] === "auto") { lsSet("h3.caps.override", null); }
    else { lsSet("h3.caps.override", m[1]); }
  }
  var ov = lsGet("h3.caps.override") || "";

  function mq(q) {
    try { return !!(window.matchMedia && window.matchMedia(q).matches); }
    catch (e) { return false; }
  }

  var ua = navigator.userAgent || "";
  var deckUA = ua.indexOf("HOM3Deck") >= 0;
  var touch = (navigator.maxTouchPoints || 0) > 0 || mq("(pointer: coarse)") || mq("(any-pointer: coarse)");
  var coarse = mq("(pointer: coarse)") || touch;
  var narrow = mq("(max-width: 560px)");
  var tiny = mq("(max-width: 400px)");

  var profile = "desktop";
  if (ov === "deck" || ov === "phone" || ov === "desktop") { profile = ov; }
  else if (deckUA) { profile = "deck"; }
  else if (touch && narrow) { profile = "phone"; }

  /* Forced handheld profiles imply handheld ergonomics (this is what makes
   * ?caps=deck a faithful DSI demo on any bench browser). */
  if (profile === "deck" || profile === "phone") { touch = true; coarse = true; narrow = true; }
  if (profile === "desktop" && ov === "desktop") { narrow = false; }

  var cls = [];
  cls.push(touch ? "h3-touch" : "h3-notouch");
  cls.push(coarse ? "h3-coarse" : "h3-fine");
  if (narrow) cls.push("h3-narrow");
  if (tiny) cls.push("h3-tiny");
  cls.push("h3-p-" + profile);
  de.className += (de.className ? " " : "") + cls.join(" ");
  de.setAttribute("data-h3-profile", profile);
  if (ov) de.setAttribute("data-h3-override", ov);

  /* Small-viewport unit that tracks the visual viewport (dvh stand-in). */
  function setVH() {
    var h = (window.visualViewport && window.visualViewport.height) || window.innerHeight || 0;
    de.style.setProperty("--h3-vh", (h / 100) + "px");
  }
  setVH();
  window.addEventListener("resize", setVH);
  if (window.visualViewport) { window.visualViewport.addEventListener("resize", setVH); }

  window.H3 = window.H3 || {};
  window.H3.boot = {
    profile: profile, override: ov || null, deckUA: deckUA,
    touch: touch, coarse: coarse, narrow: narrow, tiny: tiny
  };
})();

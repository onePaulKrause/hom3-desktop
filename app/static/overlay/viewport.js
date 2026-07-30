/* HOM3 viewport module (v5a)
 * Keeps the focused editable visible when viewport height changes (our own
 * keyboard via --h3-kbd-h, or an OS keyboard on roaming phones via
 * visualViewport), and provides a safe scroll helper.
 */
(function () {
  "use strict";
  var d = document;
  var H3 = window.H3 = window.H3 || {};
  var offFns = [];

  function isEditable(el) {
    if (!el) return false;
    var t = el.tagName;
    if (t === "TEXTAREA") return true;
    if (t === "INPUT") return true;
    return !!el.isContentEditable;
  }

  function keepVisible() {
    var el = d.activeElement;
    if (!isEditable(el)) return;
    try {
      var r = el.getBoundingClientRect();
      var vv = window.visualViewport;
      var vh = (vv && vv.height) || window.innerHeight;
      var kbdH = parseFloat(getComputedStyle(d.documentElement).getPropertyValue("--h3-kbd-h")) || 0;
      var limit = vh - kbdH - 12;
      if (r.bottom > limit || r.top < 0) {
        el.scrollIntoView({ block: "center", behavior: "auto" });
      }
    } catch (e) {}
  }

  H3.keepVisible = keepVisible;

  function on(target, ev, fn, opts) {
    target.addEventListener(ev, fn, opts);
    offFns.push(function () { target.removeEventListener(ev, fn, opts); });
  }

  H3.reg("viewport", {
    mount: function () {
      if (window.visualViewport) {
        on(window.visualViewport, "resize", function () { setTimeout(keepVisible, 60); });
      }
      on(window, "orientationchange", function () { setTimeout(keepVisible, 120); });
      on(d, "h3:kbdopen", function () { setTimeout(keepVisible, 80); });
    },
    unmount: function () {
      while (offFns.length) { try { offFns.pop()(); } catch (e) {} }
    }
  });
})();

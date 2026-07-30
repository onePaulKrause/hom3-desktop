/* HOM3 forms sweep (v5a)
 * Runtime enhancement, no template edits. Adds inputmode/enterkeyhint where
 * absent (never overrides explicit attrs), hardens secret-looking fields
 * (autocomplete/spellcheck/autocorrect/autocapitalize off + data-h3-secure),
 * and wires opt-in copy buttons for elements marked data-h3-copy with a 30s
 * clipboard overwrite. Re-runs after HTMX swaps and DOM mutations.
 */
(function () {
  "use strict";
  var d = document;
  var H3 = window.H3 = window.H3 || {};
  var mo = null, offFns = [];

  var RE_EMAIL = /(^|[-_])(email|e-mail)([-_]|$)/i;
  var RE_TEL = /(^|[-_])(tel|phone|mobile)([-_]|$)/i;
  var RE_URL = /(^|[-_])(url|link|website|site)([-_]|$)/i;
  var RE_SEARCH = /(^|[-_])(search|query|q)([-_]|$)/i;
  var RE_NUM = /(^|[-_])(amount|price|qty|quantity|count|num|number|port)([-_]|$)/i;
  /* Tier 1: true secrets -> full hardening + data-h3-secure (previews off,
   * scrambled PIN eligible, autocomplete off - the sovereign default).
   * Tier 2: sensitive-but-not-secret (addresses, generic key names) ->
   * spellcheck/autocorrect/autocapitalize off only; autofill preserved. */
  var RE_SECRET = /(pass(word|phrase)?|pin\b|secret|seed|mnemonic|private[-_ ]?key|api[-_]?key|token)/i;
  var RE_SENSITIVE = /(\bkey\b|addr(ess)?|wallet|fingerprint|pubkey)/i;

  function hint(el) {
    return ((el.name || "") + " " + (el.id || "") + " " + (el.getAttribute("placeholder") || "")).toLowerCase();
  }
  function setIfAbsent(el, attr, val) {
    if (!el.hasAttribute(attr)) el.setAttribute(attr, val);
  }

  function sweepInput(el) {
    if (el.__h3swept) return;
    if (el.closest && el.closest('[data-h3-sweep="off"]')) return;
    el.__h3swept = true;
    var type = (el.type || "text").toLowerCase();
    var h = hint(el);

    if (el.tagName === "INPUT") {
      if (type === "text" || type === "search") {
        if (RE_EMAIL.test(h)) { setIfAbsent(el, "inputmode", "email"); setIfAbsent(el, "autocapitalize", "off"); }
        else if (RE_TEL.test(h)) { setIfAbsent(el, "inputmode", "tel"); }
        else if (RE_URL.test(h)) { setIfAbsent(el, "inputmode", "url"); setIfAbsent(el, "autocapitalize", "off"); }
        else if (RE_NUM.test(h)) { setIfAbsent(el, "inputmode", "decimal"); }
        if (RE_SEARCH.test(h) || type === "search") { setIfAbsent(el, "enterkeyhint", "search"); }
      }
      if (type === "email" || type === "url") { setIfAbsent(el, "autocapitalize", "off"); setIfAbsent(el, "autocorrect", "off"); }
    }

    var secret = type === "password" || RE_SECRET.test(h);
    if (secret) {
      setIfAbsent(el, "autocomplete", "off");
      setIfAbsent(el, "autocorrect", "off");
      setIfAbsent(el, "autocapitalize", "off");
      setIfAbsent(el, "spellcheck", "false");
      el.setAttribute("data-h3-secure", "1");
    } else if (RE_SENSITIVE.test(h)) {
      setIfAbsent(el, "autocorrect", "off");
      setIfAbsent(el, "autocapitalize", "off");
      setIfAbsent(el, "spellcheck", "false");
    }
  }

  function sweep(root) {
    var els = (root || d).querySelectorAll("input, textarea");
    for (var i = 0; i < els.length; i++) sweepInput(els[i]);
    copyButtons(root || d);
  }

  /* ---------- copy buttons (opt-in via data-h3-copy) ---------- */
  var toastEl = null, toastT = null, clobberT = null;
  function toast(msg) {
    if (!toastEl) { toastEl = d.createElement("div"); toastEl.className = "h3-toast"; d.body.appendChild(toastEl); }
    toastEl.textContent = msg;
    toastEl.classList.add("h3-show");
    clearTimeout(toastT);
    toastT = setTimeout(function () { toastEl.classList.remove("h3-show"); }, 1600);
  }
  H3.toast = toast;

  function copyText(txt) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(txt);
    }
    return new Promise(function (res, rej) {
      try {
        var ta = d.createElement("textarea");
        ta.value = txt; ta.style.position = "fixed"; ta.style.opacity = "0";
        d.body.appendChild(ta); ta.select();
        var ok = d.execCommand && d.execCommand("copy");
        d.body.removeChild(ta);
        ok ? res() : rej(new Error("copy failed"));
      } catch (e) { rej(e); }
    });
  }

  function scheduleClobber() {
    clearTimeout(clobberT);
    clobberT = setTimeout(function () {
      /* Best effort: requires focus + permission; no-ops gracefully in WPE
       * until bench-verified. Sensitive material should not sit on a shared
       * clipboard. */
      if (!d.hasFocus || !d.hasFocus()) return;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(" ").catch(function () {});
      }
    }, 30000);
  }

  function copyButtons(root) {
    var els = root.querySelectorAll ? root.querySelectorAll("[data-h3-copy]") : [];
    for (var i = 0; i < els.length; i++) {
      (function (el) {
        if (el.__h3copy) return;
        el.__h3copy = true;
        var btn = d.createElement("button");
        btn.type = "button"; btn.className = "h3-copybtn"; btn.textContent = "Copy";
        btn.addEventListener("click", function () {
          var sel = el.getAttribute("data-h3-copy");
          var src = sel ? d.querySelector(sel) : el;
          var txt = src ? ("value" in src && src.value ? src.value : src.textContent) : "";
          txt = (txt || "").trim();
          if (!txt) { toast("Nothing to copy"); return; }
          copyText(txt).then(function () {
            toast("Copied. Clipboard clears in 30s.");
            scheduleClobber();
          }).catch(function () { toast("Copy unavailable here"); });
        });
        el.insertAdjacentElement("afterend", btn);
      })(els[i]);
    }
  }

  /* ---------- lifecycle ---------- */
  var pend = null;
  function queueSweep() {
    if (pend) return;
    pend = setTimeout(function () { pend = null; sweep(d); }, 120);
  }

  H3.reg("forms", {
    mount: function () {
      sweep(d);
      var onSwap = function (e) { sweep(e && e.target ? e.target : d); };
      d.addEventListener("htmx:afterSwap", onSwap);
      d.addEventListener("htmx:afterSettle", onSwap);
      offFns.push(function () {
        d.removeEventListener("htmx:afterSwap", onSwap);
        d.removeEventListener("htmx:afterSettle", onSwap);
      });
      try {
        mo = new MutationObserver(queueSweep);
        mo.observe(d.body, { childList: true, subtree: true });
      } catch (e) {}
    },
    unmount: function () {
      if (mo) { try { mo.disconnect(); } catch (e) {} mo = null; }
      while (offFns.length) { try { offFns.pop()(); } catch (e) {} }
    }
  });
})();

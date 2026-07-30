/* HOM3 touch keyboard - hom3kbd (v5a)
 *
 * Security invariants (unchanged, permanent): no shadow buffer (operates
 * directly on the field, keeps zero copy of typed text), no dictionary,
 * no prediction, no logging, no network. Secure mode (passwords/secrets):
 * key previews suppressed, long-press alts disabled, autocap and
 * double-space disabled, optional scrambled PIN grid.
 *
 * Injection: native value setter + synthetic keydown/input/keyup triple so
 * HTMX triggers (input, change, keyup[key=='Enter']) and validation fire.
 * Synthetic events are isTrusted:false by spec - never filter on that in
 * app JS.
 *
 * v5a over v4i (audit + depth pass):
 *  - FIX: hold-repeat no longer double-fires on release
 *  - FIX: keyboard height var now clears after the slide-down transition
 *  - Slide-to-select: drag across keys retargets; slide up off the board
 *    cancels the press
 *  - Long-press alternates (top row -> digits, home/bottom rows -> common
 *    symbols); disabled in secure mode
 *  - Auto-capitalize sentences (honors autocapitalize attr; setting)
 *  - Double-space inserts ". " (setting; text contexts only)
 *  - Grip bar swipe-down dismisses
 *  - Re-measures on resize/orientation while open
 *  - inputmode="none" and data-h3-kbd="off" fully suppress
 *  - data-h3-layout + H3.kbd.registerLayout(id, fn) extension hook
 *  - H3.kbd.insert(text) public API
 *  - ARIA labels on all action keys
 */
(function () {
  "use strict";
  var d = document, de = d.documentElement;
  var H3 = window.H3 = window.H3 || {};
  var S = H3.settings;

  var root = null, wrap = null, barEl = null, barCtx = null, keysBox = null, prevEl = null;
  var current = null;          /* focused editable */
  var layoutId = "alpha";      /* alpha | sym1 | sym2 | num | pin | custom id */
  var fieldMode = "text";      /* text | email | url | search | numeric | tel | decimal | pin */
  var secure = false;
  var shift = 0;               /* 0 none, 1 one-shot, 2 caps lock */
  var autoShifted = false;
  var lastShiftTap = 0;
  var lastSpaceAt = 0;
  var pointers = {};           /* pointerId -> {key, alt, cancel} */
  var repT = null, repOwner = null, repFired = false;
  var altT = null;
  var hideT = null;
  var offFns = [];
  var pinDigits = null;
  var CUSTOM = {};             /* registered layouts: id -> rowsFn */

  /* ---------------- alternates (long-press) ---------------- */
  var ALT = {
    q: "1", w: "2", e: "3", r: "4", t: "5", y: "6", u: "7", i: "8", o: "9", p: "0",
    a: "@", s: "#", d: "$", f: "_", g: "&", h: "-", j: "+", k: "(", l: ")",
    z: "*", x: "\"", c: "'", v: "/", b: "\\", n: "!", m: "?",
    ",": ";", ".": ":"
  };

  /* ---------------- layouts ---------------- */
  function L_alpha() {
    var comma = { k: "," };
    if (fieldMode === "email") comma = { k: "@" };
    if (fieldMode === "url") comma = { k: "/" };
    return [
      [k("q"), k("w"), k("e"), k("r"), k("t"), k("y"), k("u"), k("i"), k("o"), k("p")],
      [sp(), k("a"), k("s"), k("d"), k("f"), k("g"), k("h"), k("j"), k("k"), k("l"), sp()],
      [a("shift", "\u21E7", 1.5, false, "Shift"), k("z"), k("x"), k("c"), k("v"), k("b"), k("n"), k("m"), a("bksp", "\u232B", 1.5, false, "Backspace")],
      [a("sym", "?123", 1.5, false, "Symbols"), comma, a("space", "", 4, false, "Space"), k("."), a("enter", enterLabel(), 2, true, "Enter")]
    ];
  }
  function L_sym1() {
    return [
      [k("1"), k("2"), k("3"), k("4"), k("5"), k("6"), k("7"), k("8"), k("9"), k("0")],
      [k("@"), k("#"), k("$"), k("_"), k("&"), k("-"), k("+"), k("("), k(")"), k("/")],
      [a("sym2", "=\\<", 1.5, false, "More symbols"), k("*"), k("\""), k("'"), k(":"), k(";"), k("!"), k("?"), a("bksp", "\u232B", 1.5, false, "Backspace")],
      [a("alpha", "ABC", 1.5, false, "Letters"), a("left", "\u2190", 1, false, "Move cursor left"), a("space", "", 3, false, "Space"), a("right", "\u2192", 1, false, "Move cursor right"), a("enter", enterLabel(), 2, true, "Enter")]
    ];
  }
  function L_sym2() {
    return [
      [k("~"), k("`"), k("|"), k("{"), k("}"), k("["), k("]")],
      [k("<"), k(">"), k("^"), k("="), k("\\"), k("%")],
      [a("sym", "?123", 1.5, false, "Symbols"), k(":"), k(";"), k("!"), k("?"), a("bksp", "\u232B", 1.5, false, "Backspace")],
      [a("alpha", "ABC", 1.5, false, "Letters"), a("left", "\u2190", 1, false, "Move cursor left"), a("space", "", 3, false, "Space"), a("right", "\u2192", 1, false, "Move cursor right"), a("enter", enterLabel(), 2, true, "Enter")]
    ];
  }
  function L_num() {
    var extra = "-";
    if (fieldMode === "decimal") extra = ".";
    if (fieldMode === "tel") extra = "+";
    return [
      [k("1"), k("2"), k("3")],
      [k("4"), k("5"), k("6")],
      [k("7"), k("8"), k("9")],
      [k(extra), k("0"), a("bksp", "\u232B", 1, false, "Backspace")],
      [a("alpha", "ABC", 1, false, "Letters"), a("space", "", 1, false, "Space"), a("enter", enterLabel(), 1, true, "Enter")]
    ];
  }
  function L_pin() {
    if (!pinDigits) {
      pinDigits = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"];
      if (S && S.scramble) shuffle(pinDigits);
    }
    var p = pinDigits;
    return [
      [k(p[0]), k(p[1]), k(p[2])],
      [k(p[3]), k(p[4]), k(p[5])],
      [k(p[6]), k(p[7]), k(p[8])],
      [a("hide", "\u25BE", 1, false, "Hide keyboard"), k(p[9]), a("bksp", "\u232B", 1, false, "Backspace")],
      [a("enter", enterLabel(), 1, true, "Enter")]
    ];
  }
  function k(ch) { return { k: ch }; }
  function a(act, label, w, primary, aria) { return { a: act, label: label, w: w || 1, primary: !!primary, aria: aria || "" }; }
  function sp() { return { sp: true }; }
  function shuffle(arr) {
    for (var i = arr.length - 1; i > 0; i--) {
      var j = Math.floor(Math.random() * (i + 1));
      var t = arr[i]; arr[i] = arr[j]; arr[j] = t;
    }
  }
  function enterLabel() {
    var hint = current ? (current.getAttribute("enterkeyhint") || "") : "";
    switch (hint.toLowerCase()) {
      case "go": return "Go";
      case "send": return "Send";
      case "search": return "Search";
      case "done": return "Done";
      case "next": return "Next";
      case "previous": return "Prev";
      default:
        return (current && (current.tagName === "TEXTAREA" || current.isContentEditable)) ? "\u23CE" : "Enter";
    }
  }

  /* ---------------- field classification ---------------- */
  function editable(el) {
    if (!el || el.disabled || el.readOnly) return false;
    if (!el.getAttribute) return false;
    if (el.getAttribute("data-h3-kbd") === "off") return false;
    if ((el.getAttribute("inputmode") || "").toLowerCase() === "none") return false;
    var t = el.tagName;
    if (t === "TEXTAREA") return true;
    if (t === "INPUT") {
      var ty = (el.type || "text").toLowerCase();
      return ["text", "search", "url", "tel", "email", "password", "number"].indexOf(ty) >= 0;
    }
    return !!el.isContentEditable;
  }
  function classify(el) {
    var ty = el.tagName === "INPUT" ? (el.type || "text").toLowerCase() : "";
    var im = (el.getAttribute("inputmode") || "").toLowerCase();
    secure = ty === "password" || el.hasAttribute("data-h3-secure");
    fieldMode = "text";
    if (ty === "email" || im === "email") fieldMode = "email";
    else if (ty === "url" || im === "url") fieldMode = "url";
    else if (ty === "search" || im === "search") fieldMode = "search";
    else if (ty === "tel" || im === "tel") fieldMode = "tel";
    else if (im === "decimal") fieldMode = "decimal";
    else if (ty === "number" || im === "numeric") fieldMode = "numeric";

    var forced = el.getAttribute("data-h3-layout");
    if (forced) {
      if (forced === "pin") { fieldMode = "pin"; return "pin"; }
      if (forced === "num") return "num";
      if (forced === "alpha") return "alpha";
      if (CUSTOM[forced]) return forced;
    }
    var pinish = el.hasAttribute("data-h3-pin") ||
      (secure && (fieldMode === "numeric" || fieldMode === "tel" || fieldMode === "decimal"));
    if (pinish) { fieldMode = "pin"; return "pin"; }
    if (fieldMode === "numeric" || fieldMode === "tel" || fieldMode === "decimal") return "num";
    return "alpha";
  }
  function policyShow() {
    if (!S) return false;
    var m = S.kbdMode;
    if (m === "off") return false;
    if (m === "on") return true;
    return !!(H3.caps && H3.caps.touch && !H3.caps.physkbd);
  }
  function autocapAllowed() {
    if (!current || secure) return false;
    if (!S || !S.autocap) return false;
    if (["email", "url", "search", "numeric", "tel", "decimal", "pin"].indexOf(fieldMode) >= 0) return false;
    var ac = (current.getAttribute("autocapitalize") || "").toLowerCase();
    if (ac === "off" || ac === "none" || ac === "characters" || ac === "words") return false;
    return true; /* default and "sentences" */
  }

  /* ---------------- injection core ---------------- */
  function setNativeValue(el, val) {
    var proto = (el.tagName === "TEXTAREA") ? window.HTMLTextAreaElement.prototype
                                            : window.HTMLInputElement.prototype;
    var desc = null;
    try { desc = Object.getOwnPropertyDescriptor(proto, "value"); } catch (e) {}
    if (desc && desc.set) { desc.set.call(el, val); } else { el.value = val; }
  }
  function fireKey(el, type, key, code) {
    try {
      el.dispatchEvent(new KeyboardEvent(type, {
        key: key, code: code || "", bubbles: true, cancelable: true
      }));
    } catch (e) {}
  }
  function fireInput(el, data, inputType) {
    try {
      el.dispatchEvent(new InputEvent("input", {
        data: data, inputType: inputType || "insertText", bubbles: true, cancelable: false
      }));
    } catch (e) {
      try {
        var ev = d.createEvent("Event"); ev.initEvent("input", true, false); el.dispatchEvent(ev);
      } catch (e2) {}
    }
  }
  function supportsSel(el) {
    try { return el.selectionStart !== null && el.selectionStart !== undefined; }
    catch (e) { return false; }
  }
  function isCE(el) { return !!(el && el.isContentEditable); }

  function ceInsert(el, txt) {
    try {
      el.focus();
      var sel = window.getSelection();
      if (!sel.rangeCount || !el.contains(sel.anchorNode)) {
        var r0 = d.createRange(); r0.selectNodeContents(el); r0.collapse(false);
        sel.removeAllRanges(); sel.addRange(r0);
      }
      var range = sel.getRangeAt(0);
      range.deleteContents();
      var tn = d.createTextNode(txt);
      range.insertNode(tn);
      range.setStartAfter(tn); range.collapse(true);
      sel.removeAllRanges(); sel.addRange(range);
    } catch (e) {}
  }
  function ceBackspace(el) {
    try {
      var sel = window.getSelection();
      if (!sel.rangeCount || !el.contains(sel.anchorNode)) return;
      var range = sel.getRangeAt(0);
      if (range.collapsed) {
        try { sel.modify("extend", "backward", "character"); range = sel.getRangeAt(0); } catch (e) {}
      }
      range.deleteContents();
    } catch (e) {}
  }
  function prevChars(el, n) {
    try {
      if (isCE(el)) {
        var sel = window.getSelection();
        if (!sel.rangeCount) return "";
        var node = sel.anchorNode;
        if (node && node.nodeType === 3) {
          var off = sel.anchorOffset;
          return node.textContent.slice(Math.max(0, off - n), off);
        }
        return "";
      }
      if (!supportsSel(el)) { var v0 = el.value || ""; return v0.slice(-n); }
      var v = el.value || "";
      var s2 = el.selectionStart == null ? v.length : el.selectionStart;
      return v.slice(Math.max(0, s2 - n), s2);
    } catch (e) { return ""; }
  }

  function typeChar(el, ch) {
    fireKey(el, "keydown", ch, "");
    if (isCE(el)) {
      ceInsert(el, ch);
    } else if (!supportsSel(el)) {
      if (el.type === "number" && !/^[0-9.\-+eE]$/.test(ch)) { fireKey(el, "keyup", ch, ""); return; }
      setNativeValue(el, (el.value || "") + ch);
    } else {
      var v = el.value || "";
      var s = el.selectionStart == null ? v.length : el.selectionStart;
      var e = el.selectionEnd == null ? s : el.selectionEnd;
      setNativeValue(el, v.slice(0, s) + ch + v.slice(e));
      try { el.selectionStart = el.selectionEnd = s + ch.length; } catch (err) {}
    }
    fireInput(el, ch, "insertText");
    fireKey(el, "keyup", ch, "");
  }
  function backspace(el) {
    fireKey(el, "keydown", "Backspace", "Backspace");
    if (isCE(el)) {
      ceBackspace(el);
    } else if (!supportsSel(el)) {
      var v0 = el.value || "";
      if (v0) setNativeValue(el, v0.slice(0, -1));
    } else {
      var v = el.value || "";
      var s = el.selectionStart, e = el.selectionEnd;
      if (s === e) { if (s > 0) { setNativeValue(el, v.slice(0, s - 1) + v.slice(e)); s = s - 1; } }
      else { setNativeValue(el, v.slice(0, s) + v.slice(e)); }
      try { el.selectionStart = el.selectionEnd = s; } catch (err) {}
    }
    fireInput(el, null, "deleteContentBackward");
    fireKey(el, "keyup", "Backspace", "Backspace");
  }
  function moveCaret(el, dir) {
    if (isCE(el)) {
      try { window.getSelection().modify("move", dir < 0 ? "backward" : "forward", "character"); } catch (e) {}
      return;
    }
    if (!supportsSel(el)) return;
    var name = dir < 0 ? "ArrowLeft" : "ArrowRight";
    fireKey(el, "keydown", name, name);
    var p = (dir < 0 ? el.selectionStart : el.selectionEnd) + dir;
    if (p < 0) p = 0;
    var len = (el.value || "").length;
    if (p > len) p = len;
    try { el.selectionStart = el.selectionEnd = p; } catch (e) {}
    fireKey(el, "keyup", name, name);
  }
  function pressEnter(el) {
    var hint = (el.getAttribute("enterkeyhint") || "").toLowerCase();
    var mode = el.getAttribute("data-h3-enter") || "";
    var multiline = el.tagName === "TEXTAREA" || isCE(el);
    var wantsSubmit = mode === "submit" ||
      (mode !== "newline" && (!multiline || ["send", "go", "search", "done"].indexOf(hint) >= 0));
    fireKey(el, "keydown", "Enter", "Enter");
    if (wantsSubmit) {
      var f = el.form || (el.closest ? el.closest("form") : null);
      if (f) {
        try { f.requestSubmit ? f.requestSubmit() : f.submit(); } catch (e) {}
      }
    } else if (isCE(el)) {
      try {
        if (!d.execCommand || !d.execCommand("insertLineBreak")) ceInsert(el, "\n");
      } catch (e) { ceInsert(el, "\n"); }
      fireInput(el, null, "insertLineBreak");
    } else {
      var v = el.value || "";
      var s = el.selectionStart == null ? v.length : el.selectionStart;
      var e2 = el.selectionEnd == null ? s : el.selectionEnd;
      setNativeValue(el, v.slice(0, s) + "\n" + v.slice(e2));
      try { el.selectionStart = el.selectionEnd = s + 1; } catch (err) {}
      fireInput(el, null, "insertLineBreak");
    }
    fireKey(el, "keyup", "Enter", "Enter");
    maybeAutoShift();
  }

  /* ---------------- auto-capitalize ---------------- */
  function maybeAutoShift() {
    if (!autocapAllowed()) return;
    if (!isAlphaLayout()) return;
    if (shift === 2) return;
    var back = prevChars(current, 3);
    var should = back === "" || /[.!?]\s+$/.test(back) || /\n\s*$/.test(back);
    if (should && shift === 0) { shift = 1; autoShifted = true; renderShiftOnly(); }
    else if (!should && shift === 1 && autoShifted) { shift = 0; autoShifted = false; renderShiftOnly(); }
  }
  function isAlphaLayout() { return layoutId === "alpha"; }

  /* ---------------- rendering ---------------- */
  function build() {
    if (root) return;
    root = d.createElement("div");
    root.className = "h3k-root";
    root.setAttribute("role", "group");
    root.setAttribute("aria-label", "On-screen keyboard");
    wrap = d.createElement("div");
    wrap.className = "h3k-wrap";
    barEl = d.createElement("div");
    barEl.className = "h3k-bar";
    var hideB = d.createElement("button");
    hideB.type = "button"; hideB.textContent = "\u25BE";
    hideB.setAttribute("aria-label", "Hide keyboard");
    hideB.setAttribute("data-a", "hide");
    barCtx = d.createElement("span");
    barCtx.textContent = "HOM3";
    var gearB = d.createElement("button");
    gearB.type = "button"; gearB.textContent = "\u2699";
    gearB.setAttribute("aria-label", "Input settings");
    gearB.setAttribute("data-a", "gear");
    hideB.addEventListener("click", function () { hide(); });
    gearB.addEventListener("click", function () { if (H3.openSettings) H3.openSettings(); });
    barEl.appendChild(hideB); barEl.appendChild(barCtx); barEl.appendChild(gearB);
    keysBox = d.createElement("div");
    wrap.appendChild(barEl); wrap.appendChild(keysBox);
    root.appendChild(wrap);
    d.body.appendChild(root);

    root.addEventListener("pointerdown", onDown, { passive: false });
    root.addEventListener("pointermove", onMove, { passive: false });
    root.addEventListener("pointerup", onUp, { passive: false });
    root.addEventListener("pointercancel", onUp, { passive: false });
    root.addEventListener("mousedown", function (e) { e.preventDefault(); }, { passive: false });
    root.addEventListener("contextmenu", function (e) { e.preventDefault(); });

    /* grip swipe-down dismiss */
    var gy = null;
    barEl.addEventListener("pointerdown", function (e) { gy = e.clientY; }, { passive: true });
    barEl.addEventListener("pointermove", function (e) {
      if (gy !== null && e.clientY - gy > 36) { gy = null; hide(); }
    }, { passive: true });
    barEl.addEventListener("pointerup", function () { gy = null; }, { passive: true });
  }

  function rowsFor() {
    if (CUSTOM[layoutId]) { try { return CUSTOM[layoutId]({ k: k, a: a, sp: sp, fieldMode: fieldMode, shift: shift }); } catch (e) { return L_alpha(); } }
    if (layoutId === "pin") return L_pin();
    if (layoutId === "num") return L_num();
    if (layoutId === "sym1") return L_sym1();
    if (layoutId === "sym2") return L_sym2();
    return L_alpha();
  }

  function render() {
    if (!keysBox) return;
    var rows = rowsFor();
    keysBox.textContent = "";
    for (var r = 0; r < rows.length; r++) {
      var rowEl = d.createElement("div");
      rowEl.className = "h3k-row";
      for (var i = 0; i < rows[r].length; i++) {
        var def = rows[r][i];
        if (def.sp) {
          var spEl = d.createElement("span");
          spEl.className = "h3k-sp";
          rowEl.appendChild(spEl);
          continue;
        }
        var b = d.createElement("button");
        b.type = "button";
        b.className = "h3k-key";
        b.tabIndex = -1;
        if (def.w && def.w !== 1) b.style.flexGrow = String(def.w);
        if (def.k !== undefined) {
          b.setAttribute("data-k", def.k);
          b.textContent = displayChar(def.k);
          if (!secure && ALT[def.k]) b.setAttribute("data-alt", ALT[def.k]);
        } else {
          b.className += " h3k-act";
          if (def.primary) b.className += " h3k-primary";
          b.setAttribute("data-a", def.a);
          b.textContent = def.label || def.a;
          if (def.aria) b.setAttribute("aria-label", def.aria);
          if (def.a === "shift") {
            b.classList.toggle("h3k-s1", shift === 1);
            b.classList.toggle("h3k-s2", shift === 2);
          }
        }
        rowEl.appendChild(b);
      }
      keysBox.appendChild(rowEl);
    }
    root.classList.toggle("h3k-secure", secure);
    barCtx.textContent = secure ? "secure input" : (fieldMode === "text" ? "HOM3" : fieldMode);
    measure();
  }
  function renderShiftOnly() {
    if (!keysBox) return;
    var keys = keysBox.querySelectorAll(".h3k-key[data-k]");
    for (var i = 0; i < keys.length; i++) {
      var ch = keys[i].getAttribute("data-k");
      if (/^[a-z]$/.test(ch)) keys[i].textContent = displayChar(ch);
    }
    var sb = keysBox.querySelector('[data-a="shift"]');
    if (sb) {
      sb.classList.toggle("h3k-s1", shift === 1);
      sb.classList.toggle("h3k-s2", shift === 2);
    }
  }
  function displayChar(ch) {
    if (shift > 0 && /^[a-z]$/.test(ch)) return ch.toUpperCase();
    return ch;
  }
  function measure() {
    if (!root || !root.classList.contains("h3k-open")) return;
    var h = root.getBoundingClientRect().height || 0;
    de.style.setProperty("--h3-kbd-h", Math.ceil(h) + "px");
  }

  /* ---------------- pointer handling ---------------- */
  function keyFromPoint(x, y) {
    var el = d.elementFromPoint(x, y);
    var t = el && el.closest ? el.closest(".h3k-key") : null;
    if (t) return t;
    var row = el && el.closest ? el.closest(".h3k-row") : null;
    if (!row) return null;
    var best = null, bd = 1e9;
    var ks = row.querySelectorAll(".h3k-key");
    for (var i = 0; i < ks.length; i++) {
      var r = ks[i].getBoundingClientRect();
      var cx = r.left + r.width / 2;
      var dx = Math.abs(cx - x);
      if (dx < bd) { bd = dx; best = ks[i]; }
    }
    return best;
  }
  function clearAlt() { if (altT) { clearTimeout(altT); altT = null; } }
  function armAlt(entry) {
    clearAlt();
    if (secure) return;
    var ch = entry.key.getAttribute("data-k");
    if (!ch || !ALT[ch]) return;
    altT = setTimeout(function () {
      entry.alt = true;
      showPrev(entry.key, ALT[ch], true);
    }, 480);
  }

  function onDown(e) {
    if (e.target && e.target.closest && e.target.closest(".h3k-bar")) return;
    e.preventDefault();
    var key = keyFromPoint(e.clientX, e.clientY);
    if (!key) return;
    try { if (e.pointerId != null && root.setPointerCapture) root.setPointerCapture(e.pointerId); } catch (err) {}
    var entry = { key: key, alt: false, cancel: false };
    pointers[e.pointerId] = entry;
    key.classList.add("h3k-down");
    haptic();
    var act = key.getAttribute("data-a");
    var ch = key.getAttribute("data-k");
    if (ch !== null && !secure) showPrev(key, displayChar(ch), false);
    armAlt(entry);
    if (act === "bksp" || act === "left" || act === "right" || act === "space") {
      startRepeat(act, e.pointerId);
    }
  }
  function onMove(e) {
    var entry = pointers[e.pointerId];
    if (!entry || entry.cancel) return;
    var rb = root.getBoundingClientRect();
    if (e.clientY < rb.top - 24) {
      /* slide away upward: cancel this press */
      entry.cancel = true;
      entry.key.classList.remove("h3k-down");
      clearAlt(); stopRepeat(e.pointerId); hidePrev();
      return;
    }
    var over = keyFromPoint(e.clientX, e.clientY);
    if (over && over !== entry.key) {
      entry.key.classList.remove("h3k-down");
      entry.key = over;
      entry.alt = false;
      over.classList.add("h3k-down");
      clearAlt(); stopRepeat(e.pointerId);
      var ch = over.getAttribute("data-k");
      if (ch !== null && !secure) { showPrev(over, displayChar(ch), false); armAlt(entry); }
      else hidePrev();
      var act = over.getAttribute("data-a");
      if (act === "bksp" || act === "left" || act === "right" || act === "space") startRepeat(act, e.pointerId);
    }
  }
  function onUp(e) {
    var entry = pointers[e.pointerId];
    delete pointers[e.pointerId];
    clearAlt();
    var repeated = (repOwner === e.pointerId) && repFired;
    stopRepeat(e.pointerId);
    hidePrev();
    if (!entry) return;
    entry.key.classList.remove("h3k-down");
    if (entry.cancel) return;
    if (repeated) return;               /* FIX: hold-repeat already emitted */
    commit(entry.key, entry.alt);
  }

  function commit(key, useAlt) {
    if (!current || !d.contains(current)) { hide(); return; }
    var ch = key.getAttribute("data-k");
    var act = key.getAttribute("data-a");
    if (ch !== null && ch !== undefined && act === null) {
      var out = ch;
      if (useAlt && ALT[ch]) out = ALT[ch];
      else if (shift > 0 && /^[a-z]$/.test(ch)) out = ch.toUpperCase();
      typeChar(current, out);
      if (shift === 1 && !useAlt) { shift = 0; autoShifted = false; renderShiftOnly(); }
      if (/[.!?]$/.test(out)) maybeAutoShift();
      return;
    }
    switch (act) {
      case "shift": {
        var now = Date.now();
        if (now - lastShiftTap < 350) { shift = 2; }
        else { shift = shift === 0 ? 1 : 0; }
        autoShifted = false;
        lastShiftTap = now;
        renderShiftOnly();
        break;
      }
      case "bksp":
        backspace(current);
        maybeAutoShift();
        break;
      case "space": {
        var now2 = Date.now();
        var dbl = S && S.dblspace && !secure &&
          ["text", "search"].indexOf(fieldMode) >= 0 &&
          (now2 - lastSpaceAt) < 420 &&
          /[A-Za-z0-9)\]"']\s$/.test(prevChars(current, 2));
        if (dbl) {
          backspace(current);
          typeChar(current, ".");
          typeChar(current, " ");
          lastSpaceAt = 0;
        } else {
          typeChar(current, " ");
          lastSpaceAt = now2;
        }
        maybeAutoShift();
        break;
      }
      case "enter": pressEnter(current); break;
      case "left": moveCaret(current, -1); break;
      case "right": moveCaret(current, 1); break;
      case "sym": layoutId = "sym1"; render(); break;
      case "sym2": layoutId = "sym2"; render(); break;
      case "alpha": layoutId = "alpha"; render(); maybeAutoShift(); break;
      case "hide": hide(); break;
      case "gear": if (H3.openSettings) H3.openSettings(); break;
    }
  }

  /* repeat for bksp / arrows / space (owner-tracked; commit suppressed) */
  function startRepeat(act, pid) {
    stopRepeat();
    repOwner = pid; repFired = false;
    var n = 0;
    function fire() {
      if (!current) { stopRepeat(); return; }
      n++; repFired = true;
      if (act === "bksp") backspace(current);
      else if (act === "space") typeChar(current, " ");
      else moveCaret(current, act === "left" ? -1 : 1);
    }
    repT = setTimeout(function tick() {
      fire();
      repT = setTimeout(tick, n > 12 ? 45 : 90);
    }, 420);
  }
  function stopRepeat(pid) {
    if (pid !== undefined && repOwner !== null && pid !== repOwner) return;
    if (repT) { clearTimeout(repT); repT = null; }
    repOwner = null;
  }

  function showPrev(key, txt, isAlt) {
    if (!prevEl) { prevEl = d.createElement("div"); prevEl.className = "h3k-prev"; d.body.appendChild(prevEl); }
    var r = key.getBoundingClientRect();
    prevEl.textContent = txt;
    prevEl.classList.toggle("h3k-prev-alt", !!isAlt);
    prevEl.style.left = (r.left + r.width / 2) + "px";
    prevEl.style.top = (r.top - 6) + "px";
    prevEl.style.display = "flex";
  }
  function hidePrev() { if (prevEl) prevEl.style.display = "none"; }
  function haptic() {
    if (S && S.haptic && navigator.vibrate) { try { navigator.vibrate(8); } catch (e) {} }
  }

  /* ---------------- show / hide ---------------- */
  function show(el) {
    build();
    if (hideT) { clearTimeout(hideT); hideT = null; }
    current = el;
    pinDigits = null;
    layoutId = classify(el);
    if (layoutId !== "pin" && layoutId !== "num" && !CUSTOM[layoutId]) layoutId = "alpha";
    shift = 0; autoShifted = false; lastSpaceAt = 0;
    render();
    root.classList.add("h3k-open");
    de.classList.add("h3-kbd-open");
    measure();
    maybeAutoShift();
    H3.emit && H3.emit("h3:kbdopen", {});
  }
  function hide() {
    if (!root || !root.classList.contains("h3k-open")) return;
    root.classList.remove("h3k-open");
    de.classList.remove("h3-kbd-open");
    current = null;
    stopRepeat(); clearAlt(); hidePrev();
    /* keep --h3-kbd-h through the slide so content does not jump early */
    if (hideT) clearTimeout(hideT);
    var zero = function () { de.style.setProperty("--h3-kbd-h", "0px"); hideT = null; };
    if (de.classList.contains("h3-rm")) zero();
    else hideT = setTimeout(zero, 200);
    H3.emit && H3.emit("h3:kbdclose", {});
  }

  function onFocusIn(e) {
    var el = e.target;
    if (!editable(el)) return;
    var force = el.getAttribute("data-h3-kbd") === "on";
    if (!force && !policyShow()) return;
    show(el);
  }
  function onFocusOut() {
    setTimeout(function () {
      if (!root || !root.classList.contains("h3k-open")) return;
      var a2 = d.activeElement;
      if (a2 && (root.contains(a2) || (editable(a2) && a2 !== current && policyShow()))) {
        if (editable(a2) && a2 !== current) show(a2);
        return;
      }
      if (a2 === current) return;
      hide();
    }, 120);
  }
  function onSwap() { if (current && !d.contains(current)) hide(); }
  function onCaps() {
    if (root && root.classList.contains("h3k-open") && !policyShow()) {
      var force = current && current.getAttribute && current.getAttribute("data-h3-kbd") === "on";
      if (!force) hide();
    }
  }
  function onKeyEsc(e) { if (e.key === "Escape" && e.isTrusted) hide(); }
  function onResize() { measure(); }

  /* ---------------- PIN pad modal API (lock overlay consumes this) ------
   * H3.kbd.pinpad({title, min, max, scramble}) -> Promise<string>
   * The buffer lives only in this closure and is wiped on settle. */
  function pinpad(opts) {
    opts = opts || {};
    var min = opts.min || 4, max = opts.max || 8;
    var scramble = opts.scramble !== undefined ? !!opts.scramble : (S ? S.scramble : true);
    return new Promise(function (resolve, reject) {
      var buf = "";
      var back = d.createElement("div");
      back.className = "h3-sheet-backdrop h3-show";
      var box = d.createElement("div");
      box.className = "h3k-pinbox";
      box.setAttribute("role", "dialog");
      box.setAttribute("aria-label", opts.title || "Enter PIN");
      var h = d.createElement("h3");
      h.textContent = opts.title || "Enter PIN";
      var dots = d.createElement("div"); dots.className = "h3k-dots";
      var grid = d.createElement("div"); grid.className = "h3k-pingrid";
      var digits = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"];
      if (scramble) shuffle(digits);
      var okB, cancelB;
      function paintDots() {
        dots.textContent = "";
        for (var i = 0; i < Math.max(buf.length, min); i++) {
          var dot = d.createElement("span");
          dot.className = "h3k-dot" + (i < buf.length ? " h3k-on" : "");
          dots.appendChild(dot);
        }
        okB.disabled = buf.length < min;
        okB.style.opacity = okB.disabled ? "0.5" : "1";
      }
      function add(dg) { if (buf.length < max) { buf += dg; paintDots(); haptic(); } }
      function del() { buf = buf.slice(0, -1); paintDots(); }
      function mkKey(label, fn, act) {
        var b = d.createElement("button");
        b.type = "button"; b.className = "h3k-key" + (act ? " h3k-act" : "");
        b.textContent = label;
        b.addEventListener("pointerdown", function (e) { e.preventDefault(); });
        b.addEventListener("click", fn);
        return b;
      }
      okB = mkKey("OK", function () {
        var v = buf; buf = ""; cleanup(); resolve(v);
      });
      okB.classList.add("h3k-primary");
      cancelB = mkKey("Cancel", function () {
        buf = ""; cleanup(); reject(new Error("cancelled"));
      }, true);
      for (var i = 0; i < 9; i++) {
        (function (dg) { grid.appendChild(mkKey(dg, function () { add(dg); })); })(digits[i]);
      }
      var spacer = d.createElement("span");
      grid.appendChild(spacer);
      grid.appendChild(mkKey(digits[9], function () { add(digits[9]); }));
      grid.appendChild(mkKey("\u232B", del, true));
      var rowB = d.createElement("div"); rowB.className = "h3k-pinrow";
      rowB.appendChild(cancelB); rowB.appendChild(okB);
      box.appendChild(h); box.appendChild(dots); box.appendChild(grid); box.appendChild(rowB);
      d.body.appendChild(back); d.body.appendChild(box);
      paintDots();
      function cleanup() {
        try { d.body.removeChild(back); } catch (e) {}
        try { d.body.removeChild(box); } catch (e) {}
      }
      back.addEventListener("click", function () {
        buf = ""; cleanup(); reject(new Error("dismissed"));
      });
    });
  }

  /* ---------------- public API + module registration ---------------- */
  H3.kbd = {
    show: function (el) { if (el && editable(el)) show(el); },
    hide: hide,
    insert: function (text) {
      if (!current || typeof text !== "string") return;
      for (var i = 0; i < text.length; i++) typeChar(current, text.charAt(i));
    },
    pinpad: pinpad,
    relayout: render,
    registerLayout: function (id, rowsFn) {
      if (typeof id === "string" && typeof rowsFn === "function") CUSTOM[id] = rowsFn;
    }
  };

  function on(t, ev, fn, opts) { t.addEventListener(ev, fn, opts); offFns.push(function () { t.removeEventListener(ev, fn, opts); }); }

  H3.reg("kbd", {
    mount: function () {
      build();
      on(d, "focusin", onFocusIn);
      on(d, "focusout", onFocusOut);
      on(d, "htmx:afterSwap", onSwap);
      on(d, "h3:capschange", onCaps);
      on(d, "h3:settingschange", onCaps);
      on(d, "keydown", onKeyEsc);
      on(window, "resize", onResize);
      on(window, "orientationchange", onResize);
      var ae = d.activeElement;
      if (ae && editable(ae) && policyShow()) show(ae);
    },
    unmount: function () {
      hide();
      if (hideT) { clearTimeout(hideT); hideT = null; }
      de.style.setProperty("--h3-kbd-h", "0px");
      while (offFns.length) { try { offFns.pop()(); } catch (e) {} }
      if (root && root.parentNode) root.parentNode.removeChild(root);
      if (prevEl && prevEl.parentNode) prevEl.parentNode.removeChild(prevEl);
      root = null; prevEl = null;
    }
  });
})();

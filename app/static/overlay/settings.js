/* HOM3 overlay settings (v5a)
 * "Input & display" panel. Renders as a bottom sheet from anywhere
 * (keyboard gear key, nav drawer) and, if the app's settings template ever
 * adds <div id="h3-overlay-settings"></div>, the same card renders inline
 * there - no template fork required, mount point optional.
 * All values are explicit user choices stored in localStorage.
 */
(function () {
  "use strict";
  var d = document;
  var H3 = window.H3 = window.H3 || {};
  var S = H3.settings;
  var sheet = null, back = null, inlineHost = null;

  function seg(opts, cur, onPick) {
    var box = d.createElement("div");
    box.className = "h3-seg";
    opts.forEach(function (o) {
      var b = d.createElement("button");
      b.type = "button";
      b.textContent = o.label;
      if (o.v === cur) b.className = "h3-on";
      b.addEventListener("click", function () {
        var sib = box.querySelectorAll("button");
        for (var i = 0; i < sib.length; i++) sib[i].className = "";
        b.className = "h3-on";
        onPick(o.v);
      });
      box.appendChild(b);
    });
    return box;
  }
  function sw(on, onFlip) {
    var el = d.createElement("div");
    el.className = "h3-switch" + (on ? " h3-on" : "");
    el.setAttribute("role", "switch");
    el.setAttribute("aria-checked", on ? "true" : "false");
    el.tabIndex = 0;
    function flip() {
      var now = !el.classList.contains("h3-on");
      el.classList.toggle("h3-on", now);
      el.setAttribute("aria-checked", now ? "true" : "false");
      onFlip(now);
    }
    el.addEventListener("click", flip);
    el.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); flip(); } });
    return el;
  }
  function row(host, label, control, hint) {
    var r = d.createElement("div");
    r.className = "h3-row";
    var left = d.createElement("div");
    var lab = d.createElement("label");
    lab.textContent = label;
    left.appendChild(lab);
    if (hint) {
      var h = d.createElement("div");
      h.className = "h3-hint";
      h.textContent = hint;
      left.appendChild(h);
    }
    r.appendChild(left);
    r.appendChild(control);
    host.appendChild(r);
    return r;
  }

  function renderPanel(host) {
    host.textContent = "";
    var title = d.createElement("h2");
    title.textContent = "Input & display";
    host.appendChild(title);

    row(host, "Touch keyboard",
      seg([{ v: "auto", label: "Auto" }, { v: "on", label: "On" }, { v: "off", label: "Off" }],
        S.kbdMode, function (v) { S.set("h3.kbd.mode", v); }),
      "Auto shows it on touch screens without a physical keyboard");

    row(host, "Scrambled PIN pad",
      sw(S.scramble, function (v) { S.set("h3.kbd.scramble", v ? "1" : "0"); }),
      "Randomizes digit order for unlock and secret fields");

    row(host, "Key haptics",
      sw(S.haptic, function (v) { S.set("h3.kbd.haptic", v ? "1" : "0"); }));

    row(host, "Auto-capitalize sentences",
      sw(S.autocap, function (v) { S.set("h3.kbd.autocap", v ? "1" : "0"); }));

    row(host, "Double-space period",
      sw(S.dblspace, function (v) { S.set("h3.kbd.dblspace", v ? "1" : "0"); }),
      "Two quick spaces insert \". \"");

    row(host, "Bottom bar",
      seg([{ v: "auto", label: "Auto" }, { v: "off", label: "Off" }],
        S.navMode, function (v) { S.set("h3.nav.mode", v); }),
      "Shown on narrow screens");

    row(host, "Auto-hide bar on scroll",
      sw(S.navAutohide, function (v) { S.set("h3.nav.autohide", v ? "1" : "0"); }));

    var scaleWrap = d.createElement("div");
    var range = d.createElement("input");
    range.type = "range"; range.min = "0.75"; range.max = "1.5"; range.step = "0.05";
    range.value = String(S.uiScale);
    range.className = "h3-range";
    range.setAttribute("data-h3-kbd", "off");
    var val = d.createElement("span");
    val.className = "h3-hint";
    val.style.marginLeft = "8px";
    val.textContent = Math.round(S.uiScale * 100) + "%";
    range.addEventListener("input", function () {
      val.textContent = Math.round(parseFloat(range.value) * 100) + "%";
    });
    range.addEventListener("change", function () { S.set("h3.ui.scale", range.value); });
    scaleWrap.appendChild(range); scaleWrap.appendChild(val);
    row(host, "Interface scale", scaleWrap, "0.75x to 1.5x, for docked screens and TVs");

    row(host, "Motion",
      seg([{ v: "auto", label: "System" }, { v: "reduce", label: "Reduce" }],
        S.motion, function (v) { S.set("h3.motion", v); }));

    row(host, "Profile",
      seg([{ v: "auto", label: "Auto" }, { v: "deck", label: "Deck" }, { v: "phone", label: "Phone" }, { v: "desktop", label: "Desktop" }],
        (H3.caps && H3.caps.override) || "auto",
        function (v) { S.set("h3.caps.override", v === "auto" ? null : v); paintDebug(); }),
      "Override capability detection (same as ?caps=)");

    var dbg = d.createElement("div");
    dbg.className = "h3-hint";
    dbg.style.paddingTop = "10px";
    dbg.setAttribute("data-h3-dbg", "1");
    host.appendChild(dbg);
    paintDebug();

    var reset = d.createElement("button");
    reset.type = "button";
    reset.className = "h3-copybtn";
    reset.style.marginTop = "10px";
    reset.textContent = "Reset overlay settings";
    reset.addEventListener("click", function () {
      ["h3.kbd.mode", "h3.kbd.scramble", "h3.kbd.haptic", "h3.kbd.autocap",
       "h3.kbd.dblspace", "h3.nav.mode",
       "h3.nav.autohide", "h3.ui.scale", "h3.motion", "h3.caps.override"]
        .forEach(function (k) { S.set(k, null); });
      renderPanel(host);
      if (H3.toast) H3.toast("Overlay settings reset");
    });
    host.appendChild(reset);
  }

  function paintDebug() {
    var els = d.querySelectorAll("[data-h3-dbg]");
    var c = H3.caps || {};
    var txt = "caps: profile=" + c.profile + " touch=" + !!c.touch +
      " physkbd=" + !!c.physkbd + " narrow=" + !!c.narrow + " source=" + (c.source || "?");
    for (var i = 0; i < els.length; i++) els[i].textContent = txt;
  }

  function open() {
    close();
    back = d.createElement("div");
    back.className = "h3-sheet-backdrop";
    sheet = d.createElement("div");
    sheet.className = "h3-sheet";
    sheet.setAttribute("role", "dialog");
    sheet.setAttribute("aria-label", "Input and display settings");
    renderPanel(sheet);
    d.body.appendChild(back);
    d.body.appendChild(sheet);
    requestAnimationFrame(function () {
      back.classList.add("h3-show");
      sheet.classList.add("h3-show");
    });
    back.addEventListener("click", close);
    d.addEventListener("keydown", escClose);
  }
  function escClose(e) { if (e.key === "Escape") close(); }
  function close() {
    d.removeEventListener("keydown", escClose);
    if (back && back.parentNode) back.parentNode.removeChild(back);
    if (sheet && sheet.parentNode) sheet.parentNode.removeChild(sheet);
    back = null; sheet = null;
  }

  function mountInline() {
    inlineHost = d.getElementById("h3-overlay-settings");
    if (inlineHost) renderPanel(inlineHost);
  }

  H3.reg("settings", {
    open: open,
    mount: function () {
      mountInline();
      d.addEventListener("htmx:afterSettle", mountInline);
      d.addEventListener("h3:capschange", paintDebug);
    },
    unmount: function () {
      close();
      d.removeEventListener("htmx:afterSettle", mountInline);
      d.removeEventListener("h3:capschange", paintDebug);
    }
  });
})();

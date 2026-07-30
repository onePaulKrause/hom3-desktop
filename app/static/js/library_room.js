/* HOM3 v3x -- library room: expand/contract with persistence + gentle
   pointer parallax. Vanilla JS, no deps. Reduced-motion and coarse
   pointers get a still room. ASCII-only. */
(function () {
  "use strict";

  /* The artifact search rides primary at the top of the viewport,
     sticky over the books. If the page already has search controls
     near the top of the content, they are adopted into the toolbar
     (their handlers move with them); otherwise a live client-side
     filter over the artifact cards is provided. */
  function buildToolbar(room) {
    var inner = room.querySelector(".lr-viewport-inner");
    if (!inner || inner.querySelector(".lr-toolbar")) return;
    var bar = document.createElement("div");
    bar.className = "lr-toolbar";

    var adopted = [];
    var candidates = inner.querySelectorAll(
      'input[type="search"], input[placeholder*="search" i], ' +
      'input[name*="search" i], input[id*="search" i]');
    for (var i = 0; i < candidates.length; i++) {
      var c = candidates[i];
      if (c.getBoundingClientRect ? true : true) {
        adopted.push(c);
        break;   /* first top search control is the primary */
      }
    }
    if (adopted.length) {
      adopted[0].classList.add("lr-search-input");
      bar.appendChild(adopted[0]);
    } else {
      var input = document.createElement("input");
      input.type = "search";
      input.className = "lr-search-input";
      input.placeholder = "search artifacts";
      input.setAttribute("aria-label", "Search artifacts");
      bar.appendChild(input);
      wireFilter(inner, input);
    }
    inner.insertBefore(bar, inner.firstChild);
  }

  function cardContainer(inner) {
    /* the artifact list = the element with the most children */
    var best = null, n = 0;
    var walk = inner.querySelectorAll("*");
    for (var i = 0; i < walk.length; i++) {
      var k = walk[i].childElementCount;
      if (k > n && k >= 6) { n = k; best = walk[i]; }
    }
    return best;
  }

  function wireFilter(inner, input) {
    var t = null;
    input.addEventListener("input", function () {
      clearTimeout(t);
      t = setTimeout(function () {
        var box = cardContainer(inner);
        if (!box) return;
        var q = input.value.trim().toLowerCase();
        for (var i = 0; i < box.children.length; i++) {
          var el = box.children[i];
          var hit = !q ||
            (el.textContent || "").toLowerCase().indexOf(q) >= 0;
          el.style.display = hit ? "" : "none";
        }
      }, 120);
    });
  }

  /* corner-grab resize: drag any bracket to a custom size; the size
     persists per browser and survives EXPAND round-trips. */
  function wireResize(room) {
    var vp = room.querySelector(".lr-viewport");
    if (!vp) return;
    var VK = "hom3_library_vp";
    function clampWH(w, h) {
      var r = room.getBoundingClientRect();
      return [Math.min(Math.max(w, 320), r.width - 40),
              Math.min(Math.max(h, 240), r.height - 36)];
    }
    function apply(w, h) {
      var c = clampWH(w, h);
      vp.style.width = c[0] + "px";
      vp.style.height = c[1] + "px";
      vp.style.maxWidth = "none";
      vp.style.maxHeight = "none";
    }
    try {
      var sv = JSON.parse(localStorage.getItem(VK) || "null");
      if (sv && sv.w && sv.h && !room.classList.contains("expanded"))
        apply(sv.w, sv.h);
    } catch (e) {}
    var st = null;
    function save() {
      try {
        var r = vp.getBoundingClientRect();
        localStorage.setItem(VK, JSON.stringify(
          { w: Math.round(r.width), h: Math.round(r.height) }));
      } catch (e) {}
    }
    Array.prototype.forEach.call(
      room.querySelectorAll(".lr-rz"), function (hd) {
      hd.addEventListener("pointerdown", function (e) {
        if (room.classList.contains("expanded")) return;
        var r = vp.getBoundingClientRect();
        st = { x: e.clientX, y: e.clientY, w: r.width, h: r.height,
               sx: (hd.classList.contains("tr") ||
                    hd.classList.contains("br")) ? 1 : -1,
               sy: (hd.classList.contains("bl") ||
                    hd.classList.contains("br")) ? 1 : -1 };
        vp.classList.add("lr-resizing");
        try { hd.setPointerCapture(e.pointerId); } catch (er) {}
        e.preventDefault();
      });
    });
    /* track on window so the drag survives leaving the 18px bracket */
    window.addEventListener("pointermove", function (e) {
      if (!st) return;
      apply(st.w + (e.clientX - st.x) * st.sx,
            st.h + (e.clientY - st.y) * st.sy);
      e.preventDefault();
    });
    function up() {
      if (!st) return;
      st = null;
      vp.classList.remove("lr-resizing");
      save();
    }
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
    var toggle = room.querySelector(".lr-toggle");
    var stash = null;
    if (toggle) toggle.addEventListener("click", function () {
      if (room.classList.contains("expanded")) {
        stash = { w: vp.style.width, h: vp.style.height };
        vp.style.width = ""; vp.style.height = "";
      } else if (stash && stash.w) {
        vp.style.width = stash.w; vp.style.height = stash.h;
      }
    });
  }

  var room = document.getElementById("library-room");
  if (!room) return;
  var KEY = "hom3_library_expanded";

  try {
    if (window.localStorage && localStorage.getItem(KEY) === "1")
      room.classList.add("expanded");
  } catch (e) { /* storage unavailable: session-only state */ }

  buildToolbar(room);
  wireResize(room);

  var toggle = room.querySelector(".lr-toggle");
  function label() {
    if (!toggle) return;
    var ex = room.classList.contains("expanded");
    toggle.textContent = ex ? "ROOM" : "EXPAND";
    toggle.setAttribute("aria-pressed", ex ? "true" : "false");
  }
  if (toggle) toggle.addEventListener("click", function () {
    room.classList.toggle("expanded");
    try {
      if (window.localStorage)
        localStorage.setItem(KEY,
          room.classList.contains("expanded") ? "1" : "0");
    } catch (e) { /* ignore */ }
    label();
  });
  label();

  var still =
    (window.matchMedia &&
      (matchMedia("(prefers-reduced-motion: reduce)").matches ||
       matchMedia("(pointer: coarse)").matches));
  if (still) return;
  var raf = null;
  room.addEventListener("pointermove", function (e) {
    if (raf) return;
    raf = requestAnimationFrame(function () {
      raf = null;
      var r = room.getBoundingClientRect();
      var px = ((e.clientX - r.left) / r.width - 0.5) * 2;
      var py = ((e.clientY - r.top) / r.height - 0.5) * 2;
      room.style.setProperty("--px", px.toFixed(3));
      room.style.setProperty("--py", py.toFixed(3));
    });
  });
  room.addEventListener("pointerleave", function () {
    room.style.setProperty("--px", 0);
    room.style.setProperty("--py", 0);
  });
})();

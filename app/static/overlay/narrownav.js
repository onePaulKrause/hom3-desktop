/* HOM3 narrow navigation (v5a)
 * Items come from static/overlay/nav.json (deterministic manifest, the
 * operator edit point) - no live DOM harvesting of the v4h sidebar, so
 * markup changes cannot silently break navigation. Active state follows
 * location.pathname, updated on htmx:afterSettle and popstate.
 */
(function () {
  "use strict";
  var d = document, de = d.documentElement;
  var H3 = window.H3 = window.H3 || {};
  var S = H3.settings;
  var bar = null, scrollEl = null, wrapEl = null, drawer = null, back = null;
  var items = [], extra = [];
  var offFns = [];
  var lastY = 0, hideTick = false;

  var ICONS = {
    menu: "<path d='M4 7h16M4 12h16M4 17h16'/>",
    home: "<path d='M4 11l8-7 8 7'/><path d='M6 10v10h12V10'/>",
    helm: "<circle cx='12' cy='12' r='7'/><circle cx='12' cy='12' r='2.4'/>" +
          "<path d='M12 3v4M12 17v4M3 12h4M17 12h4M6.2 6.2l2.6 2.6M17.8 6.2l-2.6 2.6M6.2 17.8l2.6-2.6M17.8 17.8l-2.6-2.6'/>",
    comms: "<path d='M4 5h16v11H9l-5 4V5z'/>",
    studio: "<path d='M4 20l4-1L19 8l-3-3L5 16l-1 4z'/><path d='M13 7l3 3'/>",
    agents: "<circle cx='9' cy='8' r='3'/><path d='M3.5 19c0-3 2.4-5 5.5-5s5.5 2 5.5 5'/>" +
            "<circle cx='17' cy='9' r='2.4'/><path d='M15.8 14.6c2.6.4 4.7 2.2 4.7 4.4'/>",
    library: "<path d='M5 19.5V6a2 2 0 0 1 2-2h12v14H7a2 2 0 0 0-2 2z'/><path d='M5 19.5A2.5 2.5 0 0 0 7.5 22H19'/>",
    gear: "<circle cx='12' cy='12' r='3.4'/>" +
          "<path d='M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5 5l2.1 2.1M16.9 16.9L19 19M19 5l-2.1 2.1M7.1 16.9L5 19'/>"
  };
  function svg(name) {
    return "<svg viewBox='0 0 24 24' aria-hidden='true'>" + (ICONS[name] || ICONS.home) + "</svg>";
  }

  function loadManifest() {
    return fetch(H3.base + "nav.json", { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        if (j && j.items && j.items.length) {
          items = j.items;
          extra = j.drawer_extra || [];
        } else { fallback(); }
      })
      .catch(fallback);
  }
  function fallback() {
    items = [{ id: "home", label: "Home", href: "/", match: "/", icon: "home" }];
    extra = [];
  }

  function build() {
    bar = d.createElement("nav");
    bar.className = "h3-navbar";
    bar.setAttribute("role", "navigation");
    bar.setAttribute("aria-label", "HOM3 navigation");

    var menuB = d.createElement("button");
    menuB.type = "button";
    menuB.className = "h3-nav-menu";
    menuB.setAttribute("aria-label", "Menu");
    menuB.innerHTML = svg("menu");
    menuB.addEventListener("click", openDrawer);

    wrapEl = d.createElement("div");
    wrapEl.className = "h3-nav-scrollwrap";
    scrollEl = d.createElement("div");
    scrollEl.className = "h3-nav-scroll";
    items.forEach(function (it) {
      var a = d.createElement("a");
      a.className = "h3-nav-item";
      a.href = it.href;
      a.setAttribute("data-h3-match", it.match || it.href);
      a.setAttribute("data-h3-id", it.id || it.label);
      a.innerHTML = svg(it.icon) + "<span>" + esc(it.label) + "</span>";
      scrollEl.appendChild(a);
    });
    var fl = d.createElement("span"); fl.className = "h3-nav-fade h3-l";
    var fr = d.createElement("span"); fr.className = "h3-nav-fade h3-r";
    wrapEl.appendChild(scrollEl); wrapEl.appendChild(fl); wrapEl.appendChild(fr);

    bar.appendChild(menuB);
    bar.appendChild(wrapEl);
    d.body.appendChild(bar);

    de.style.setProperty("--h3-nav-h", "56px");
    de.classList.add("h3-nav-on");

    scrollEl.addEventListener("scroll", paintFades, { passive: true });
    /* drag-to-swipe for narrow desktop windows (mouse), with click
     * suppression so a drag release on a link does not navigate */
    var dragX = null, dragMoved = 0, dragPid = null;
    scrollEl.addEventListener("pointerdown", function (e) {
      if (e.pointerType === "mouse") {
        dragX = e.clientX; dragMoved = 0; dragPid = e.pointerId;
        try { scrollEl.setPointerCapture(e.pointerId); } catch (err) {}
      }
    });
    scrollEl.addEventListener("pointermove", function (e) {
      if (dragX !== null && e.pointerId === dragPid) {
        var dx = e.clientX - dragX;
        dragMoved += Math.abs(dx);
        scrollEl.scrollLeft -= dx;
        dragX = e.clientX;
      }
    });
    ["pointerup", "pointercancel"].forEach(function (ev) {
      scrollEl.addEventListener(ev, function (e) {
        if (e.pointerId === dragPid) { dragX = null; dragPid = null; }
      });
    });
    scrollEl.addEventListener("click", function (e) {
      if (dragMoved > 8) { e.preventDefault(); e.stopPropagation(); dragMoved = 0; }
    }, true);

    paintFades();
    setActive();
  }
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c];
    });
  }

  function paintFades() {
    if (!scrollEl || !wrapEl) return;
    var max = scrollEl.scrollWidth - scrollEl.clientWidth;
    wrapEl.classList.toggle("h3-more-l", scrollEl.scrollLeft > 6);
    wrapEl.classList.toggle("h3-more-r", scrollEl.scrollLeft < max - 6);
  }

  function setActive() {
    if (!bar) return;
    var path = location.pathname || "/";
    var links = bar.querySelectorAll(".h3-nav-item");
    var bestEl = null, bestLen = -1;
    for (var i = 0; i < links.length; i++) {
      links[i].classList.remove("h3-on");
      var m = links[i].getAttribute("data-h3-match") || "/";
      var mm2 = m.length > 1 && m.charAt(m.length - 1) === "/" ? m.slice(0, -1) : m;
      var hit = (mm2 === "/")
        ? (path === "/")
        : (path === mm2 || path.indexOf(mm2 + "/") === 0 || path.indexOf(mm2 + "?") === 0);
      if (hit && m.length > bestLen) { bestLen = m.length; bestEl = links[i]; }
    }
    if (bestEl) {
      bestEl.classList.add("h3-on");
      try { bestEl.scrollIntoView({ inline: "nearest", block: "nearest" }); } catch (e) {}
    }
    if (drawer) {
      var dl = drawer.querySelectorAll("a[data-h3-match]");
      for (var j = 0; j < dl.length; j++) {
        var mm = dl[j].getAttribute("data-h3-match");
        dl[j].classList.toggle("h3-on", mm !== "/" ? path.indexOf(mm) === 0 : path === "/");
      }
    }
    paintFades();
  }

  /* ---------------- drawer ---------------- */
  function openDrawer() {
    closeDrawer();
    back = d.createElement("div");
    back.className = "h3-sheet-backdrop";
    drawer = d.createElement("div");
    drawer.className = "h3-sheet h3-drawer";
    drawer.setAttribute("role", "dialog");
    drawer.setAttribute("aria-label", "Navigation");
    var all = items.concat(extra);
    all.forEach(function (it) {
      var a = d.createElement("a");
      a.href = it.href;
      a.setAttribute("data-h3-match", it.match || it.href);
      a.innerHTML = svg(it.icon) + "<span>" + esc(it.label) + "</span>";
      a.addEventListener("click", closeDrawer);
      drawer.appendChild(a);
    });
    var st = d.createElement("a");
    st.href = "#";
    st.innerHTML = svg("gear") + "<span>Input &amp; display</span>";
    st.addEventListener("click", function (e) {
      e.preventDefault();
      closeDrawer();
      if (H3.openSettings) H3.openSettings();
    });
    drawer.appendChild(st);
    var foot = d.createElement("div");
    foot.className = "h3-drawer-foot";
    foot.textContent = "HOM3 " + (de.getAttribute("data-h3-profile") || "");
    drawer.appendChild(foot);
    d.body.appendChild(back);
    d.body.appendChild(drawer);
    requestAnimationFrame(function () {
      back.classList.add("h3-show");
      drawer.classList.add("h3-show");
    });
    back.addEventListener("click", closeDrawer);
    d.addEventListener("keydown", escDrawer);
    setActive();
  }
  function escDrawer(e) { if (e.key === "Escape") closeDrawer(); }
  function closeDrawer() {
    d.removeEventListener("keydown", escDrawer);
    if (back && back.parentNode) back.parentNode.removeChild(back);
    if (drawer && drawer.parentNode) drawer.parentNode.removeChild(drawer);
    back = null; drawer = null;
  }

  /* ---------------- autohide (opt-in setting) ---------------- */
  function onScroll() {
    if (!S || !S.navAutohide || !bar) return;
    if (hideTick) return;
    hideTick = true;
    requestAnimationFrame(function () {
      hideTick = false;
      var y = window.scrollY || 0;
      var dy = y - lastY;
      lastY = y;
      if (dy > 10 && y > 40) bar.classList.add("h3-nav-hidden");
      else if (dy < -6) bar.classList.remove("h3-nav-hidden");
    });
  }

  function on(t, ev, fn, opts) { t.addEventListener(ev, fn, opts); offFns.push(function () { t.removeEventListener(ev, fn, opts); }); }

  /* ---------------- public API: badges + refresh ---------------- */
  function setBadge(id, val) {
    if (!bar) return;
    var a2 = bar.querySelector('.h3-nav-item[data-h3-id="' + id + '"]');
    if (!a2) return;
    var b = a2.querySelector(".h3-nav-badge");
    if (val === null || val === undefined || val === 0 || val === false) {
      if (b) b.parentNode.removeChild(b);
      return;
    }
    if (!b) {
      b = d.createElement("span");
      b.className = "h3-nav-badge";
      a2.appendChild(b);
    }
    if (val === true) { b.textContent = ""; b.classList.add("h3-dot"); }
    else {
      b.classList.remove("h3-dot");
      var num = parseInt(val, 10);
      b.textContent = isFinite(num) ? (num > 99 ? "99+" : String(num)) : String(val);
    }
  }
  H3.nav = { setBadge: setBadge, setActive: setActive, refresh: function () {
    if (!bar) return;
    var old = bar; bar = null;
    if (old.parentNode) old.parentNode.removeChild(old);
    loadManifest().then(build);
  } };

  H3.reg("nav", {
    mount: function () {
      loadManifest().then(function () {
        if (bar) return;
        build();
        on(d, "htmx:afterSettle", setActive);
        on(d, "htmx:pushedIntoHistory", setActive);
        on(d, "htmx:replacedInHistory", setActive);
        on(window, "popstate", setActive);
        on(window, "scroll", onScroll, { passive: true });
        on(window, "resize", paintFades);
      });
    },
    unmount: function () {
      closeDrawer();
      while (offFns.length) { try { offFns.pop()(); } catch (e) {} }
      if (bar && bar.parentNode) bar.parentNode.removeChild(bar);
      bar = null; scrollEl = null; wrapEl = null;
      de.classList.remove("h3-nav-on");
      de.style.setProperty("--h3-nav-h", "0px");
    }
  });
})();

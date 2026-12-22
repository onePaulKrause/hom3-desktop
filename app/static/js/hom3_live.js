/* HOM3 live sections: the page's own refresh for the parts marked hx-get or
   hx-post. It reads the marks the pages already carry:
     hx-trigger  "load", "every Ns", or a click (the default)
     hx-target   a selector (default: the marked element itself)
     hx-swap     innerHTML (default), outerHTML or none
   and sends the events the pages listen for (htmx:beforeSwap, htmx:afterSwap,
   htmx:afterSettle). window.htmx.trigger(el, "load") refreshes a section;
   window.htmx.process(el) reads the marks under el. Nothing is fetched from
   another host: this file takes the place of a script the pages used to load
   from one. */
(function (w, d) {
  "use strict";
  var KEY = "_h3live";

  function fire(el, name, detail) {
    var ev = new CustomEvent(name, { bubbles: true, cancelable: true, detail: detail });
    return (el && el.isConnected ? el : d.body).dispatchEvent(ev);
  }

  // a script that arrives inside a section runs, as it did before
  function runScripts(root) {
    var list = root.tagName === "SCRIPT" ? [root] : root.querySelectorAll("script");
    Array.prototype.forEach.call(list, function (old) {
      var t = (old.getAttribute("type") || "").toLowerCase();
      if (t && t !== "text/javascript" && t !== "application/javascript" && t !== "module") return;
      var s = d.createElement("script");
      Array.prototype.forEach.call(old.attributes, function (a) { s.setAttribute(a.name, a.value); });
      s.text = old.text;
      if (old.parentNode) old.parentNode.replaceChild(s, old);
    });
  }

  function targetOf(el) {
    var sel = el.getAttribute("hx-target");
    if (!sel || sel === "this") return el;
    try { return d.querySelector(sel); } catch (e) { return null; }
  }

  function swap(el, html, xhr) {
    var tgt = targetOf(el);
    if (!tgt) return;
    var how = (el.getAttribute("hx-swap") || "innerHTML").split(/\s+/)[0];
    var detail = { elt: el, target: tgt, xhr: xhr, serverResponse: html, shouldSwap: true };
    if (!fire(tgt, "htmx:beforeSwap", detail) || !detail.shouldSwap) return;
    var fresh = [];
    if (how === "outerHTML") {
      var parent = tgt.parentNode;
      if (!parent) return;
      var box = d.createElement("template");
      box.innerHTML = html;
      fresh = Array.prototype.slice.call(box.content.childNodes);
      parent.insertBefore(box.content, tgt);
      parent.removeChild(tgt);
    } else if (how !== "none") {
      tgt.innerHTML = html;
      fresh = [tgt];
    }
    fresh = fresh.filter(function (n) { return n.nodeType === 1; });
    fresh.forEach(function (n) { runScripts(n); process(n); });
    var where = tgt.isConnected ? tgt : (fresh[0] || d.body);
    fire(where, "htmx:afterSwap", detail);
    fire(where, "htmx:afterSettle", detail);
  }

  function request(el) {
    var st = el[KEY];
    if (!st || st.busy) return;
    var post = el.hasAttribute("hx-post");
    var url = el.getAttribute(post ? "hx-post" : "hx-get");
    if (!url) return;
    st.busy = true;
    var x = new XMLHttpRequest();
    x.open(post ? "POST" : "GET", url, true);
    x.setRequestHeader("HX-Request", "true");
    var body = null;
    if (post) {
      x.setRequestHeader("Content-Type", "application/x-www-form-urlencoded");
      body = (el.name && el.value != null) ? encodeURIComponent(el.name) + "=" + encodeURIComponent(el.value) : "";
    }
    x.onload = function () {
      st.busy = false;
      if (x.status >= 200 && x.status < 300 && x.status !== 204) swap(el, x.responseText, x);
      else fire(el, "htmx:responseError", { elt: el, xhr: x });
    };
    x.onerror = x.onabort = x.ontimeout = function () {
      st.busy = false;
      fire(el, "htmx:sendError", { elt: el, xhr: x });
    };
    x.send(body);
  }

  function wire(el) {
    if (el[KEY]) return;
    var st = el[KEY] = { busy: false, timer: null };
    var spec = el.getAttribute("hx-trigger");
    var parts = spec ? spec.split(",") : ["click"];
    parts.forEach(function (p) {
      p = p.trim();
      var m = /^every\s+(\d+(?:\.\d+)?)(ms|s|m)?$/.exec(p);
      if (m) {
        var ms = parseFloat(m[1]) * (m[2] === "ms" ? 1 : (m[2] === "m" ? 60000 : 1000));
        if (!(ms >= 250)) ms = 250;
        st.timer = w.setInterval(function () {
          // a section that has left the page stops asking
          if (!el.isConnected) { w.clearInterval(st.timer); st.timer = null; return; }
          request(el);
        }, ms);
      } else if (p === "load") {
        w.setTimeout(function () { request(el); }, 0);
      } else if (p) {
        el.addEventListener(p.split(/\s+/)[0], function (ev) {
          if (el.tagName === "A" || el.tagName === "FORM") ev.preventDefault();
          request(el);
        });
      }
    });
  }

  function process(root) {
    if (!root || root.nodeType !== 1) return;
    if (root.hasAttribute("hx-get") || root.hasAttribute("hx-post")) wire(root);
    Array.prototype.forEach.call(root.querySelectorAll("[hx-get],[hx-post]"), wire);
  }

  w.htmx = {
    process: process,
    trigger: function (el, name, detail) {
      if (typeof el === "string") el = d.querySelector(el);
      if (!el) return;
      if (name === "load" && el[KEY]) { request(el); return; }
      fire(el, name, detail || {});
    }
  };

  if (d.readyState === "loading") d.addEventListener("DOMContentLoaded", function () { process(d.body); });
  else process(d.body);
})(window, document);

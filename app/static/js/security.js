/* Portal security console + site watch. Criticals pop.
   Polls alerts every 5s. Renders after state. ASCII-only. */
(function () {
  "use strict";
  function esc(s) { return String(s).replace(/[&<>"'`]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]; }); }
  function el(i) { return document.getElementById(i); }
  function hm(ts) { var d = new Date(ts * 1000);
    function p(n){return (n<10?"0":"")+n;}
    return p(d.getHours())+":"+p(d.getMinutes())+":"+p(d.getSeconds()); }
  function fb(n) { n = n || 0; if (n < 1024) return n + "B";
    if (n < 1048576) return (n/1024).toFixed(1)+"K";
    return (n/1048576).toFixed(1)+"M"; }
  function post(u, b) { return fetch(u, { method:"POST",
    headers:{"Content-Type":"application/json"},
    body:JSON.stringify(b||{}) }).then(function(r){return r.json();}); }

  var portal = document.getElementById("hom3-portal-sec");
  var watch = document.getElementById("hom3-sitewatch");

  // ---------- PORTAL SECURITY ----------
  var shownAlertIds = {};
  function renderPortal(S) {
    var c = S.counters;
    el("sm-counters").innerHTML =
      stat("requests", c.total) + stat("allowed", c.allow) +
      stat("flagged", c.flag, "flag") + stat("blocked", c.block, "block") +
      stat("hosts", c.hosts) + stat("egress", fb(c.bytes));
    el("sm-recent").innerHTML = S.recent.map(function (r) {
      var hi = r.risk >= 70 ? " hi" : "";
      return '<div class="sm-line"><span class="sm-verd ' + H3E(r.verdict) +
        '">' + H3E(r.verdict) + '</span><span class="sm-host">' +
        esc(r.host || "?") + '</span><span style="opacity:.5">' +
        esc(r.method) + " " + hm(r.ts) + '</span>' +
        '<span class="sm-risk' + hi + '">r' + H3E(r.risk) + '</span></div>';
    }).join("") || '<div style="opacity:.4;font-size:.7rem">no'
      + ' requests observed yet</div>';
    el("sm-hosts").innerHTML = S.hosts.map(function (h) {
      var isNew = (Date.now()/1000 - h.first_seen) < 3600;
      return '<div class="sm-line"><span class="sm-host">' +
        esc(h.host || "?") + '</span>' + (isNew ?
        '<span class="sm-new">NEW</span>' : "") +
        '<span class="sm-risk' + (h.worst_risk >= 70 ? " hi" : "") +
        '">x' + H3E(h.hits) + ' r' + H3E(h.worst_risk) + '</span></div>';
    }).join("") || '<div style="opacity:.4;font-size:.7rem">none</div>';
    el("sm-blocklist").innerHTML = S.blocklist.map(function (b) {
      return '<span class="sm-blockchip">' + esc(b.pattern) +
        '<button data-unblock="' + esc(b.pattern) +
        '">x</button></span>';
    }).join("") || '<span style="opacity:.4;font-size:.7rem">nothing'
      + ' blocked -- deny is deliberate</span>';
    Array.prototype.forEach.call(
      portal.querySelectorAll("[data-unblock]"), function (b) {
        b.onclick = function () {
          post("/portal/security/block",
               { pattern: b.getAttribute("data-unblock"), remove: 1 })
            .then(loadPortal); };
      });
  }
  function stat(label, val, cls) {
    return '<div class="sm-stat ' + (cls || "") + '"><b>' + H3E(val) +
      '</b>' + label + '</div>';
  }
  function loadPortal() {
    if (!portal) return;
    fetch("/portal/security/state").then(function(r){return r.json();})
      .then(renderPortal).catch(function () {});
  }
  function pollAlerts() {
    if (!portal) return;
    fetch("/portal/security/alerts?unseen=1")
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var crit = (d.alerts || []).filter(function (a) {
          return a.severity === "critical" && !shownAlertIds[a.id]; });
        var alarm = el("sm-alarm");
        if (d.counters && d.counters.unseen_alerts > 0) {
          alarm.hidden = false;
          alarm.textContent = d.counters.unseen_alerts +
            " UNSEEN ALERT" + (d.counters.unseen_alerts > 1 ? "S" : "");
        } else { alarm.hidden = true; }
        if (crit.length) popCritical(crit);
      }).catch(function () {});
  }
  function popCritical(list) {
    var pop = el("sm-alert-pop");
    pop.hidden = false;
    list.forEach(function (a) {
      shownAlertIds[a.id] = 1;
      var card = document.createElement("div");
      card.className = "sm-pop-card";
      card.innerHTML = '<div class="sm-pop-h">&#9888; CRITICAL &middot; '
        + esc(a.host || "") + '</div>' + esc(a.message) +
        '<div><button>ACKNOWLEDGE</button></div>';
      card.querySelector("button").onclick = function () {
        post("/portal/security/ack", { ids: [a.id] }).then(function () {
          card.remove();
          if (!pop.children.length) pop.hidden = true;
          loadPortal();
        });
      };
      pop.appendChild(card);
    });
  }
  if (portal) {
    var alarm = el("sm-alarm");
    if (alarm) alarm.onclick = function () {
      post("/portal/security/ack", {}).then(function () {
        alarm.hidden = true; loadPortal(); }); };
    var badd = el("sm-block-add");
    if (badd) badd.onclick = function () {
      var v = el("sm-block-in").value.trim();
      if (!v) return;
      post("/portal/security/block", { pattern: v }).then(function () {
        el("sm-block-in").value = ""; loadPortal(); }); };
    loadPortal();
    setInterval(loadPortal, 8000);
    pollAlerts();
    setInterval(pollAlerts, 5000);
  }

  // ---------- SITE WATCH ----------
  function renderWatch(S) {
    el("sw-list").innerHTML = (S.sites || []).map(function (s) {
      var lc = s.last_check;
      var cls = !lc ? "unknown" : (lc.note ? "unknown" :
        (lc.ok ? "up" : "down"));
      var statusTxt = !lc ? "not checked" : (lc.note ? H3E(lc.note) :
        ((lc.ok ? "UP " : "DOWN ") + (H3E(lc.status || "") || "") + " &middot; " +
         H3E(lc.latency_ms) + "ms"));
      var regions = (s.traffic && s.traffic.regions || []);
      var copies = (s.mirror_flags || []).filter(function (m) {
        return m.match; });
      return '<div class="sw-card" data-id="' + esc(s.id) + '">' +
        '<div class="sw-top"><span class="sw-dot ' + cls + '"></span>' +
        '<span class="sw-name">' + esc(s.label) + '</span>' +
        '<span class="sw-url">' + esc(s.url) + '</span></div>' +
        '<div class="sw-meta">' + statusTxt +
        '<span class="sw-badge ext">external check</span></div>' +
        (copies.length ? '<div class="sw-copy">&#9888; live copy: ' +
          copies.map(function (m) { return esc(m.host); }).join(", ") +
          '</div>' : "") +
        '<div class="sw-meta">traffic ' +
        (s.traffic ? H3E(s.traffic.total) : 0) +
        ' hits<span class="sw-badge node">node-observed</span>' +
        '<div class="sw-regions">' + regions.map(function (r) {
          return '<span class="sw-reg">' + esc(r.region) + " " +
            H3E(r.hits) + '</span>'; }).join("") + '</div></div>' +
        '<div class="sm-row">' +
        '<button class="sm-mini" data-op="check">CHECK NOW</button>' +
        '<input data-suspect placeholder="suspect clone url to compare">' +
        '<button class="sm-mini" data-op="compare">COMPARE</button>' +
        '<button class="sm-mini" data-op="remove">REMOVE</button>' +
        '</div></div>';
    }).join("") || '<div style="opacity:.4;font-size:.72rem">no sites'
      + ' watched -- add a site you own</div>';
    Array.prototype.forEach.call(
      watch.querySelectorAll(".sw-card"), function (card) {
        var id = card.getAttribute("data-id");
        card.querySelector('[data-op="check"]').onclick = function () {
          post("/security/sites/check", { id: id }).then(loadWatch); };
        card.querySelector('[data-op="remove"]').onclick = function () {
          post("/security/sites/remove", { id: id }).then(loadWatch); };
        card.querySelector('[data-op="compare"]').onclick = function () {
          var v = card.querySelector("[data-suspect]").value.trim();
          if (!v) return;
          post("/security/sites/compare", { id: id, url: v })
            .then(function (d) {
              if (d.ok) alert(d.result.match ?
                "LIVE COPY: matches your origin content" :
                "no match (or origin not yet fingerprinted)");
              loadWatch(); }); };
      });
  }
  function loadWatch() {
    if (!watch) return;
    fetch("/security/sites/state").then(function(r){return r.json();})
      .then(renderWatch).catch(function () {});
  }
  if (watch) {
    var add = el("sw-add");
    if (add) add.onclick = function () {
      var url = el("sw-url").value.trim();
      if (!url) return;
      post("/security/sites/add", { url: url,
        label: el("sw-label").value.trim(),
        mirrors: el("sw-mirrors").value.split(",").map(function (m) {
          return m.trim(); }).filter(Boolean) })
        .then(function () {
          el("sw-url").value = ""; el("sw-label").value = "";
          el("sw-mirrors").value = ""; loadWatch(); }); };
    loadWatch();
    setInterval(loadWatch, 15000);
  }
})();

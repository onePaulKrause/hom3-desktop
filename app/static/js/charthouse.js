/* Charthouse memory console. Vanilla, fetch-based. ASCII. */
(function () {
  "use strict";
  var root = document.getElementById("hom3-charthouse");
  if (!root || root.getAttribute("data-wired")) { return; }
  root.setAttribute("data-wired", "1");

  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"'`]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]; }); }
  function j(url, body) {
    return fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {})
    }).then(function (r) { return r.json(); });
  }
  function g(url) { return fetch(url).then(function (r) { return r.json(); }); }

  var TIER = { LEGENDARY: "t-leg", CORE: "t-core", WORKING: "t-work",
               LOG: "t-log", CHAFF: "t-chaff" };

  function counters(st, vr) {
    var t = st.by_tier || {};
    var chips = [["active", st.active], ["events", st.ledger_events],
                 ["LEGENDARY", t.LEGENDARY], ["CORE", t.CORE],
                 ["WORKING", t.WORKING]];
    $("cht-counters").innerHTML = chips.map(function (c) {
      return '<span class="cht-chip">' + esc(c[0]) + " " +
        esc(c[1] || 0) + "</span>";
    }).join("");
    var chain = $("cht-chain");
    chain.textContent = vr.ok ? ("chain ok / " + vr.records) : "CHAIN FAIL";
    chain.className = "cht-chain " + (vr.ok ? "ok" : "bad");
  }

  function memRow(m) {
    var cls = TIER[m.tier] || "t-work";
    return '<div class="cht-row ' + (m.dead ? "dead " : "") + cls +
      '" data-id="' + esc(m.id) + '">' +
      '<span class="cht-w ' + cls + '">' + esc(m.w) + "</span>" +
      '<span class="cht-tier">' + esc(m.tier) + "</span>" +
      '<span class="cht-cat">' + esc(m.cat) + "</span>" +
      '<span class="cht-agent">' + esc(m.agent) +
      (m.scope === "fleet" ? " / fleet" : "") + "</span>" +
      '<span class="cht-txt">' + esc(m.txt) + "</span>" +
      '<span class="cht-acts">' +
      '<button type="button" class="cht-x cht-rw" data-id="' + esc(m.id) +
      '" data-w="' + esc(m.w) + '">wt</button>' +
      '<button type="button" class="cht-x cht-fy" data-id="' + esc(m.id) +
      '">ferry</button>' +
      (m.dead ? "" : '<button type="button" class="cht-x cht-tb" data-id="' +
        esc(m.id) + '">kill</button>') +
      "</span></div>";
  }

  function loadMuster() {
    g("/charthouse/muster").then(function (d) {
      $("cht-muster").innerHTML = (d.memories || []).map(memRow).join("") ||
        '<div class="cht-empty">no memories yet</div>';
      wireRowActions();
    });
    g("/charthouse/state").then(function (d) {
      counters(d.state || {}, d.verify || {});
    });
  }

  function wireRowActions() {
    Array.prototype.forEach.call(root.querySelectorAll(".cht-rw"),
      function (b) {
        b.onclick = function () {
          var w = prompt("New weight 0-1000 (legendary >=900):", b.getAttribute("data-w"));
          if (w === null) { return; }
          j("/charthouse/reweight", { id: b.getAttribute("data-id"),
            w: parseInt(w, 10) || 0, reason: "console" }).then(loadMuster);
        };
      });
    Array.prototype.forEach.call(root.querySelectorAll(".cht-fy"),
      function (b) {
        b.onclick = function () {
          var to = prompt("Ferry this memory to which agent?");
          if (!to) { return; }
          j("/charthouse/ferry", { id: b.getAttribute("data-id"),
            to: to, reason: "console" }).then(loadMuster);
        };
      });
    Array.prototype.forEach.call(root.querySelectorAll(".cht-tb"),
      function (b) {
        b.onclick = function () {
          if (!confirm("Tombstone this memory? (history stays on chain)")) { return; }
          j("/charthouse/tombstone", { id: b.getAttribute("data-id"),
            reason: "console" }).then(loadMuster);
        };
      });
  }

  $("cht-add").onclick = function () {
    var txt = $("cht-txt").value.trim();
    if (!txt) { return; }
    j("/charthouse/add", {
      txt: txt, agent: $("cht-agent").value.trim() || "operator",
      cat: $("cht-cat").value, w: parseInt($("cht-w").value, 10) || 400,
      scope: $("cht-scope").value
    }).then(function () { $("cht-txt").value = ""; loadMuster(); });
  };

  $("cht-recall").onclick = function () {
    var q = $("cht-rq").value.trim();
    if (!q) { return; }
    j("/charthouse/recall", { q: q,
      agent: $("cht-ragent").value.trim() || "operator", k: 8
    }).then(function (d) {
      var hits = (d.hits || []);
      $("cht-recall-out").innerHTML = hits.length ? hits.map(function (h) {
        return '<div class="cht-hit"><span class="cht-score">' +
          esc(h.score) + '</span><span class="cht-tier">' + esc(h.tier) +
          '</span><span class="cht-txt">' + esc(h.txt) + "</span></div>";
      }).join("") : '<div class="cht-empty">no recall for that query</div>';
    });
  };

  $("cht-verify").onclick = function () {
    j("/charthouse/verify", {}).then(function (d) {
      var v = d.verify || {};
      alert(v.ok ? ("Chain OK: " + v.records + " records, head " + v.head) :
        ("CHAIN FAIL at record " + v.bad_record));
      loadMuster();
    });
  };

  loadMuster();
})();

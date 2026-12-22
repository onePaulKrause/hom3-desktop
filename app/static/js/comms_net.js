/* Comms network panel. Networks + Members rail, message
   column, composer. Polls 4s. Vanilla JS. ASCII-only. */
(function () {
  "use strict";
  var root = document.getElementById("commsnet");
  if (!root) return;
  var scope = null;   /* {kind:'ch'|'peer', id, label} */

  function el(id) { return document.getElementById(id); }
  function esc(s) { return String(s).replace(/[&<>"'`]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]; }); }
  function hm(ts) {
    var d = new Date(ts * 1000);
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return p(d.getHours()) + ":" + p(d.getMinutes());
  }

  function refreshState() {
    fetch("/comms/state").then(function (r) { return r.json(); })
      .then(function (d) {
        var mode = el("cnk-mode");
        mode.textContent = d.mode === "mesh" ?
          "MESH -- signed feeds" : "LOCAL -- mesh offline";
        mode.className = "cnk-mode " + d.mode;
        var nets = el("cnk-nets");
        nets.innerHTML = (d.networks || []).map(function (n) {
          return '<div class="cnk-item" data-kind="ch" data-id="' +
            esc(n.ch) + '"><span class="cnk-hash">#</span>' +
            esc(n.name || n.ch) + '</div>';
        }).join("") || '<div class="cnk-empty">none joined</div>';
        var peers = el("cnk-peers");
        peers.innerHTML = (d.peers || []).map(function (p) {
          return '<div class="cnk-item" data-kind="peer" data-id="' +
            esc(p.id) + '"><span class="cnk-hash">@</span>' +
            esc(p.alias) + '</div>';
        }).join("") || '<div class="cnk-empty">no members yet</div>';
        wireItems();
        markActive();
      }).catch(function () {});
  }

  function wireItems() {
    Array.prototype.forEach.call(
      root.querySelectorAll(".cnk-item"), function (it) {
        it.onclick = function () {
          scope = { kind: it.getAttribute("data-kind"),
                    id: it.getAttribute("data-id"),
                    label: it.textContent.trim() };
          el("cnk-title").textContent =
            (scope.kind === "ch" ? "# " : "@ ") + scope.label
              .replace(/^[#@]\s*/, "");
          markActive();
          refreshMsgs(true);
        };
      });
  }

  function markActive() {
    Array.prototype.forEach.call(
      root.querySelectorAll(".cnk-item"), function (it) {
        var on = scope && it.getAttribute("data-id") === scope.id &&
          it.getAttribute("data-kind") === scope.kind;
        it.classList.toggle("active", !!on);
      });
  }

  function refreshMsgs(jump) {
    if (!scope) return;
    var q = scope.kind === "ch" ? "ch=" + encodeURIComponent(scope.id)
      : "peer=" + encodeURIComponent(scope.id);
    fetch("/comms/msgs?" + q).then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.ok) return;
        var box = el("cnk-scroll");
        var stick = jump || (box.scrollTop + box.clientHeight >
                             box.scrollHeight - 60);
        box.innerHTML = (d.msgs || []).map(function (m) {
          return '<div class="cnk-msg' + (m.mine ? " mine" : "") +
            '"><div class="cnk-meta">' + esc(m.alias) + " " +
            hm(m.ts) + (m.sealed ?
              '<span class="cnk-seal">' + (m.seal === "pq" ? "SEALED" :
                m.seal === "x25519" ?
                "SEALED (X25519: before post-quantum)" :
                "SEALED (how: not recorded)") +
              '</span>' : "") +
            '</div><div class="cnk-bubble">' + esc(m.text) +
            '</div></div>';
        }).join("") ||
          '<div class="cnk-empty">no transmissions yet</div>';
        if (stick) box.scrollTop = box.scrollHeight;
      }).catch(function () {});
  }

  el("cnk-compose").addEventListener("submit", function (e) {
    e.preventDefault();
    if (!scope) return;
    var inp = el("cnk-input");
    var text = inp.value.trim();
    if (!text) return;
    var body = { text: text };
    body[scope.kind === "ch" ? "ch" : "peer"] = scope.id;
    fetch("/comms/send", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.ok) { inp.value = ""; refreshMsgs(true); }
        else if (d.error) { el("cnk-title").textContent = d.error; }
      });
  });

  el("cnk-add-net").addEventListener("click", function () {
    var name = prompt("network name (a-z 0-9 - _):");
    if (!name) return;
    fetch("/comms/network", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name, ch: name }) })
      .then(function () { refreshState(); });
  });

  refreshState();
  setInterval(refreshState, 12000);
  setInterval(function () { refreshMsgs(false); }, 4000);
})();

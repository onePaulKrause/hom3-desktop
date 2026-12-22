/* Master-at-Arms console. Vanilla, fetch-based. ASCII. */
(function () {
  "use strict";
  var root = document.getElementById("hom3-maa");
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
  function root_val() { return ($("maa-root").value || ".").trim() || "."; }

  var SEV = ["info", "warn", "crit"];

  function findingRow(f) {
    return '<div class="maa-f sev-' + H3E(f.sev) + '">' +
      '<span class="maa-sev">' + SEV[f.sev] + "</span>" +
      '<span class="maa-tool">' + esc(f.tool) + "</span>" +
      '<span class="maa-code">' + esc(f.code) + "</span>" +
      '<span class="maa-path">' + esc(f.path || "-") +
      (f.line ? ":" + H3E(f.line) : "") + "</span>" +
      '<span class="maa-detail">' + esc(f.detail) + "</span></div>";
  }

  function render(result, label) {
    var findings = [];
    var crit = 0, warn = 0, total = 0;
    if (result.results) {
      result.results.forEach(function (r) {
        findings = findings.concat(r.findings);
      });
      crit = result.crit; warn = result.warn;
      total = findings.length;
    } else {
      findings = result.findings || [];
      crit = result.crit; warn = result.warn; total = result.total;
    }
    findings.sort(function (a, b) { return b.sev - a.sev; });
    $("maa-summary").innerHTML =
      '<span class="maa-chip">' + esc(label) + "</span>" +
      '<span class="maa-chip crit">crit ' + H3E(crit) + "</span>" +
      '<span class="maa-chip warn">warn ' + H3E(warn) + "</span>" +
      '<span class="maa-chip">findings ' + H3E(total) + "</span>";
    $("maa-findings").innerHTML = findings.map(findingRow).join("") ||
      '<div class="maa-empty">no findings</div>';
    var alarm = $("maa-alarm");
    if (crit > 0) {
      alarm.hidden = false;
      alarm.textContent = crit + " CRITICAL";
      pop(findings.filter(function (f) { return f.sev === 2; }));
    } else {
      alarm.hidden = true;
    }
  }

  function pop(crits) {
    if (!crits.length) { return; }
    var p = $("maa-pop");
    p.hidden = false;
    p.innerHTML = '<div class="maa-pop-h">CRITICAL -- ' + crits.length +
      '</div>' + crits.slice(0, 8).map(function (f) {
        return '<div class="maa-pop-r">' + esc(f.tool) + " / " +
          esc(f.code) + " -- " + esc(f.path || "") +
          (f.line ? ":" + H3E(f.line) : "") + "</div>";
      }).join("") +
      '<button type="button" class="maa-mini" id="maa-pop-ack">' +
      'ACKNOWLEDGE</button>';
    $("maa-pop-ack").onclick = function () { p.hidden = true; };
  }

  function busy(on) {
    root.classList.toggle("maa-busy", !!on);
  }

  $("maa-all").onclick = function () {
    busy(true);
    j("/maa/run", { tool: "all", root: root_val() }).then(function (d) {
      busy(false);
      if (d.ok) { render(d.result, "run all"); }
    }).catch(function () { busy(false); });
  };

  Array.prototype.forEach.call(root.querySelectorAll(".maa-tool"),
    function (b) {
      b.onclick = function () {
        busy(true);
        j("/maa/run", { tool: b.getAttribute("data-tool"),
          root: root_val() }).then(function (d) {
          busy(false);
          if (d.ok) { render(d.result, b.getAttribute("data-tool")); }
          else { alert(d.error || "error"); }
        }).catch(function () { busy(false); });
      };
    });

  $("maa-accept").onclick = function () {
    if (!confirm("Set the current tree as the hashwatch baseline?")) { return; }
    j("/maa/accept", { root: root_val() }).then(function (d) {
      if (d.ok) { alert("Baseline set: " + d.result.accepted + " files"); }
    });
  };

  $("maa-verify").onclick = function () {
    fetch("/maa/verify").then(function (r) { return r.json(); })
      .then(function (d) {
        var v = d.verify || {};
        alert(v.ok ? ("Receipt chain OK: " + v.records + " runs, head " +
          v.head) : ("CHAIN FAIL at record " + v.bad_record));
      });
  };
})();

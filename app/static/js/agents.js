/* agents/teams manager. Renders from /agents/state, all
   CRUD via the routes. Unlimited agents and teams. ASCII-only. */
(function () {
  "use strict";
  var root = document.getElementById("hom3-agents");
  if (!root) return;
  var S = null, tools = [];
  function el(id) { return document.getElementById(id); }
  function esc(s) { return String(s).replace(/[&<>"'`]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]; }); }
  function post(url, body) {
    return fetch(url, { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) }).then(function (r) { return r.json(); });
  }
  function refresh() {
    return fetch("/agents/state").then(function (r) { return r.json(); })
      .then(function (d) { S = d; render(); });
  }

  function render() {
    el("ag-count").textContent = "(" + S.agents.length + ")";
    el("ag-roster").innerHTML = S.agents.map(function (a) {
      return '<div class="ag-card" data-id="' + esc(a.id) + '">' +
        '<span class="ag-dot" style="background:' + esc(a.color) +
        '"></span><span class="ag-nm">' + esc(a.name) + '</span>' +
        '<span class="ag-pill">' + esc(a.model) + '</span> ' +
        '<span style="opacity:.6">' + esc(a.role) + '</span><br>' +
        (a.tools || []).map(function (t) {
          return '<span class="ag-chip">' + esc(t) + '</span>'; }).join("") +
        '<div class="ag-ops">' +
        '<button class="ag-mini" data-op="edit">EDIT</button>' +
        '<button class="ag-mini" data-op="clone">CLONE</button>' +
        '<button class="ag-ghost" data-op="del">DEL</button></div></div>';
    }).join("") || '<div style="opacity:.5;font-size:.75rem">none yet</div>';

    var msel = el("ag-model");
    var opts = S.models.concat(["custom"]);
    msel.innerHTML = opts.map(function (m) {
      return '<option value="' + H3E(m) + '">' + H3E(m) + '</option>'; }).join("");
    renderTools();

    el("ag-teams").innerHTML = S.teams.map(function (t) {
      var mem = t.members.map(function (id) {
        var a = S.agents.filter(function (x) { return x.id === id; })[0];
        var nm = a ? a.name : id;
        var star = t.lead === id ? ' class="ag-lead"' : "";
        return '<span class="ag-member" data-id="' + esc(id) + '">' +
          '<b' + star + '>' + esc(nm) + '</b>' +
          '<button data-op="lead" title="make lead">*</button>' +
          '<button data-op="up" title="up">&#9650;</button>' +
          '<button data-op="rm" title="remove">x</button></span>';
      }).join("");
      var addsel = '<select data-add>' + S.agents.filter(function (a) {
        return t.members.indexOf(a.id) < 0; }).map(function (a) {
        return '<option value="' + esc(a.id) + '">' + esc(a.name) +
          '</option>'; }).join("") + '</select>';
      return '<div class="ag-card" data-team="' + esc(t.id) + '">' +
        '<span class="ag-nm">' + esc(t.name) + '</span>' +
        '<span class="ag-pill">' + t.members.length + ' agents</span>' +
        '<div>' + mem + '</div><div class="ag-ops ag-row">' + addsel +
        '<button class="ag-mini" data-op="addmem">ADD</button>' +
        '<button class="ag-ghost" data-op="delteam">DEL TEAM</button>' +
        '</div></div>';
    }).join("") || '<div style="opacity:.5;font-size:.75rem">none yet</div>';

    var ctxs = Object.keys(S.assignments);
    ["default", "tab:projects", "tab:research"].forEach(function (k) {
      if (ctxs.indexOf(k) < 0) ctxs.push(k);
    });
    el("ag-assign").innerHTML = ctxs.map(function (k) {
      var cur = S.assignments[k] || "";
      var o = '<option value="">--</option>' +
        S.teams.map(function (t) {
          var v = "team:" + t.id;
          return '<option value="' + H3E(v) + '"' +
            (cur === v ? " selected" : "") + '>team: ' + esc(t.name) +
            '</option>'; }).join("") +
        S.agents.map(function (a) {
          var v = "agent:" + a.id;
          return '<option value="' + H3E(v) + '"' +
            (cur === v ? " selected" : "") + '>agent: ' + esc(a.name) +
            '</option>'; }).join("");
      return '<div class="ag-row" data-ctx="' + esc(k) + '">' +
        '<span class="ag-ctxkey">' + esc(k) + '</span>' +
        '<select data-assign>' + o + '</select></div>';
    }).join("");
    wire();
  }

  function renderTools() {
    if (!S) return;
    var known = S.known_tools.slice();
    tools.forEach(function (t) {
      if (known.indexOf(t) < 0) known.push(t); });
    el("ag-tools").innerHTML = known.map(function (t) {
      var on = tools.indexOf(t) >= 0 ? " checked" : "";
      return '<label><input type="checkbox" value="' + esc(t) + '"' +
        on + '> ' + esc(t) + '</label>';
    }).join("");
    Array.prototype.forEach.call(
      el("ag-tools").querySelectorAll("input"), function (c) {
        c.onchange = function () {
          var i = tools.indexOf(c.value);
          if (c.checked && i < 0) tools.push(c.value);
          if (!c.checked && i >= 0) tools.splice(i, 1);
        };
      });
  }

  function fillForm(a) {
    el("ag-id").value = a ? a.id : "";
    el("ag-name").value = a ? a.name : "";
    el("ag-role").value = a ? a.role : "";
    el("ag-model").value = a && S.models.indexOf(a.model) < 0 ?
      "custom" : (a ? a.model : "local");
    el("ag-endpoint").value = a ? a.endpoint : "";
    el("ag-endpoint").classList.toggle(
      "ag-hidden", el("ag-model").value !== "custom");
    el("ag-system").value = a ? a.system : "";
    el("ag-temp").value = a ? a.temp_e2 : 70;
    tools = a ? (a.tools || []).slice() : [];
    renderTools();
    el("ag-spawn").textContent = a ? "SAVE AGENT" : "SPAWN AGENT";
  }

  function wire() {
    Array.prototype.forEach.call(
      root.querySelectorAll(".ag-card[data-id] [data-op]"),
      function (btn) {
        btn.onclick = function () {
          var id = btn.closest(".ag-card").getAttribute("data-id");
          var op = btn.getAttribute("data-op");
          if (op === "edit") {
            var a = S.agents.filter(function (x) {
              return x.id === id; })[0];
            fillForm(a);
          } else if (op === "clone") {
            post("/agents/agent/clone", { id: id }).then(refresh);
          } else if (op === "del") {
            post("/agents/agent/delete", { id: id }).then(refresh);
          }
        };
      });
    Array.prototype.forEach.call(
      root.querySelectorAll(".ag-card[data-team]"), function (card) {
        var tid = card.getAttribute("data-team");
        Array.prototype.forEach.call(
          card.querySelectorAll(".ag-member [data-op]"),
          function (btn) {
            btn.onclick = function () {
              var mid = btn.closest(".ag-member").getAttribute("data-id");
              var t = S.teams.filter(function (x) {
                return x.id === tid; })[0];
              var members = t.members.slice();
              var op = btn.getAttribute("data-op");
              if (op === "rm") members = members.filter(function (m) {
                return m !== mid; });
              if (op === "up") {
                var i = members.indexOf(mid);
                if (i > 0) { members.splice(i, 1);
                  members.splice(i - 1, 0, mid); }
              }
              var body = { id: tid, members: members };
              if (op === "lead") body.lead = mid;
              post("/agents/team", body).then(refresh);
            };
          });
        var add = card.querySelector('[data-op="addmem"]');
        if (add) add.onclick = function () {
          var sel = card.querySelector("[data-add]");
          if (!sel || !sel.value) return;
          var t = S.teams.filter(function (x) {
            return x.id === tid; })[0];
          post("/agents/team",
               { id: tid, members: t.members.concat([sel.value]) })
            .then(refresh);
        };
        var del = card.querySelector('[data-op="delteam"]');
        if (del) del.onclick = function () {
          post("/agents/team/delete", { id: tid }).then(refresh);
        };
      });
    Array.prototype.forEach.call(
      root.querySelectorAll("[data-assign]"), function (sel) {
        sel.onchange = function () {
          var ctx = sel.closest("[data-ctx]").getAttribute("data-ctx");
          post("/agents/assign", { context: ctx, ref: sel.value })
            .then(refresh);
        };
      });
  }

  el("ag-model").addEventListener("change", function () {
    el("ag-endpoint").classList.toggle(
      "ag-hidden", el("ag-model").value !== "custom");
  });
  el("ag-addtool").addEventListener("click", function () {
    var v = el("ag-newtool").value.trim().toLowerCase();
    if (v && tools.indexOf(v) < 0) tools.push(v);
    el("ag-newtool").value = "";
    renderTools();
  });
  el("ag-clear").addEventListener("click", function () { fillForm(null); });
  el("ag-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var model = el("ag-model").value;
    var body = { id: el("ag-id").value, name: el("ag-name").value,
      role: el("ag-role").value,
      model: model === "custom" ?
        (el("ag-endpoint").value ? "custom" : "local") : model,
      endpoint: el("ag-endpoint").value,
      system: el("ag-system").value, tools: tools,
      temp_e2: parseInt(el("ag-temp").value || "70", 10) };
    if (!body.name.trim()) return;
    post("/agents/agent", body).then(function () {
      fillForm(null); refresh();
    });
  });
  el("ag-newteam").addEventListener("click", function () {
    var n = el("ag-teamname").value.trim();
    if (!n) return;
    post("/agents/team", { name: n }).then(function () {
      el("ag-teamname").value = ""; refresh();
    });
  });
  el("ag-addctx").addEventListener("click", function () {
    var k = el("ag-ctx").value.trim();
    if (!k) return;
    var firstTeam = S.teams.length ? "team:" + S.teams[0].id : "";
    post("/agents/assign", { context: k, ref: firstTeam })
      .then(function () { el("ag-ctx").value = ""; refresh(); });
  });
  // ---- token budgets ----
  var B = null;
  function loadBudgets() {
    return fetch("/agents/budgets")
      .then(function (r) { return r.json(); })
      .then(function (d) { B = d; renderBudgets(); })
      .catch(function () {});
  }
  function renderBudgets() {
    if (!B || !el("agb-g-round")) return;
    el("agb-g-round").value = B["global"].round_tokens;
    el("agb-g-day").value = B["global"].day_tokens;
    el("agb-g-rounds").value = B["global"].day_rounds;
    var sel = el("agb-agent");
    var cur = sel.value;
    sel.innerHTML = (S ? S.agents : []).map(function (a) {
      return '<option value="' + esc(a.id) + '">' + esc(a.name) +
        '</option>'; }).join("");
    if (cur) sel.value = cur;
    var ov = Object.keys(B.agents || {});
    el("agb-overrides").innerHTML = ov.map(function (id) {
      var o = B.agents[id];
      return '<span class="ag-chip">' + esc(id) + ": r" +
        H3E(o.round_tokens) + " / d" + H3E(o.day_tokens) +
        ' <button data-bclear="' + esc(id) + '">x</button></span>';
    }).join("") ||
      '<span style="opacity:.4;font-size:.66rem">no per-agent'
      + ' overrides -- global applies</span>';
    Array.prototype.forEach.call(
      root.querySelectorAll("[data-bclear]"), function (b) {
        b.onclick = function () {
          post("/agents/budget",
               { scope: b.getAttribute("data-bclear"), clear: 1 })
            .then(loadBudgets);
        };
      });
    var spent = (B.spend && B.spend.total) ?
      B.spend.total.tokens : 0;
    var cap = B["global"].day_tokens || 1;
    var pct = Math.min(100, Math.round(100 * spent / cap));
    el("agb-today").textContent = "(today " + spent + " / " + cap +
      " tokens)";
    el("agb-bar").style.width = pct + "%";
    el("agb-bar").className = pct >= 90 ? "hot" : "";
  }
  function saveBudget(scope, r, d, n) {
    post("/agents/budget", { scope: scope,
      round_tokens: parseInt(el(r).value || "0", 10),
      day_tokens: parseInt(el(d).value || "0", 10),
      day_rounds: parseInt(el(n).value || "0", 10) })
      .then(loadBudgets);
  }
  if (el("agb-g-save")) {
    el("agb-g-save").onclick = function () {
      saveBudget("global", "agb-g-round", "agb-g-day",
                 "agb-g-rounds");
    };
    el("agb-a-save").onclick = function () {
      var id = el("agb-agent").value;
      if (id) saveBudget(id, "agb-a-round", "agb-a-day",
                         "agb-a-rounds");
    };
  }

  refresh().then(function () { fillForm(null); loadBudgets(); });
})();

/* Studio. One compose, one gate; pipeline board; registered
   workflows; project spin-off; agent assignment (graceful if the
   agents rail is absent). Renders after state -- never before. */
(function () {
  "use strict";
  var root = document.getElementById("hom3-studio");
  if (!root) return;
  var S = null, AG = null, plats = [];

  function el(i) { return document.getElementById(i); }
  function esc(s) { return String(s).replace(/[&<>"'`]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]; }); }
  function post(u, b) {
    return fetch(u, { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(b) }).then(function (r) { return r.json(); });
  }
  function refresh() {
    return fetch("/studio/state").then(function (r) { return r.json(); })
      .then(function (d) { S = d; render(); });
  }
  function loadAgents() {
    return fetch("/agents/state").then(function (r) { return r.json(); })
      .then(function (d) { AG = d; }).catch(function () { AG = null; });
  }

  function renderPlats() {
    var known = (S ? S.platforms : []).slice();
    plats.forEach(function (p) {
      if (known.indexOf(p) < 0) known.push(p); });
    el("st-plats").innerHTML = known.map(function (p) {
      return '<span class="st-chip' +
        (plats.indexOf(p) >= 0 ? " on" : "") + '" data-p="' + esc(p) +
        '">' + esc(p) + '</span>';
    }).join("") + '<span class="st-chip" data-p="__add">+ other</span>';
    Array.prototype.forEach.call(
      el("st-plats").querySelectorAll(".st-chip"), function (c) {
        c.onclick = function () {
          var p = c.getAttribute("data-p");
          if (p === "__add") {
            var v = prompt("platform:");
            if (v) { v = v.toLowerCase().replace(/[^a-z0-9-_]+/g, "-");
              if (v && plats.indexOf(v) < 0) plats.push(v); }
          } else {
            var i = plats.indexOf(p);
            if (i >= 0) plats.splice(i, 1); else plats.push(p);
          }
          renderPlats();
        };
      });
  }

  function renderSelects() {
    var asel = el("st-assign");
    var cur = asel.value;
    var opts = '<option value="">assign: none</option>';
    if (AG) {
      opts += AG.teams.map(function (t) {
        return '<option value="team:' + esc(t.id) + '">team: ' +
          esc(t.name) + '</option>'; }).join("");
      opts += AG.agents.map(function (a) {
        return '<option value="agent:' + esc(a.id) + '">agent: ' +
          esc(a.name) + '</option>'; }).join("");
    } else {
      opts = '<option value="">assign: (agents rail absent)</option>';
    }
    asel.innerHTML = opts; asel.value = cur;
    var wsel = el("st-workflow");
    var wcur = wsel.value;
    wsel.innerHTML = '<option value="">workflow: none</option>' +
      S.workflows.map(function (w) {
        return '<option value="' + esc(w.id) + '">' + esc(w.name) +
          '</option>'; }).join("");
    wsel.value = wcur;
  }

  function card(it) {
    var acts = "";
    if (it.kind === "creation")
      acts += '<button class="st-mini" data-op="todraft">-&gt; DRAFT'
        + '</button>';
    if (it.kind !== "posted")
      acts += '<button class="st-mini" data-op="post">POST</button>';
    acts += '<button class="st-mini" data-op="edit">EDIT</button>' +
      '<button class="st-mini" data-op="project">-&gt; PROJECT'
      + '</button>' +
      (it.kind === "posted" ?
        '<button class="st-mini" data-op="copy">COPY</button>' : "") +
      '<button class="st-mini" data-op="del">DEL</button>';
    var meta = it.platforms.map(function (p) {
      return '<span class="st-tagchip">' + esc(p) + '</span>'; }).join("")
      + it.tags.map(function (t) {
        return '<span class="st-tagchip">#' + esc(t) + '</span>';
      }).join("")
      + (it.project ? '<span class="st-tagchip">prj:' +
        esc(it.project) + '</span>' : "")
      + (it.workflow ? '<span class="st-tagchip">wf:' +
        esc(it.workflow) + '</span>' : "");
    var assign = it.assigned ?
      '<div class="st-assign">&#9906; ' + esc(it.assigned) + '</div>' : "";
    var sha = it.kind === "posted" && it.content_sha ?
      '<div class="st-sha">REGISTERED ' +
      esc(it.content_sha.slice(0, 12)) + ' &middot; ' +
      new Date(it.posted_ts * 1000).toISOString()
        .replace("T", " ").slice(0, 16) + '</div>' : "";
    var steps = "";
    if (it.workflow && S) {
      var wf = S.workflows.filter(function (w) {
        return w.id === it.workflow; })[0];
      if (wf && wf.steps.length) {
        steps = '<ul class="st-steps">' + wf.steps.map(function (s, i) {
          var on = (it.step_state || [])[i] ? " checked" : "";
          return '<li><label><input type="checkbox" data-step="' + H3E(i) +
            '"' + on + '> ' + esc(s) + '</label></li>';
        }).join("") + '</ul>';
      }
    }
    return '<div class="st-card" data-id="' + H3E(it.id) + '">' +
      '<div class="st-t">' + (esc(it.title) || "(untitled)") + '</div>' +
      '<div class="st-snip">' + esc(it.body).slice(0, 120) + '</div>' +
      meta + assign + sha + steps + '<div>' + acts + '</div></div>';
  }

  function render() {
    ["creation", "draft", "posted"].forEach(function (k) {
      var list = k === "creation" ? S.creations :
        k === "draft" ? S.drafts : S.posted;
      el("st-list-" + k).innerHTML =
        list.map(card).join("") ||
        '<div style="opacity:.4;font-size:.7rem">empty</div>';
      el("st-n-" + k).textContent = "(" + list.length + ")";
    });
    el("st-wf-list").innerHTML = S.workflows.map(function (w) {
      return '<span class="st-wfcard">' + esc(w.name) + ' &middot; ' +
        w.steps.length + ' steps <button class="st-mini"' +
        ' data-wfdel="' + esc(w.id) + '">x</button></span>';
    }).join("") ||
      '<div style="opacity:.4;font-size:.7rem">none registered</div>';
    renderPlats();
    renderSelects();
    wire();
  }

  function specFromForm(kind) {
    return { id: el("st-id").value || 0, kind: kind,
      title: el("st-title").value, body: el("st-body").value,
      platforms: plats.slice(),
      tags: el("st-tags").value.split(",").map(function (t) {
        return t.trim(); }).filter(Boolean),
      project: el("st-project").value,
      assigned: el("st-assign").value,
      workflow: el("st-workflow").value };
  }
  function clearForm() {
    el("st-id").value = ""; el("st-title").value = "";
    el("st-body").value = ""; el("st-tags").value = "";
    el("st-project").value = ""; el("st-assign").value = "";
    el("st-workflow").value = ""; plats = []; renderPlats();
    el("st-gate").textContent = "POST";
  }
  function save(kind, thenPost) {
    var spec = specFromForm(kind);
    if (!spec.title.trim() && !spec.body.trim()) return;
    var idnum = parseInt(spec.id, 10) || 0;
    if (!idnum) delete spec.id;
    post("/studio/item", spec).then(function (d) {
      if (!d.ok) return;
      if (thenPost)
        return post("/studio/post", { id: d.item.id })
          .then(function () { clearForm(); refresh(); });
      clearForm(); refresh();
    });
  }

  function wire() {
    Array.prototype.forEach.call(
      root.querySelectorAll(".st-card"), function (c) {
        var id = parseInt(c.getAttribute("data-id"), 10);
        Array.prototype.forEach.call(
          c.querySelectorAll("[data-op]"), function (btn) {
            btn.onclick = function () {
              var op = btn.getAttribute("data-op");
              if (op === "todraft")
                post("/studio/item", { id: id, kind: "draft" })
                  .then(refresh);
              else if (op === "post")
                post("/studio/post", { id: id }).then(refresh);
              else if (op === "del")
                post("/studio/delete", { id: id }).then(refresh);
              else if (op === "project") {
                var n = prompt("project name:");
                if (n) post("/studio/project", { id: id, name: n })
                  .then(refresh);
              } else if (op === "copy") {
                var all = S.creations.concat(S.drafts, S.posted);
                var it = all.filter(function (x) {
                  return x.id === id; })[0];
                if (it && navigator.clipboard)
                  navigator.clipboard.writeText(
                    it.title + "\n\n" + it.body);
              } else if (op === "edit") {
                var all2 = S.creations.concat(S.drafts, S.posted);
                var it2 = all2.filter(function (x) {
                  return x.id === id; })[0];
                if (!it2) return;
                el("st-id").value = it2.id;
                el("st-title").value = it2.title;
                el("st-body").value = it2.body;
                el("st-tags").value = it2.tags.join(", ");
                el("st-project").value = it2.project;
                el("st-assign").value = it2.assigned;
                el("st-workflow").value = it2.workflow;
                plats = it2.platforms.slice();
                renderPlats();
                el("st-adv").classList.remove("st-hidden");
                window.scrollTo(0, 0);
              }
            };
          });
        Array.prototype.forEach.call(
          c.querySelectorAll("[data-step]"), function (cb) {
            cb.onchange = function () {
              var all = S.creations.concat(S.drafts, S.posted);
              var it = all.filter(function (x) {
                return x.id === id; })[0];
              var wf = S.workflows.filter(function (w) {
                return w.id === it.workflow; })[0];
              var state = [];
              for (var i = 0; i < (wf ? wf.steps.length : 0); i++)
                state.push((it.step_state || [])[i] ? 1 : 0);
              state[parseInt(cb.getAttribute("data-step"), 10)] =
                cb.checked ? 1 : 0;
              post("/studio/item", { id: id, step_state: state })
                .then(refresh);
            };
          });
      });
    Array.prototype.forEach.call(
      root.querySelectorAll("[data-wfdel]"), function (b) {
        b.onclick = function () {
          post("/studio/workflow",
               { id: b.getAttribute("data-wfdel"), delete: 1 })
            .then(refresh);
        };
      });
  }

  el("st-more").addEventListener("click", function () {
    el("st-adv").classList.toggle("st-hidden");
  });
  el("st-compose").addEventListener("submit", function (e) {
    e.preventDefault(); save("draft", true);   // THE GATE
  });
  el("st-draft").addEventListener("click", function () {
    save("draft", false);
  });
  el("st-stash").addEventListener("click", function () {
    save("creation", false);
  });
  el("st-workflow").addEventListener("change", function () {
    var w = (S ? S.workflows : []).filter(function (x) {
      return x.id === el("st-workflow").value; })[0];
    if (w && w.platforms.length) {
      w.platforms.forEach(function (p) {
        if (plats.indexOf(p) < 0) plats.push(p); });
      renderPlats();
    }
  });
  el("st-wf-save").addEventListener("click", function () {
    var name = el("st-wf-name").value.trim();
    if (!name) return;
    post("/studio/workflow", { name: name,
      steps: el("st-wf-steps").value.split("\n").map(function (s) {
        return s.trim(); }).filter(Boolean),
      platforms: el("st-wf-plats").value.split(",").map(function (p) {
        return p.trim(); }).filter(Boolean) })
      .then(function () {
        el("st-wf-name").value = ""; el("st-wf-steps").value = "";
        el("st-wf-plats").value = ""; refresh();
      });
  });

  loadAgents().then(refresh);
})();

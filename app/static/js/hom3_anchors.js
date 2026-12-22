/* HOM3 logbook: the BITCOIN ANCHORS panel on the Audit page.
   Draws what app/anchor_proofs.py knows: which anchor batches the calendars'
   proofs tie to a Bitcoin block, which wait, which were sent again. Two
   buttons do something: "Ask the calendars now" (the hosts the scheduler
   asks anyway) and "Check the block" (the ONLY thing that contacts a block
   source, and only when pressed). Server text goes in with textContent.
   ASCII-only. */
(function () {
  "use strict";
  var d = document, root = d.getElementById("h3a-anchors");
  if (!root) { return; }
  var S = { page: 1, data: null, open: {}, busy: false };

  function el(tag, cls, text) {
    var e = d.createElement(tag);
    if (cls) { e.className = cls; }
    if (text !== undefined && text !== null) { e.textContent = String(text); }
    return e;
  }
  function btn(label, fn, cls) {
    var b = el("button", "h3a-btn" + (cls ? " " + cls : ""), label);
    b.type = "button";
    b.addEventListener("click", fn);
    return b;
  }
  function api(method, url, body) {
    var opt = { method: method, credentials: "same-origin", headers: {} };
    if (body) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
    return fetch(url, opt).then(function (r) {
      return r.json().catch(function () { return { ok: false, error: "HOM3 answered " + r.status }; })
        .then(function (j) { j._status = r.status; return j; });
    }, function () { return { ok: false, error: "HOM3 did not answer. Is it still running?" }; });
  }
  function when(iso) {
    if (!iso) { return ""; }
    var t = new Date(iso);
    return isNaN(t.getTime()) ? String(iso) : t.toLocaleString();
  }
  function say(text, bad) {
    var o = d.getElementById("h3a-out");
    if (o) { o.textContent = text || ""; o.className = "h3a-out" + (bad ? " h3a-bad" : ""); }
  }
  function busy(on) {
    S.busy = on;
    Array.prototype.forEach.call(root.querySelectorAll("button"), function (b) { b.disabled = on; });
  }

  var STATE = { checked: "block checked", bitcoin: "in Bitcoin", waiting: "waiting", queued: "to send again", unsent: "not sent yet", "new": "new" };

  function load(keepMessage) {
    return api("GET", "/api/logbook/anchors?page=" + S.page).then(function (j) {
      if (!j.ok) {
        root.hidden = false;
        root.textContent = "";
        root.appendChild(el("h3", "h3a-h", "BITCOIN ANCHORS"));
        root.appendChild(el("div", "h3a-out h3a-bad", j.error || "The anchors could not be read."));
        return;
      }
      S.data = j;
      draw(keepMessage);
    });
  }

  function chip(n, label, cls) {
    var c = el("span", "h3a-chip" + (cls ? " " + cls : ""));
    c.appendChild(el("b", "", n));
    c.appendChild(d.createTextNode(" " + label));
    return c;
  }

  function draw(keepMessage) {
    var j = S.data, s = j.summary, msg = keepMessage ? (d.getElementById("h3a-out") || {}).textContent : "";
    var wasBad = keepMessage && d.getElementById("h3a-out") && /h3a-bad/.test(d.getElementById("h3a-out").className);
    root.hidden = false;
    root.textContent = "";
    root.appendChild(el("h3", "h3a-h", "BITCOIN ANCHORS"));

    var chips = el("div", "h3a-chips");
    chips.appendChild(chip(s.batches, s.batches === 1 ? "batch" : "batches"));
    chips.appendChild(chip(s.in_bitcoin, "in Bitcoin", s.in_bitcoin ? "h3a-ok" : ""));
    chips.appendChild(chip(s.checked, s.checked === 1 ? "block checked by HOM3" : "blocks checked by HOM3", s.checked ? "h3a-ok" : ""));
    chips.appendChild(chip(s.waiting, "waiting for Bitcoin"));
    if (s.to_send_again) { chips.appendChild(chip(s.to_send_again, "to send again", "h3a-warn")); }
    if (s.not_sent) { chips.appendChild(chip(s.not_sent, "not sent yet", "h3a-warn")); }
    if (s.not_looked_at) { chips.appendChild(chip(s.not_looked_at, "not looked at yet")); }
    if (s.airgap) { chips.appendChild(chip("airgap", "on: the calendars are not asked", "h3a-warn")); }
    else if (s.paused) { chips.appendChild(chip("offline", ": the calendars could not be reached", "h3a-warn")); }
    root.appendChild(chips);

    root.appendChild(el("div", "h3a-note",
      "Every anchor batch's fingerprint (its Merkle root, a hash) goes to four OpenTimestamps calendars. " +
      "They put batches into Bitcoin within hours. HOM3 keeps each calendar's whole proof and asks again " +
      "until it ends at a Bitcoin block (" + j.rules.asks_per_minute + " requests a minute at most; " +
      j.rules.proofs_wanted + " finished proofs a batch are enough). That ties every entry in the batch to " +
      "a block: tamper-evident proof it existed by that block's time. A batch from before this version " +
      "whose answers were not kept whole is sent again; its date then counts from the re-send."));

    var bar = el("div", "h3a-bar");
    bar.appendChild(btn("Ask the calendars now", askNow));
    var todo = s.unchecked_blocks || [];
    if (todo.length) {
      bar.appendChild(btn("Check " + (todo.length === 1 ? "the 1 unchecked block" : "all " + todo.length + " unchecked blocks"),
        function () { checkAll(todo.slice()); }));
    }
    bar.appendChild(btn("Refresh", function () { say(""); load(); }, "h3a-quiet"));
    if (s.last_pass && s.last_pass.ts) {
      bar.appendChild(el("span", "h3a-dim", "last pass " + when(s.last_pass.ts) + ": " + s.last_pass.note));
    }
    root.appendChild(bar);
    var out = el("div", "h3a-out" + (wasBad ? " h3a-bad" : ""), msg);
    out.id = "h3a-out";
    out.setAttribute("role", "status");
    root.appendChild(out);

    root.appendChild(sources(j.settings));

    if (!j.batches.length) {
      root.appendChild(el("div", "h3a-note", "No anchor batches yet. HOM3 makes one when 10 entries wait or the oldest has waited an hour."));
      return;
    }
    var table = el("table", "h3a-table"), head = el("tr");
    ["Batch", "Made", "Entries", "State", "Bitcoin block", ""].forEach(function (h) { head.appendChild(el("th", "", h)); });
    table.appendChild(head);
    j.batches.forEach(function (b) { rows(table, b); });
    root.appendChild(table);

    var pages = Math.max(1, Math.ceil(j.total / j.per)), nav = el("div", "h3a-bar");
    if (pages > 1) {
      var newer = btn("Newer", function () { S.page -= 1; load(); }, "h3a-quiet");
      var older = btn("Older", function () { S.page += 1; load(); }, "h3a-quiet");
      newer.disabled = S.page <= 1;
      older.disabled = S.page >= pages;
      nav.appendChild(newer);
      nav.appendChild(el("span", "h3a-dim", "page " + j.page + " of " + pages));
      nav.appendChild(older);
      root.appendChild(nav);
    }
  }

  function rows(table, b) {
    var tr = el("tr", "h3a-row h3a-s-" + b.state);
    tr.setAttribute("data-batch", b.id);
    tr.appendChild(el("td", "", "#" + b.id));
    tr.appendChild(el("td", "", when(b.made)));
    tr.appendChild(el("td", "", b.entries));
    tr.appendChild(el("td", "", STATE[b.state] || b.state)).className = "h3a-state";
    var blk = el("td");
    if (b.height) {
      blk.appendChild(el("span", "", b.height));
      if (b.block) { blk.appendChild(el("span", "h3a-dim", " mined " + when(b.block.time_utc))); }
    } else { blk.textContent = "-"; }
    tr.appendChild(blk);
    var act = el("td", "h3a-act");
    if (b.state === "bitcoin") {
      var c = btn("Check the block", function () { checkOne(b.height); });
      c.setAttribute("data-check", b.height);
      act.appendChild(c);
    }
    act.appendChild(btn(S.open[b.id] ? "Hide" : "Details", function () { S.open[b.id] = !S.open[b.id]; draw(true); }, "h3a-quiet"));
    tr.appendChild(act);
    table.appendChild(tr);
    if (!S.open[b.id]) { return; }
    var dr = el("tr", "h3a-detail"), td = el("td");
    td.colSpan = 6;
    td.appendChild(el("div", "h3a-text", b.text));
    td.appendChild(fact("Merkle root (what was sent)", b.merkle_root, true));
    if (b.merkle_tree_name) { td.appendChild(fact("Merkle tree", b.merkle_tree_name, false)); }
    if (b.block) {
      td.appendChild(fact("Block " + b.block.height + " hash", b.block.hash, true));
      td.appendChild(fact("Checked", when(b.block.checked) + ", served by " + b.block.sources.join(" and ") +
        "; difficulty " + Number(b.block.difficulty).toLocaleString()));
    }
    var list = el("div", "h3a-proofs");
    b.proofs.forEach(function (p) {
      var line = el("div", "h3a-proof h3a-p-" + p.state);
      var where = p.calendar || p.source || "no calendar";
      line.appendChild(el("b", "", where));
      // A row no calendar got was made then, not sent
      var bits = [p.state + (p.again ? " (sent again)" : ""), (p.state === "unsent" ? "made " : "sent ") + when(p.sent)];
      if (p.height) { bits.push("block " + p.height); }
      if (p.note) { bits.push(p.note); }
      if (p.next_try) { bits.push("asks again about " + when(p.next_try)); }
      line.appendChild(d.createTextNode(" " + bits.join(" - ")));
      list.appendChild(line);
    });
    td.appendChild(list);
    if (b.proofs.some(function (p) { return p.state === "pending" || p.state === "bitcoin"; })) {
      var a = el("a", "h3a-link", "Download the proof (.ots)");
      a.href = "/api/logbook/anchors/" + b.id + "/ots";
      td.appendChild(a);
      td.appendChild(el("span", "h3a-dim", "  a standard OpenTimestamps file for the Merkle root above; OpenTimestamps tools read it."));
    }
    dr.appendChild(td);
    table.appendChild(dr);
  }

  function fact(label, value, mono) {
    var f = el("div", "h3a-fact");
    f.appendChild(el("span", "h3a-dim", label + ": "));
    f.appendChild(el(mono ? "code" : "span", "", value));
    return f;
  }

  function sources(st) {
    var box = el("div", "h3a-sources"), line = el("div", "h3a-fact");
    line.appendChild(el("span", "h3a-dim", "Block sources (contacted only when you press Check the block): "));
    line.appendChild(el("span", "", st.block_sources.join(", ") + (st.custom ? " (yours)" : " (the defaults)")));
    line.appendChild(btn("Change", function () { form.hidden = !form.hidden; }, "h3a-quiet"));
    box.appendChild(line);
    var form = el("form", "h3a-form");
    form.hidden = true;
    form.setAttribute("autocomplete", "off");
    var inputs = [0, 1, 2].map(function (i) {
      var inp = el("input", "h3a-in");
      inp.maxLength = 200;
      inp.placeholder = i === 0 ? "https://your-node.example/api" : "optional";
      inp.setAttribute("aria-label", "Block source " + (i + 1));
      inp.value = st.custom ? (st.block_sources[i] || "") : "";
      form.appendChild(inp);
      return inp;
    });
    var save = el("button", "h3a-btn", "Save");
    save.type = "submit";
    form.appendChild(save);
    form.appendChild(btn("Use the defaults", function () { setSources([]); }, "h3a-quiet"));
    form.appendChild(el("div", "h3a-dim", "An address of an Esplora-style API: blockstream.info/api and mempool.space/api are; so is " +
      "your own node's explorer. https, or http for a machine on your own network. Up to three; they must agree."));
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      setSources(inputs.map(function (i) { return i.value.trim(); }).filter(Boolean));
    });
    box.appendChild(form);
    return box;
  }

  function setSources(list) {
    busy(true);
    api("POST", "/api/logbook/anchors", { op: "set_sources", sources: list }).then(function (j) {
      busy(false);
      if (!j.ok) { say(j.error, true); return; }
      say("Block sources saved: " + j.settings.block_sources.join(", ") + ".");
      load(true);
    });
  }

  function askNow() {
    busy(true);
    say("Asking the calendars...");
    api("POST", "/api/logbook/anchors", { op: "ask_now" }).then(function (j) {
      busy(false);
      say(j.ok ? "Done: " + j.note + "." : j.error, !j.ok);
      load(true);
    });
  }

  function blockLine(j) {
    return "Block " + j.height + " checked: mined " + when(j.time_utc) + ", " + j.confirmations + " confirmations, hash " +
      j.hash + ", served by " + j.sources.join(" and ") + "." +
      (j.mismatched && j.mismatched.length ? " A proof of batch " + j.mismatched.join(", ") + " does NOT match it and was set aside." : "");
  }

  function checkOne(height) {
    busy(true);
    say("Fetching block " + height + "'s header...");
    api("POST", "/api/logbook/anchors", { op: "check_block", height: height }).then(function (j) {
      busy(false);
      say(j.ok ? blockLine(j) : j.error, !j.ok || (j.mismatched && j.mismatched.length > 0));
      load(true);
    });
  }

  function checkAll(heights) {
    var total = heights.length, done = 0;
    busy(true);
    (function next() {
      if (!heights.length) {
        busy(false);
        say(done + " of " + total + " blocks checked.");
        load(true);
        return;
      }
      var h = heights.shift();
      say("Checking block " + h + " (" + (done + 1) + " of " + total + ")...");
      api("POST", "/api/logbook/anchors", { op: "check_block", height: h }).then(function (j) {
        if (!j.ok) {
          busy(false);
          say("Stopped at block " + h + " (" + done + " of " + total + " checked): " + j.error, true);
          load(true);
          return;
        }
        done += 1;
        next();
      });
    })();
  }

  load();
})();

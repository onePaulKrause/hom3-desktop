/* HOM3 Studio page. ASCII-only.
 *
 * Draws /creator: your releases, one release with its files, the stamp
 * (one signed logbook entry, app/creator.py) and the proof kit; and the
 * releases you were sent, checked by this HOM3 (app/creator_received.py).
 * Talks only to this HOM3 (/api/creator/..., /api/session/unlock for the
 * signing key, /api/logbook/anchors for a block check you ask for)
 * and plays tracks through the app's one music player (HOM3Music, from
 * hom3_music.js). Server data is rendered with DOM nodes and textContent;
 * innerHTML only ever carries the fixed icons below. No storage.
 */
(function () {
  "use strict";
  var d = document;
  function $(id) { return d.getElementById(id); }
  if (!$("h3c-root")) { return; }
  function el(tag, cls, text) { var e = d.createElement(tag); if (cls) { e.className = cls; } if (text != null) { e.textContent = text; } return e; }
  function P(path) { return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="' + path + '"/></svg>'; }
  var I = {
    play: P("M8 5v14l11-7z"),
    eye: P("M12 5C6.5 5 2.7 9.2 1.5 12c1.2 2.8 5 7 10.5 7s9.3-4.2 10.5-7C21.3 9.2 17.5 5 12 5zm0 11.5A4.5 4.5 0 1 1 12 7.5a4.5 4.5 0 0 1 0 9zm0-7a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z"),
    up: P("M12 5l6 6h-4v8h-4v-8H6z"), down: P("M12 19l-6-6h4V5h4v8h4z"),
    trash: P("M6 7h12l-1 14H7zM9 3h6l1 2h4v2H4V5h4z"),
    open: P("M14 3h7v7h-2V6.4l-8.3 8.3-1.4-1.4L17.6 5H14zM5 5h6v2H7v10h10v-4h2v6H5z")
  };
  var KIND_MARK = { audio: "AUD", video: "VID", image: "IMG", text: "TXT" };
  function hue(s) { var h = 0; s = String(s || ""); for (var i = 0; i < s.length; i++) { h = (h * 31 + s.charCodeAt(i)) % 360; } return h; }
  function initials(s) {
    var w = String(s || "?").replace(/[^A-Za-z0-9 ]+/g, " ").trim().split(/\s+/);
    return ((w[0] || "?").charAt(0) + (w.length > 1 ? w[1].charAt(0) : (w[0] || "").charAt(1) || "")).toUpperCase();
  }
  function size(n) {
    n = +n || 0;
    if (n < 1024) { return n + " bytes"; }
    var u = ["KB", "MB", "GB"], i = -1;
    do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
    return (n < 10 ? n.toFixed(1) : Math.round(n)) + " " + u[i];
  }
  function when(ts) {
    if (!ts) { return ""; }
    try { return new Date(ts * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }); }
    catch (e) { return new Date(ts * 1000).toString(); }
  }
  function day(ts) {
    if (!ts) { return ""; }
    try { return new Date(ts * 1000).toLocaleDateString(undefined, { dateStyle: "medium" }); }
    catch (e) { return new Date(ts * 1000).toDateString(); }
  }
  function short(h) { return h ? String(h).slice(0, 12) + "..." + String(h).slice(-6) : ""; }
  function stem(name) { return String(name || "").replace(/\.[^.]+$/, ""); }
  function say(id, text, kind) { var o = $(id); if (!o) { return; } o.textContent = text || ""; o.className = "h3m-out" + (kind ? " h3m-" + kind : ""); }
  function api(url, body) {
    var opt = { credentials: "same-origin", cache: "no-store", headers: {} };
    if (body !== undefined) { opt.method = "POST"; opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
    return fetch(url, opt).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        j = j || {}; j._status = r.status;
        if (!r.ok) { j.ok = false; if (!j.error) { j.error = j.detail || ("request failed (" + r.status + ")"); } }
        return j;
      });
    }, function () { return { ok: false, error: "could not reach HOM3", _status: 0 }; });
  }
  function relUrl(path, id, name) {
    return path + encodeURIComponent(id) + (name != null ? "?name=" + encodeURIComponent(name) : "");
  }

  var R = { list: [], cur: null, check: null, busy: false };

  // -------------------------------------------------------------- home
  function card(r) {
    var a = el("div", "h3m-alb"); a.tabIndex = 0; a.setAttribute("role", "button");
    a.setAttribute("aria-label", "Open " + r.title);
    var cv = el("div", "h3m-cov", initials(r.title)); cv.style.setProperty("--h", hue(r.title));
    if (r.cover) {
      var img = d.createElement("img"); img.alt = ""; img.loading = "lazy"; img.src = relUrl("/api/creator/cover/", r.id);
      img.onerror = function () { img.remove(); };
      cv.textContent = ""; cv.appendChild(img);
    }
    if (r.stamped) { cv.appendChild(el("span", "h3c-seal", "STAMPED")); }
    a.appendChild(cv);
    a.appendChild(el("b", null, r.title));
    a.appendChild(el("small", null, [r.artist, r.stamped ? "stamped " + day(r.signed) : "draft",
      r.tracks.length ? r.tracks.length + " track" + (r.tracks.length === 1 ? "" : "s") : r.files + " file" + (r.files === 1 ? "" : "s")]
      .filter(Boolean).join(" \u00b7 ")));
    function open() { location.hash = "#r=" + r.id; }
    a.addEventListener("click", open);
    a.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    return a;
  }
  function renderList() {
    var g = $("h3c-list"); g.textContent = "";
    if (!R.list.length) {
      g.appendChild(el("div", "h3m-empty h3c-empty", "No releases yet. Give one a title above, add your files, and stamp it."));
      return;
    }
    R.list.forEach(function (r) { g.appendChild(card(r)); });
  }
  function loadList() {
    return api("/api/creator/releases").then(function (j) {
      if (!j.ok) { say("h3c-list-out", j.error, "bad"); return; }
      R.list = j.releases || [];
      if (j.damaged) { say("h3c-list-out", j.damaged + " release folder(s) in data\\creator could not be read; HOM3 leaves them as they are.", "bad"); }
      renderList();
    });
  }
  function showHome() {
    R.cur = null; R.check = null;
    $("h3c-rel").hidden = true; $("h3c-got").hidden = true; $("h3c-home").hidden = false;
    closeViewer();
    loadList(); loadGot();
  }

  // ----------------------------------------------------------- release
  function audioFiles() {
    return R.cur ? R.cur.files.filter(function (f) { return f.kind === "audio" && f.track && f.present; }) : [];
  }
  // A track with no art of its own shows the release's cover; the cover's
  // fingerprint goes on its address, so a new cover is never an old picture.
  function coverV(r) {
    var v = "";
    (r.files || []).forEach(function (f) { if (f.cover && f.present) { v = String(f.sha256 || "").slice(0, 12); } });
    return v;
  }
  function trackItems() {
    var r = R.cur, cv = coverV(r);
    return audioFiles().map(function (f) {
      var m = f.meta || {};
      return { kind: "track", id: f.track, title: m.title || stem(f.name), artist: m.artist || r.artist || "",
               album: m.album || r.title, duration: m.duration || 0, cover: m.cover ? true : (cv || false), file: f.name };
    });
  }
  function play(i, shuffle) {
    var M = window.HOM3Music, items = trackItems();
    if (!M) { say("h3c-play-out", "The music player did not load (static/js/hom3_music.js). Reload the page.", "bad"); return; }
    if (!items.length) { say("h3c-play-out", "This release has no tracks to play yet.", "bad"); return; }
    M.setShuffle(!!shuffle);
    M.playList(items, shuffle ? Math.floor(Math.random() * items.length) : (i || 0),
               { kind: "release", id: R.cur.id, name: R.cur.title });
    say("h3c-play-out", "");
  }
  function fileState(name) {
    if (!R.check || !R.check.files) { return null; }
    for (var i = 0; i < R.check.files.length; i++) { if (R.check.files[i].name === name) { return R.check.files[i].state; } }
    return null;
  }
  function miniBtn(icon, label, fn) {
    var b = el("button", "h3m-mini"); b.type = "button"; b.innerHTML = I[icon]; b.title = label;
    b.setAttribute("aria-label", label);
    b.addEventListener("click", function (e) { e.stopPropagation(); fn(b); });
    return b;
  }
  function fileRow(f, i, n, draft) {
    var r = el("div", "h3m-row h3c-file"); r.setAttribute("data-name", f.name);
    var badge = el("div", "h3m-thumb h3c-kind", KIND_MARK[f.kind] || "?"); badge.style.setProperty("--h", hue(f.kind));
    r.appendChild(badge);
    var meta = el("div", "h3c-fmeta");
    var top = el("div", "h3m-t", (f.cover ? "Cover: " : "") + f.name);
    meta.appendChild(top);
    var sub = el("div", "h3m-a h3c-fsub");
    sub.appendChild(d.createTextNode(size(f.size) + " \u00b7 SHA-256 "));
    var code = el("code", "h3c-sha", short(f.sha256)); code.title = f.sha256;
    sub.appendChild(code);
    meta.appendChild(sub);
    if (!f.present) { meta.appendChild(el("div", "h3c-warn", "missing from the release's folder")); }
    if (f.note) { meta.appendChild(el("div", "h3c-warn", "This picture " + f.note + ".")); }
    var st = fileState(f.name);
    if (st) {
      var s = el("div", "h3c-fstate h3c-" + (st === "matches" ? "ok" : "bad"),
                 st === "matches" ? "matches its fingerprint" : st === "changed" ? "CHANGED since it was added" : "MISSING");
      meta.appendChild(s);
    }
    r.appendChild(meta);
    var acts = el("div", "h3m-acts");
    if (f.kind === "audio" && f.track && f.present) {
      var k = audioFiles().indexOf(f);
      acts.appendChild(miniBtn("play", "Play from here", function () { play(k, false); }));
    } else if (f.present && (f.kind === "video" || f.kind === "image")) {
      acts.appendChild(miniBtn("eye", f.kind === "video" ? "Watch" : "View", function () { openViewer(f); }));
    } else if (f.present && f.kind === "text") {
      if (/\.pdf$/i.test(f.name)) {
        var a = el("a", "h3m-mini h3c-alink"); a.innerHTML = I.open; a.title = "Open"; a.setAttribute("aria-label", "Open " + f.name);
        a.href = relUrl("/api/creator/file/", R.cur.id, f.name); a.target = "_blank"; a.rel = "noopener";
        acts.appendChild(a);
      } else {
        acts.appendChild(miniBtn("eye", "Read", function () { openViewer(f); }));
      }
    }
    if (draft) {
      var up = miniBtn("up", "Move up", function () { moveFile(f.name, i - 1); });
      var dn = miniBtn("down", "Move down", function () { moveFile(f.name, i + 1); });
      up.disabled = i === 0; dn.disabled = i === n - 1;
      acts.appendChild(up); acts.appendChild(dn);
      acts.appendChild(miniBtn("trash", "Remove from the release", function () { removeFile(f.name); }));
    }
    r.appendChild(acts);
    return r;
  }
  function renderRel() {
    var r = R.cur;
    if (!r) { return; }
    var stamped = !!r.stamp, draft = !stamped;
    $("h3c-home").hidden = true; $("h3c-got").hidden = true; $("h3c-rel").hidden = false;
    $("h3c-state").textContent = stamped ? "STAMPED" : "DRAFT";
    var cv = $("h3c-cover"); cv.textContent = ""; cv.style.setProperty("--h", hue(r.title));
    var coverFile = null;
    r.files.forEach(function (f) { if (f.cover) { coverFile = f; } });
    if (coverFile && coverFile.present) {
      var img = d.createElement("img"); img.alt = "Cover of " + r.title;
      img.src = relUrl("/api/creator/cover/", r.id) + "?v=" + encodeURIComponent(coverFile.sha256.slice(0, 12));
      img.onerror = function () { img.remove(); cv.textContent = initials(r.title); };
      cv.appendChild(img);
    } else { cv.textContent = initials(r.title); }
    $("h3c-kicker").textContent = stamped ? "Stamped " + when(r.stamp.signed) + " \u00b7 logbook entry no. " + r.stamp.entry
                                          : "Draft \u00b7 not stamped yet";
    $("h3c-title").textContent = r.title;
    $("h3c-artist").textContent = r.artist || "";
    $("h3c-notes").textContent = r.notes || "";
    $("h3c-notes").hidden = !r.notes;
    var nTracks = audioFiles().length;
    $("h3c-play").disabled = $("h3c-shuffle").disabled = !nTracks;
    $("h3c-edit").hidden = !draft;
    $("h3c-stampbox").hidden = !draft;
    $("h3c-stamp").disabled = !r.files.length || R.busy;
    $("h3c-proof").hidden = !stamped;
    $("h3c-delete").textContent = stamped ? "Remove this release from HOM3" : "Delete this draft";
    $("h3c-files-h").textContent = "FILES (" + r.files.length + (r.files.length ? ", " + size(r.bytes) : "") + ")";
    var box = $("h3c-files"); box.textContent = "";
    if (!r.files.length) {
      box.appendChild(el("div", "h3m-empty", draft ? "No files yet. Add your tracks, and anything else that belongs to this release." : "No files."));
    }
    r.files.forEach(function (f, i) { box.appendChild(fileRow(f, i, r.files.length, draft)); });
    if (stamped) { renderFacts(); }
  }
  function fillEdit() {
    var r = R.cur;
    $("h3c-e-title").value = r.title || ""; $("h3c-e-artist").value = r.artist || ""; $("h3c-e-notes").value = r.notes || "";
  }
  function openRel(id) {
    say("h3c-rel-out", ""); say("h3c-stamp-out", ""); say("h3c-up-out", ""); say("h3c-edit-out", ""); say("h3c-proof-out", "");
    $("h3c-unlock").hidden = true; closeViewer();
    return api(relUrl("/api/creator/releases/", id)).then(function (j) {
      if (!j.ok) { location.hash = ""; say("h3c-list-out", j.error, "bad"); return; }
      R.cur = j.release; R.check = null;
      fillEdit(); renderRel();
      if (R.cur.stamp) { runCheck(); }
    });
  }
  function take(j, out) {
    if (!j.ok) { say(out, j.error, "bad"); return false; }
    if (j.release) { R.cur = j.release; renderRel(); }
    return true;
  }

  // -------------------------------------------------------------- viewer
  function closeViewer() {
    ["h3c-viewer", "h3c-got-viewer"].forEach(function (id) {
      var v = $(id);
      Array.prototype.forEach.call(v.querySelectorAll("video"), function (x) { try { x.pause(); } catch (e) {} });
      v.textContent = ""; v.hidden = true;
    });
  }
  function openViewer(f, got) {           // got: a file of a release you were sent
    closeViewer();
    var v = $(got ? "h3c-got-viewer" : "h3c-viewer"); v.hidden = false;
    var bar = el("div", "h3m-bar"); bar.appendChild(el("b", null, f.name));
    var x = el("button", "h3m-pillbtn", "Close"); x.type = "button"; x.addEventListener("click", closeViewer);
    bar.appendChild(x); v.appendChild(bar);
    var src = got ? gotUrl("file", G.cur.id, f.name) : relUrl("/api/creator/file/", R.cur.id, f.name);
    if (f.kind === "video") {
      var vid = d.createElement("video"); vid.controls = true; vid.preload = "metadata"; vid.src = src; vid.className = "h3c-media";
      vid.addEventListener("play", function () {          // one sound at a time
        var M = window.HOM3Music;
        try { if (M && M.state().playing) { M.pause(); } } catch (e) {}
      });
      v.appendChild(vid);
    } else if (f.kind === "image") {
      var img = d.createElement("img"); img.src = src; img.alt = f.name; img.className = "h3c-media"; v.appendChild(img);
    } else {
      var pre = el("pre", "h3c-text", "Loading..."); v.appendChild(pre);
      api(got ? gotUrl("text", G.cur.id, f.name) : relUrl("/api/creator/text/", R.cur.id, f.name)).then(function (j) {
        pre.textContent = j.ok ? (j.text + (j.more ? "\n\n[the first 64 KB; the whole file is in the release]" : "")) : j.error;
      });
    }
    try { v.scrollIntoView({ block: "nearest" }); } catch (e) {}
  }

  // ---------------------------------------------------------- the stamp
  function fact(k, v, mark) {
    var row = el("div", "h3c-fact" + (mark ? " h3c-" + mark : ""));
    row.appendChild(el("span", "h3c-k", k));
    var val = el("span", "h3c-v");
    if (typeof v === "string") { val.textContent = v; } else { val.appendChild(v); }
    row.appendChild(val);
    return row;
  }
  // The root identity, with what it says, as one fact row
  function rootFact(root, says) {
    var v = el("span");
    v.appendChild(el("code", "h3c-key", root));
    v.appendChild(d.createTextNode(" (" + says + ")"));
    return fact("Root", v, "ok");
  }
  function kitReady(c) {
    return !!(c && c.entry && c.signature && c.signature.ok && c.entry.same_as_release && c.files_ok);
  }
  function renderFacts() {
    var box = $("h3c-facts"), c = R.check, r = R.cur;
    box.textContent = "";
    var kit = $("h3c-kit");
    kit.href = relUrl("/api/creator/kit/", r.id);
    if (!c) { box.appendChild(el("div", "h3m-note", "Checking the stamp...")); kit.setAttribute("aria-disabled", "true"); return; }
    if (!c.entry) {
      box.appendChild(fact("Logbook entry", (c.signature && c.signature.why) || "not found", "bad"));
      kit.setAttribute("aria-disabled", "true");
      return;
    }
    var e = c.entry;
    box.appendChild(fact("Logbook entry", "no. " + e.number));
    box.appendChild(fact("Signed", when(e.signed) + "  (" + e.signed_utc + ")"));
    var key = el("span");
    key.appendChild(d.createTextNode((e.key_name ? e.key_name + " \u00b7 " : "") + "Ed25519 public key "));
    var kc = el("code", "h3c-key", e.key); key.appendChild(kc);
    var cp = el("button", "h3m-link h3c-copy", "copy"); cp.type = "button";
    cp.addEventListener("click", function () {
      function done() { cp.textContent = "copied"; setTimeout(function () { cp.textContent = "copy"; }, 1500); }
      try { navigator.clipboard.writeText(e.key).then(done, function () {}); } catch (x) {}
    });
    key.appendChild(d.createTextNode(" ")); key.appendChild(cp);
    box.appendChild(fact("Signing key", key));
    // A key that signs twice (Ed25519 and ML-DSA-87); the words come from the server
    box.appendChild(fact("Signature", c.signature.ok ? "checks out (" + (c.signature["with"] || "Ed25519") + ", checked just now)" : "DOES NOT CHECK OUT: " + c.signature.why,
                         c.signature.ok ? "ok" : "bad"));
    if (c.post_quantum && c.post_quantum.fingerprint) {
      box.appendChild(fact("Identity", el("code", "h3c-key", c.post_quantum.fingerprint)));
    }
    // The root (three keys from your 24 words) that certifies this key
    if (c.post_quantum && c.post_quantum.root) {
      box.appendChild(rootFact(c.post_quantum.root, "your root certifies this key"));
    }
    box.appendChild(fact("Entry and release", e.same_as_release ? "the entry names exactly these files, title, artist and notes"
                                                                : "THE ENTRY AND THIS RELEASE DIFFER", e.same_as_release ? "ok" : "bad"));
    var bad = c.files.filter(function (f) { return f.state !== "matches"; });
    box.appendChild(fact("Files", bad.length ? bad.length + " of " + c.files.length + " no longer match (marked below)"
                                             : "all " + c.files.length + " match their fingerprints", bad.length ? "bad" : "ok"));
    var ch = c.chain || {};
    box.appendChild(fact("Chain", (ch.text || "") + (ch.next ? "; entry no. " + ch.next + " links to this one" : ""),
                         ch.ok === true ? "ok" : ch.ok === false ? "bad" : ""));
    var an = c.anchor || {};
    var anOk = { checked: 1, bitcoin: 1, sent: 1, confirmed: 1 };
    box.appendChild(fact("Anchor", an.text || "", an.state === "mismatch" ? "bad" : anOk[an.state] ? "ok" : "wait"));
    // The Bitcoin block the calendars' proof ends at. HOM3 checks the
    // block only when asked: this button, or the Audit page.
    if (an.state === "checked" && an.block) {
      box.appendChild(fact("Bitcoin", "block " + an.block.height + ", mined " + when(an.block.time) + "  (" + an.block.time_utc +
        "). The entry existed by then. Block hash " + an.block.hash, "ok"));
    } else if (an.state === "bitcoin" && an.block_height) {
      var bt = el("span");
      bt.appendChild(d.createTextNode("block " + an.block_height + ", by the calendars' proof; not checked by HOM3 yet. "));
      var cb = el("button", "h3m-pillbtn", "Check the block"); cb.type = "button"; cb.id = "h3c-checkblock";
      cb.title = "Fetches this one block's header from the block sources (Audit page) and checks its proof-of-work and Merkle root";
      cb.addEventListener("click", function () { checkBlock(an.block_height, cb); });
      bt.appendChild(cb);
      box.appendChild(fact("Bitcoin", bt, "wait"));
    }
    var fp = el("code", "h3c-sha", e.entry_sha256); fp.title = "SHA-256 of the whole signed entry: what the next entry links to";
    box.appendChild(fact("Entry fingerprint", fp));
    if (kitReady(c)) { kit.removeAttribute("aria-disabled"); }
    else { kit.setAttribute("aria-disabled", "true"); }
    renderFiles();
  }
  function checkBlock(height, button) {
    button.disabled = true;
    say("h3c-proof-out", "Fetching block " + height + "'s header...");
    api("/api/logbook/anchors", { op: "check_block", height: height }).then(function (j) {
      button.disabled = false;
      if (!j.ok) { say("h3c-proof-out", j.error || "The block could not be checked.", "bad"); return; }
      var bad = j.mismatched && j.mismatched.length;
      say("h3c-proof-out", "Block " + j.height + " checked: " + j.confirmations + " confirmations, served by " +
        j.sources.join(" and ") + "." + (bad ? " The proof does NOT match that block and was set aside." : ""), bad ? "bad" : "good");
      var id = R.cur && R.cur.id;
      api(relUrl("/api/creator/releases/", id) + "/check", {}).then(function (k) {
        if (R.cur && R.cur.id === id && k.ok) { R.check = k.check; renderFacts(); }
      });
    });
  }
  function renderFiles() {
    var r = R.cur, box = $("h3c-files"), draft = !r.stamp;
    box.textContent = "";
    r.files.forEach(function (f, i) { box.appendChild(fileRow(f, i, r.files.length, draft)); });
  }
  function runCheck() {
    var id = R.cur.id;
    R.check = null; renderFacts(); say("h3c-proof-out", "");
    return api(relUrl("/api/creator/releases/", id) + "/check", {}).then(function (j) {
      if (!R.cur || R.cur.id !== id) { return; }
      if (!j.ok) { say("h3c-proof-out", j.error, "bad"); return; }
      R.check = j.check; renderFacts();
    });
  }
  function stamp() {
    if (R.busy || !R.cur) { return; }
    R.busy = true; $("h3c-stamp").disabled = true;
    say("h3c-stamp-out", "Reading every file and signing the entry...");
    api("/api/creator/releases", { op: "stamp", id: R.cur.id }).then(function (j) {
      R.busy = false;
      if (j._status === 423 || j.locked) {
        $("h3c-unlock").hidden = false; $("h3c-stamp").disabled = false;
        say("h3c-stamp-out", "Your signing key is locked for this session. Type your PIN to unlock it; HOM3 then stamps.", "bad");
        try { $("h3c-pin").focus(); } catch (e) {}
        return;
      }
      if (!take(j, "h3c-stamp-out")) { $("h3c-stamp").disabled = false; return; }
      $("h3c-unlock").hidden = true;
      say("h3c-stamp-out", "");
      say("h3c-proof-out", "Stamped: logbook entry no. " + R.cur.stamp.entry + ".", "good");
      runCheck();
    });
  }
  function unlock(e) {
    e.preventDefault();
    var pin = $("h3c-pin").value;
    if (!pin) { return; }
    say("h3c-stamp-out", "Unlocking...");
    api("/api/session/unlock", { pin: pin }).then(function (j) {
      $("h3c-pin").value = "";
      if (j._status === 200) { stamp(); return; }
      var msg = j.error || "the key did not unlock";
      if (j._status === 404) { msg += " (Settings > SIGNING KEY makes one.)"; }
      say("h3c-stamp-out", msg, "bad");
    });
  }

  // -------------------------------------------------------------- edits
  function moveFile(name, to) {
    api("/api/creator/releases", { op: "move_file", id: R.cur.id, name: name, to: to }).then(function (j) { take(j, "h3c-up-out"); });
  }
  function removeFile(name) {
    if (!window.confirm("Remove \"" + name + "\" from this release? The file is deleted from data\\creator.")) { return; }
    api("/api/creator/releases", { op: "remove_file", id: R.cur.id, name: name }).then(function (j) {
      if (take(j, "h3c-up-out")) { say("h3c-up-out", "Removed " + name + ".", "good"); }
    });
  }
  function send(file, cover, onprog) {
    return new Promise(function (ok) {
      var x = new XMLHttpRequest();
      x.open("POST", "/api/creator/upload?release=" + encodeURIComponent(R.cur.id) + "&name=" + encodeURIComponent(file.name) + (cover ? "&cover=1" : ""));
      x.setRequestHeader("Content-Type", "application/octet-stream");
      if (x.upload) { x.upload.onprogress = function (e) { if (e.lengthComputable && e.total) { onprog(e.loaded / e.total); } }; }
      x.onload = function () {
        var j = {};
        try { j = JSON.parse(x.responseText) || {}; } catch (e) { j = {}; }
        if (x.status !== 200) { j.ok = false; if (!j.error) { j.error = j.detail || "the upload failed (" + x.status + ")"; } }
        ok(j);
      };
      x.onerror = function () { ok({ ok: false, error: "could not reach HOM3" }); };
      x.send(file);
    });
  }
  function upload(files, cover) {
    files = Array.prototype.slice.call(files || []);
    if (!files.length || !R.cur || R.cur.stamp || R.busy) { return; }
    R.busy = true; $("h3c-stamp").disabled = true;
    var done = 0, errs = [], i = 0;
    function next() {
      if (i >= files.length) {
        R.busy = false; renderRel();
        if (errs.length) { say("h3c-up-out", (done ? "Added " + done + ". " : "") + errs.join(" \u00b7 "), "bad"); }
        else { say("h3c-up-out", cover ? "Cover set." : "Added " + done + " file" + (done === 1 ? "" : "s") + ".", "good"); }
        return;
      }
      var f = files[i++], label = (files.length > 1 ? "Adding " + i + " of " + files.length + ": " : "Adding ") + f.name;
      say("h3c-up-out", label + "...");
      send(f, cover, function (p) { say("h3c-up-out", label + " -- " + Math.round(p * 100) + "%"); }).then(function (j) {
        if (j.ok && j.release) { R.cur = j.release; done++; renderRel(); }
        else { errs.push(f.name + ": " + (j.error || "not added")); }
        next();
      });
    }
    next();
  }

  // ------------------------------------------- releases you were sent
  // A proof kit someone gave you: HOM3 checks it with its own checker and
  // keeps it only when everything checks (app/creator_received.py).
  var G = { list: [], cur: null, busy: false };
  var DOT = " " + String.fromCharCode(183) + " ";
  function gotUrl(what, id, name) {
    return "/api/creator/received/" + what + "/" + encodeURIComponent(id) + (name != null ? "?name=" + encodeURIComponent(name) : "");
  }
  function gotCard(r) {
    var a = el("div", "h3m-alb"); a.tabIndex = 0; a.setAttribute("role", "button");
    a.setAttribute("aria-label", "Open " + r.title);
    var cv = el("div", "h3m-cov", initials(r.title)); cv.style.setProperty("--h", hue(r.title));
    if (r.cover) {
      var img = d.createElement("img"); img.alt = ""; img.loading = "lazy"; img.src = gotUrl("cover", r.id);
      img.onerror = function () { img.remove(); };
      cv.textContent = ""; cv.appendChild(img);
    }
    cv.appendChild(el("span", "h3c-seal", "RECEIVED"));
    a.appendChild(cv);
    a.appendChild(el("b", null, r.title || "(no title)"));
    a.appendChild(el("small", null, [r.artist, r.key_label ? "key: " + r.key_label : "key " + String(r.key).slice(0, 8) + "...",
      "signed " + day(r.signed)].filter(Boolean).join(DOT)));
    function open() { location.hash = "#x=" + r.id; }
    a.addEventListener("click", open);
    a.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    return a;
  }
  function renderGotList() {
    var g = $("h3c-got-list"); g.textContent = "";
    G.list.forEach(function (r) { g.appendChild(gotCard(r)); });
  }
  function loadGot() {
    return api("/api/creator/received").then(function (j) {
      if (!j.ok) { say("h3c-got-list-out", j.error, "bad"); return; }
      G.list = j.received || [];
      if (j.damaged) { say("h3c-got-list-out", j.damaged + " folder(s) in data\\received could not be read; HOM3 leaves them as they are.", "bad"); }
      renderGotList();
    });
  }
  function showProblems(j) {
    var box = $("h3c-got-bad"); box.textContent = ""; box.hidden = false;
    var c = j.claims || {};
    box.appendChild(el("b", null, "NOT KEPT: this kit does not check out."));
    var ul = el("ul");
    (j.problems || []).forEach(function (p) { ul.appendChild(el("li", null, p)); });
    box.appendChild(ul);
    (j.notes || []).forEach(function (n) { box.appendChild(el("div", "h3m-note", n)); });
    box.appendChild(el("div", "h3m-note", "The zip calls itself \"" + (c.title || "") + "\"" + (c.artist ? " by " + c.artist : "") +
      ". Since it does not check out, that is only what the zip says. Nothing from it was kept."));
  }
  function sendKit(file) {
    if (!file || G.busy) { return; }
    if (!/\.zip$/i.test(file.name)) { say("h3c-got-out", "A proof kit is a .zip file: the one \"Download the proof kit\" gives.", "bad"); return; }
    G.busy = true; $("h3c-got-bad").hidden = true;
    say("h3c-got-out", "Sending " + file.name + " to this HOM3...");
    var x = new XMLHttpRequest();
    x.open("POST", "/api/creator/upload/received?name=" + encodeURIComponent(file.name));
    x.setRequestHeader("Content-Type", "application/octet-stream");
    if (x.upload) {
      x.upload.onprogress = function (e) {
        if (e.lengthComputable && e.total) {
          var p = Math.round(100 * e.loaded / e.total);
          say("h3c-got-out", p < 100 ? "Sending " + file.name + " -- " + p + "%" : "Opening the kit and checking every file...");
        }
      };
    }
    function done(j) {
      G.busy = false;
      if (!j.ok) { say("h3c-got-out", j.error || "The kit was not taken.", "bad"); return; }
      if (!j.kept) { say("h3c-got-out", ""); showProblems(j); return; }
      say("h3c-got-out", (j.again ? "HOM3 already had this release; the kit checks out and replaced the copy. " : "Checks out, and kept. ") +
        "Opening it...", "good");
      G.cur = j.release;
      if (location.hash === "#x=" + j.id) { renderGot(); } else { location.hash = "#x=" + j.id; }
    }
    x.onload = function () {
      var j = {};
      try { j = JSON.parse(x.responseText) || {}; } catch (e) { j = {}; }
      if (x.status !== 200) { j.ok = false; if (!j.error) { j.error = j.detail || "the kit was not taken (" + x.status + ")"; } }
      done(j);
    };
    x.onerror = function () { done({ ok: false, error: "could not reach HOM3" }); };
    x.send(file);
  }
  function gotTracks() {
    var r = G.cur, cv = "";
    if (!r) { return []; }
    r.files.forEach(function (f) { if (f.cover && f.present) { cv = String(f.sha256 || "").slice(0, 12); } });
    return r.files.filter(function (f) { return f.kind === "audio" && f.track && f.present; }).map(function (f) {
      var m = f.meta || {};
      return { kind: "track", id: f.track, title: m.title || stem(f.name), artist: m.artist || r.artist || "",
               album: m.album || r.title, duration: m.duration || 0, cover: m.cover ? true : (cv || false), file: f.name };
    });
  }
  function gotPlay(i, shuffle) {
    var M = window.HOM3Music, items = gotTracks();
    if (!M) { say("h3c-got-play-out", "The music player did not load (static/js/hom3_music.js). Reload the page.", "bad"); return; }
    if (!items.length) { say("h3c-got-play-out", "This release has no tracks to play.", "bad"); return; }
    M.setShuffle(!!shuffle);
    M.playList(items, shuffle ? Math.floor(Math.random() * items.length) : (i || 0), { kind: "release", id: G.cur.id, name: G.cur.title });
    say("h3c-got-play-out", "");
  }
  function gotFileRow(f) {
    var r = el("div", "h3m-row h3c-file"); r.setAttribute("data-name", f.name);
    var badge = el("div", "h3m-thumb h3c-kind", KIND_MARK[f.kind] || "?"); badge.style.setProperty("--h", hue(f.kind));
    r.appendChild(badge);
    var meta = el("div", "h3c-fmeta");
    meta.appendChild(el("div", "h3m-t", (f.cover ? "Cover: " : "") + f.name));
    var sub = el("div", "h3m-a h3c-fsub");
    sub.appendChild(d.createTextNode(size(f.size) + DOT + "SHA-256 "));
    var code = el("code", "h3c-sha", short(f.sha256)); code.title = f.sha256;
    sub.appendChild(code); meta.appendChild(sub);
    if (!f.present) { meta.appendChild(el("div", "h3c-fstate h3c-bad", "MISSING from data\\received")); }
    r.appendChild(meta);
    var acts = el("div", "h3m-acts");
    if (f.present && f.kind === "audio" && f.track) {
      acts.appendChild(miniBtn("play", "Play from here", function () {
        var ts = gotTracks(), k = 0;
        ts.forEach(function (t, i) { if (t.id === f.track) { k = i; } });
        gotPlay(k, false);
      }));
    } else if (f.present && (f.kind === "video" || f.kind === "image")) {
      acts.appendChild(miniBtn("eye", f.kind === "video" ? "Watch" : "View", function () { openViewer(f, true); }));
    } else if (f.present && f.kind === "text" && !/\.pdf$/i.test(f.name)) {
      acts.appendChild(miniBtn("eye", "Read", function () { openViewer(f, true); }));
    }
    if (f.present) {
      var a = el("a", "h3m-mini h3c-alink"); a.innerHTML = I.down; a.title = "Save a copy"; a.setAttribute("aria-label", "Save a copy of " + f.name);
      a.href = gotUrl("file", G.cur.id, f.name) + "&download=1";
      acts.appendChild(a);
    }
    r.appendChild(acts);
    return r;
  }
  function gotFacts() {
    var r = G.cur, c = r.check, box = $("h3c-got-facts");
    box.textContent = "";
    if (!c) { box.appendChild(el("div", "h3m-note", "Checking...")); return; }
    box.appendChild(fact("Check", c.ok ? "everything checks out (checked just now, by this HOM3's own checker)" : "DOES NOT CHECK OUT", c.ok ? "ok" : "bad"));
    (c.problems || []).forEach(function (p) { box.appendChild(fact("Problem", p, "bad")); });
    box.appendChild(fact("Signed", when(r.signed) + "  (" + r.signed_utc + ", the signing device's clock)"));
    var key = el("span");
    key.appendChild(d.createTextNode("Ed25519 public key "));
    key.appendChild(el("code", "h3c-key", r.key));
    var cp = el("button", "h3m-link h3c-copy", "copy"); cp.type = "button";
    cp.addEventListener("click", function () {
      function ok() { cp.textContent = "copied"; setTimeout(function () { cp.textContent = "copy"; }, 1500); }
      try { navigator.clipboard.writeText(r.key).then(ok, function () {}); } catch (x) {}
    });
    key.appendChild(d.createTextNode(" ")); key.appendChild(cp);
    box.appendChild(fact("Signing key", key));
    box.appendChild(fact("Whose key", r.key_yours ? "a key of this HOM3: it has signed entries in your own logbook"
      : r.key_label ? "you named it: " + r.key_label
      : "not a key you have named. The check does not say who holds it: match it against a key the maker published.",
      r.key_yours || r.key_label ? "ok" : "wait"));
    box.appendChild(fact("Signature", c.signature ? "checks out (" + (c.post_quantum ? "Ed25519 and ML-DSA-87" : "Ed25519") + ", checked with " + (c.how || "this HOM3") + ")" : "DOES NOT CHECK OUT", c.signature ? "ok" : "bad"));
    if (c.post_quantum && c.post_quantum.fingerprint) {
      box.appendChild(fact("Identity", el("code", "h3c-key", c.post_quantum.fingerprint)));
    }
    // The maker's root certifies this key (its certificate is in the kit and checks)
    if (c.post_quantum && c.post_quantum.root) {
      box.appendChild(rootFact(c.post_quantum.root, "the maker's root certifies this key: match it against the root identity the maker published"));
    }
    box.appendChild(fact("Files", c.files_ok === c.files ? "all " + c.files + " match the fingerprints in the signed entry"
      : c.files_ok + " of " + c.files + " match the signed entry", c.files_ok === c.files ? "ok" : "bad"));
    box.appendChild(fact("Anchor", c.anchor ? "the entry is in anchor batch " + c.anchor.batch + " of the maker's logbook: its path to the batch's fingerprint holds"
      : "no anchor in this kit: it was made before the entry went into an anchor batch", c.anchor ? "ok" : "wait"));
    (c.bitcoin || []).forEach(function (b) {
      if (b.looked && b.looked.match) {
        box.appendChild(fact("Bitcoin", "block " + b.height + ", mined " + when(b.looked.time) + "  (" + b.looked.time_utc + "). HOM3 looked the block up (" +
          (b.looked.sources || []).join(" and ") + ", " + b.looked.checked_utc + "): the kit's proof ends in it. The entry existed by then. Block hash " + b.looked.hash, "ok"));
        return;
      }
      if (b.looked) {
        box.appendChild(fact("Bitcoin", "block " + b.height + ": the block at that height (hash " + b.looked.hash + ") does NOT hold what this kit's proof ends at. " +
          "The kit's Bitcoin date is not to be relied on.", "bad"));
        return;
      }
      var bt = el("span");
      bt.appendChild(d.createTextNode("block " + b.height + (b.in_kit ? ", mined " + when(b.time) + " by the header in the kit (its proof-of-work holds at Bitcoin's difficulty)"
        : ", by the proof in the kit") + "; not looked up by HOM3. "));
      var cb = el("button", "h3m-pillbtn h3c-gotblock", "Check the block"); cb.type = "button";
      cb.title = "Fetches this one block's header from the block sources (Audit page) and compares it with the kit's proof";
      cb.addEventListener("click", function () { gotBlock(b.height, cb); });
      bt.appendChild(cb);
      box.appendChild(fact("Bitcoin", bt, "wait"));
    });
    if (c.anchor && !(c.bitcoin || []).length) {
      box.appendChild(fact("Bitcoin", "no Bitcoin proof in this kit: the anchor had not reached a block when it was made. A kit made later carries it.", "wait"));
    }
    var fp = el("code", "h3c-sha", r.entry_sha256); fp.title = "SHA-256 of the whole signed entry";
    box.appendChild(fact("Entry fingerprint", fp));
    box.appendChild(fact("Received", when(r.got) + (r.kit ? "  (" + r.kit + ")" : "")));
    (c.notes || []).forEach(function (n) { box.appendChild(fact("Note", n)); });
  }
  function gotBlock(height, button) {
    var id = G.cur.id;
    button.disabled = true;
    say("h3c-got-facts-out", "Fetching block " + height + "'s header...");
    api("/api/creator/received/block", { id: id, height: height }).then(function (j) {
      button.disabled = false;
      if (!j.ok) { say("h3c-got-facts-out", j.error || "The block could not be checked.", "bad"); return; }
      if (G.cur && G.cur.id === id) { G.cur = j.release; renderGot(); }
      say("h3c-got-facts-out", "Block " + j.block.height + " looked up: " + j.block.confirmations + " confirmations, served by " + j.block.sources.join(" and ") + "." +
        (j.block.match ? " The kit's proof ends in it." : " The kit's proof does NOT end in that block."), j.block.match ? "good" : "bad");
    });
  }
  function renderGot() {
    var r = G.cur;
    if (!r) { return; }
    $("h3c-home").hidden = true; $("h3c-rel").hidden = true; $("h3c-got").hidden = false;
    var ok = r.check ? r.check.ok : null;
    $("h3c-got-state").textContent = ok === null ? "RECEIVED" : ok ? "RECEIVED" + DOT + "CHECKS OUT" : "DOES NOT CHECK OUT";
    var cv = $("h3c-got-cover"); cv.textContent = ""; cv.style.setProperty("--h", hue(r.title));
    var coverFile = null;
    r.files.forEach(function (f) { if (f.cover) { coverFile = f; } });
    if (coverFile && coverFile.present) {
      var img = d.createElement("img"); img.alt = "Cover of " + r.title;
      img.src = gotUrl("cover", r.id) + "?v=" + encodeURIComponent(coverFile.sha256.slice(0, 12));
      img.onerror = function () { img.remove(); cv.textContent = initials(r.title); };
      cv.appendChild(img);
    } else { cv.textContent = initials(r.title); }
    $("h3c-got-kicker").textContent = "Received " + when(r.got) + DOT + "signed " + when(r.signed);
    $("h3c-got-title").textContent = r.title || "(no title)";
    $("h3c-got-artist").textContent = r.artist || "";
    $("h3c-got-notes").textContent = r.notes || ""; $("h3c-got-notes").hidden = !r.notes;
    var n = gotTracks().length;
    $("h3c-got-play").disabled = $("h3c-got-shuffle").disabled = !n;
    $("h3c-got-keyname").value = r.key_label || "";
    $("h3c-got-files-h").textContent = "FILES (" + r.files.length + ", " + size(r.bytes) + ")";
    var box = $("h3c-got-files"); box.textContent = "";
    r.files.forEach(function (f) { box.appendChild(gotFileRow(f)); });
    gotFacts();
  }
  function openGot(id) {
    say("h3c-got-rel-out", ""); say("h3c-got-facts-out", ""); say("h3c-got-play-out", ""); closeViewer();
    if (G.cur && G.cur.id === id && G.cur.check) { renderGot(); return Promise.resolve(); }
    return api("/api/creator/received/" + encodeURIComponent(id)).then(function (j) {
      if (!j.ok) { location.hash = ""; say("h3c-got-list-out", j.error, "bad"); return; }
      G.cur = j.release; renderGot();
    });
  }
  function wireGot() {
    $("h3c-got-add").addEventListener("change", function () { sendKit(this.files && this.files[0]); this.value = ""; });
    var drop = $("h3c-got-drop");
    ["dragenter", "dragover"].forEach(function (t) { drop.addEventListener(t, function (e) { e.preventDefault(); drop.classList.add("h3m-hot"); }); });
    ["dragleave", "drop"].forEach(function (t) { drop.addEventListener(t, function (e) { e.preventDefault(); drop.classList.remove("h3m-hot"); }); });
    drop.addEventListener("drop", function (e) { if (e.dataTransfer && e.dataTransfer.files) { sendKit(e.dataTransfer.files[0]); } });
    $("h3c-got-back").addEventListener("click", function () { location.hash = ""; });
    $("h3c-got-play").addEventListener("click", function () { gotPlay(0, false); });
    $("h3c-got-shuffle").addEventListener("click", function () { gotPlay(0, true); });
    $("h3c-got-recheck").addEventListener("click", function () {
      if (!G.cur) { return; }
      var id = G.cur.id; G.cur = null;
      say("h3c-got-facts-out", "Checking every file again...");
      openGot(id).then(function () { say("h3c-got-facts-out", G.cur && G.cur.check && G.cur.check.ok ? "Checked again: everything checks out." : "", "good"); });
    });
    $("h3c-got-keyf").addEventListener("submit", function (e) {
      e.preventDefault();
      if (!G.cur) { return; }
      var name = $("h3c-got-keyname").value.trim();
      api("/api/creator/received", { op: "name_key", key: G.cur.key, name: name }).then(function (j) {
        if (!j.ok) { say("h3c-got-facts-out", j.error, "bad"); return; }
        G.cur.key_label = name || null; gotFacts();
        say("h3c-got-facts-out", name ? "This key is now \"" + name + "\" on this HOM3." : "The name was removed.", "good");
      });
    });
    $("h3c-got-remove").addEventListener("click", function () {
      var r = G.cur;
      if (!r) { return; }
      if (!window.confirm("Remove \"" + r.title + "\" and its files from HOM3? The kit you were sent is not touched; you can add it again.")) { return; }
      api("/api/creator/received", { op: "remove", id: r.id }).then(function (j) {
        if (!j.ok) { say("h3c-got-rel-out", j.error, "bad"); return; }
        G.cur = null; location.hash = "";
        say("h3c-got-list-out", "Removed \"" + r.title + "\".", "good");
      });
    });
  }

  // --------------------------------------------------------------- wire
  function init() {
    $("h3c-new").addEventListener("submit", function (e) {
      e.preventDefault();
      var t = $("h3c-new-title").value.trim();
      if (!t) { say("h3c-new-out", "Give the release a title.", "bad"); return; }
      api("/api/creator/releases", { op: "create", title: t, artist: $("h3c-new-artist").value.trim() }).then(function (j) {
        if (!j.ok) { say("h3c-new-out", j.error, "bad"); return; }
        $("h3c-new-title").value = ""; $("h3c-new-artist").value = ""; say("h3c-new-out", "");
        location.hash = "#r=" + j.release.id;
      });
    });
    $("h3c-back").addEventListener("click", function () { location.hash = ""; });
    $("h3c-play").addEventListener("click", function () { play(0, false); });
    $("h3c-shuffle").addEventListener("click", function () { play(0, true); });
    $("h3c-edit-f").addEventListener("submit", function (e) {
      e.preventDefault();
      api("/api/creator/releases", { op: "update", id: R.cur.id, title: $("h3c-e-title").value,
                                     artist: $("h3c-e-artist").value, notes: $("h3c-e-notes").value }).then(function (j) {
        if (take(j, "h3c-edit-out")) { fillEdit(); say("h3c-edit-out", "Saved.", "good"); }
      });
    });
    $("h3c-add").addEventListener("change", function () { upload(this.files, false); this.value = ""; });
    $("h3c-addcover").addEventListener("change", function () { upload(this.files, true); this.value = ""; });
    var drop = $("h3c-drop");
    ["dragenter", "dragover"].forEach(function (t) { drop.addEventListener(t, function (e) { e.preventDefault(); drop.classList.add("h3m-hot"); }); });
    ["dragleave", "drop"].forEach(function (t) { drop.addEventListener(t, function (e) { e.preventDefault(); drop.classList.remove("h3m-hot"); }); });
    drop.addEventListener("drop", function (e) { if (e.dataTransfer && e.dataTransfer.files) { upload(e.dataTransfer.files, false); } });
    $("h3c-stamp").addEventListener("click", stamp);
    $("h3c-unlock").addEventListener("submit", unlock);
    $("h3c-recheck").addEventListener("click", function () { if (R.cur) { runCheck(); } });
    $("h3c-kit").addEventListener("click", function (e) {
      if (this.getAttribute("aria-disabled") === "true") {
        e.preventDefault();
        say("h3c-proof-out", R.check ? "The stamp does not check out (see above), so there is no proof kit to give." : "Still checking the stamp.", "bad");
        return;
      }
      say("h3c-proof-out", "Making the kit; the download starts when it is ready (a long video takes a moment).", "good");
    });
    $("h3c-delete").addEventListener("click", function () {
      var r = R.cur;
      if (!r) { return; }
      var q = r.stamp ? "Remove \"" + r.title + "\" and its files from HOM3? Its logbook entry stays (entries are never deleted); keep a proof kit if you may need one."
                      : "Delete the draft \"" + r.title + "\" and its files?";
      if (!window.confirm(q)) { return; }
      api("/api/creator/releases", { op: "delete", id: r.id }).then(function (j) {
        if (!j.ok) { say("h3c-rel-out", j.error, "bad"); return; }
        location.hash = "";
        say("h3c-list-out", "Removed \"" + r.title + "\".", "good");
      });
    });
    wireGot();
    window.addEventListener("hashchange", route);
    route();
  }
  function route() {
    var m = /^#r=([0-9a-f]{12})$/.exec(location.hash || "");
    var x = /^#x=([0-9a-f]{12})$/.exec(location.hash || "");
    if (m) { if (!R.cur || R.cur.id !== m[1]) { openRel(m[1]); } }
    else if (x) { R.cur = null; R.check = null; openGot(x[1]); }
    else { showHome(); }
  }
  if (d.readyState === "loading") { d.addEventListener("DOMContentLoaded", init); } else { init(); }
})();

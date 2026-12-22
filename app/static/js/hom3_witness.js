/* Security: the outside witness. Where each logbook entry's head goes
   (app/head_witness.py), how far behind each witness is, and its settings.
   Saving is on the fail-closed list: it needs the logbook unlocked, and
   the witnesses that stay on must take the intent first. ASCII-only. */
(function () {
  'use strict';
  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"'`]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]; }); }
  function when(t) {
    if (!t) { return ''; }
    var d = new Date(t * 1000);
    return d.toISOString().replace('T', ' ').slice(0, 16) + ' UTC';
  }
  function msg(text, bad) {
    var m = $('wit2-msg');
    if (!m) { return; }
    m.textContent = text || '';
    m.style.color = bad ? '#e08080' : '';
  }
  function fill(s) {
    if (!s) { return; }
    var sy = s.syslog || {}, fo = s.folder || {};
    $('wit2-sy-on').checked = !!sy.on;
    $('wit2-sy-host').value = sy.host || '';
    $('wit2-sy-port').value = sy.port || 6514;
    $('wit2-sy-pin').value = sy.pin_sha256 || '';
    $('wit2-sy-ca').value = sy.ca_file || '';
    $('wit2-fo-on').checked = !!fo.on;
    $('wit2-fo-path').value = fo.path || '';
  }
  function show(st) {
    var box = $('wit2-status');
    if (!box || !st) { return; }
    var rows = ['<div><b>' + esc(st.text || '') + '</b></div>',
                '<div style="opacity:.75">heads kept in logbook.db: ' + esc(st.heads || 0) + '</div>'];
    // Whether the head lines are under a post-quantum seal, in the server's words
    if (st.seal && st.seal.text) { rows.push('<div id="wit2-seal" style="opacity:.75">' + esc(st.seal.text) + '</div>'); }
    (st.witnesses || []).forEach(function (w) {
      var line = esc(w.label) + ': ' + esc(w.state);
      if (w.behind) { line += ', witness behind by ' + esc(w.behind); }
      if (w.down_since_unix && w.behind) { line += ', since ' + esc(when(w.down_since_unix)); }
      if (w.last_taken_unix) { line += ', last taken ' + esc(when(w.last_taken_unix)); }
      if (w.error) { line += ' -- ' + esc(w.error); }
      rows.push('<div>' + line + '</div>');
    });
    box.innerHTML = rows.join('');
  }
  function load(withForm) {
    return fetch('/api/witness/status', {credentials: 'same-origin'})
      .then(function (r) { return r.json(); })
      .then(function (st) { show(st); if (withForm) { fill(st.settings); } })
      .catch(function (e) { var b = $('wit2-status'); if (b) { b.textContent = 'status error: ' + e.message; } });
  }
  window.wit2Save = function () {
    var body = {
      syslog: {on: $('wit2-sy-on').checked, host: $('wit2-sy-host').value.trim(),
               port: parseInt($('wit2-sy-port').value, 10) || 6514,
               pin_sha256: $('wit2-sy-pin').value.trim(), ca_file: $('wit2-sy-ca').value.trim()},
      folder: {on: $('wit2-fo-on').checked, path: $('wit2-fo-path').value.trim()}
    };
    msg('saving (the intent goes to the witnesses first)...');
    return fetch('/api/witness/settings', {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
      .then(function (r) { return r.json().then(function (d) { return [r.ok, d]; }); })
      .then(function (x) {
        if (x[0] && x[1].ok) { msg('saved (logbook entry ' + (x[1].eid || '-') + ')'); show(x[1].status); }
        else { msg(x[1].error || x[1].detail || 'refused', true); }
      })
      .catch(function (e) { msg('error: ' + e.message, true); });
  };
  window.wit2Send = function () {
    msg('sending what waits...');
    return fetch('/api/witness/send_now', {method: 'POST', credentials: 'same-origin'})
      .then(function (r) { return r.json(); })
      .then(function (d) { show(d.status); msg(d.ok ? 'done' : 'not all taken: see above', !d.ok); })
      .catch(function (e) { msg('error: ' + e.message, true); });
  };
  function boot() {
    if (!$('wit2-status')) { return; }
    load(true);
    setInterval(function () { load(false); }, 15000);
  }
  if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', boot); }
  else { boot(); }
})();

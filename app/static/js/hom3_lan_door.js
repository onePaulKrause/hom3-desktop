/* Comms, WiFi Mesh: the LAN door. Whether this device takes
   messages from devices on its network, in the server's words
   (app/lan_door.py); opening the door on one of this machine's LAN
   addresses, and closing it; this device's LAN door address for its
   contact card; and, in Compose, a peer's LAN door address from its
   contact card. Everything from the server is set with textContent.
   ASCII-only. */
(function () {
  'use strict';
  function $(id) { return document.getElementById(id); }
  var last = null;                  /* the last status */

  function say(text, bad) {
    var m = $('ld-msg');
    if (!m) { return; }
    m.textContent = text || '';
    m.style.color = bad ? '#e08080' : '#79e08f';
  }
  function post(body) {
    return fetch('/api/comms/lan_door', {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
      .then(function (r) { return r.json().then(function (d) { return [r.ok, d]; }); });
  }
  function hostPort(host, port) {
    return (String(host).indexOf(':') >= 0 ? '[' + host + ']' : host) + ':' + port;
  }

  /* Compose, WiFi mesh: the chosen peer's LAN door address, from its card */
  window.lanDoorFillCompose = function () {
    var f = $('compose-lan'), sel = $('compose-peer-select'), note = $('compose-lan-note');
    if (!f || !sel || !last) { return; }
    var p = (last.peers || []).filter(function (x) { return x.pubkey_hex === sel.value; })[0];
    if (note) {
      note.textContent = !sel.value ? '' : (p && p.lan ? 'from this peer\'s contact card: ' + p.lan :
        'this peer\'s contact card names no LAN door: ask them for the address their WiFi Mesh section shows');
    }
    if (f.getAttribute('data-from-card') === '1' || !f.value) {
      f.value = (p && p.lan) ? p.lan : '';
      f.setAttribute('data-from-card', (p && p.lan) ? '1' : '0');
    }
  };

  function show(st) {
    last = st;
    $('ld-text').textContent = st.text || '';
    var chip = $('ld-chip');
    chip.textContent = st.open ? (st.airgap ? 'OPEN, AIRGAPPED' : 'OPEN') : 'CLOSED';
    chip.className = 'status-chip ' + ((st.open && !st.airgap) ? 'status-functional' : 'status-wireframe');
    var sel = $('ld-host'), keep = sel.value;
    sel.textContent = '';
    (st.candidates || []).forEach(function (a) {
      var o = document.createElement('option');
      o.value = a;
      o.textContent = a;
      sel.appendChild(o);
    });
    if (st.host && !Array.prototype.some.call(sel.options, function (o) { return o.value === st.host; })) {
      var h = document.createElement('option');
      h.value = st.host;
      h.textContent = st.host;
      sel.appendChild(h);
    }
    if (!sel.options.length) {
      var none = document.createElement('option');
      none.value = '';
      none.textContent = 'no LAN address found here: type it';
      sel.appendChild(none);
    }
    sel.value = st.host || keep || (sel.options[0] ? sel.options[0].value : '');
    var port = $('ld-port');
    if (!port.value) { port.value = String(st.port || st.default_port || ''); }
    var url = $('ld-url');
    url.textContent = st.open ? 'This device\'s LAN door: ' + hostPort(st.host, st.port) +
      '   On a contact card: ' + st.url : '';
    url.style.display = st.open ? 'block' : 'none';
    $('ld-close-btn').disabled = !(st.open || st.remembered_open);
    var my = $('sc-my-url');                 /* the contact card's address, while it is empty */
    if (my && !my.value && st.open && st.url) { my.value = st.url; }
    window.lanDoorFillCompose();
  }

  function load() {
    return fetch('/api/comms/lan_door', {credentials: 'same-origin', cache: 'no-store'})
      .then(function (r) { return r.json(); })
      .then(function (st) {
        if (!st || !st.ok) { $('ld-text').textContent = (st && (st.error || st.detail)) || 'status unavailable'; return; }
        show(st);
      })
      .catch(function (e) { $('ld-text').textContent = 'status error: ' + e.message; });
  }

  window.ldOpen = function () {
    var host = ($('ld-host-typed').value || '').trim() || $('ld-host').value;
    var port = parseInt(($('ld-port').value || '').trim(), 10);
    if (!host) { say('pick or type this machine\'s LAN address', true); return Promise.resolve(); }
    if (!(port >= 1024 && port <= 65535)) { say('the port must be from 1024 to 65535', true); return Promise.resolve(); }
    say('opening (signed into the logbook)...');
    return post({open: true, host: host, port: port})
      .then(function (x) {
        var d = x[1];
        if (!x[0] || !d.ok) { say('not opened: ' + (d.error || d.detail || 'refused'), true); return; }
        $('ld-host-typed').value = '';
        show(d);
        say('open');
      })
      .catch(function (e) { say('error: ' + e.message, true); });
  };

  window.ldClose = function () {
    say('closing...');
    return post({open: false})
      .then(function (x) {
        var d = x[1];
        if (!x[0] || !d.ok) { say('not closed: ' + (d.error || d.detail || 'refused'), true); return; }
        show(d);
        say('closed');
      })
      .catch(function (e) { say('error: ' + e.message, true); });
  };

  function boot() {
    if (!$('ld-root')) { return; }
    var sel = $('compose-peer-select');
    if (sel) { sel.addEventListener('change', window.lanDoorFillCompose); }
    var f = $('compose-lan');
    if (f) { f.addEventListener('input', function () { f.setAttribute('data-from-card', '0'); }); }
    load();
    setInterval(load, 20000);
  }
  if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', boot); }
  else { boot(); }
})();

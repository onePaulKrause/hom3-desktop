/* Comms: sealed messages and contact cards. What this device does
   with messages, in the server's words (app/sealed_comms.py), and
   how it keeps them on its own disk (app/at_rest.py); this
   device's contact card as a file; a peer's card read, shown and, once
   the operator has compared the identity, added to the trust ring; and on
   the page's own lists, how each message went and how the next one to
   each peer would go. Everything from the server is set with textContent.
   ASCII-only. */
(function () {
  'use strict';
  function $(id) { return document.getElementById(id); }
  var checked = null;               /* the card last checked: {text, identity} */
  var last = null;                  /* the last status */

  function say(id, text, bad) {
    var m = $(id);
    if (!m) { return; }
    m.textContent = text || '';
    m.style.color = bad ? '#e08080' : '#79e08f';
  }
  function line(parent, label, value, strong) {
    var d = document.createElement('div');
    var b = document.createElement(strong ? 'strong' : 'span');
    b.textContent = label;
    d.appendChild(b);
    d.appendChild(document.createTextNode(value));
    parent.appendChild(d);
    return d;
  }
  function when(t) {
    if (!t) { return ''; }
    return new Date(t * 1000).toISOString().replace('T', ' ').slice(0, 16) + ' UTC';
  }
  function post(url, body) {
    return fetch(url, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
      .then(function (r) { return r.json().then(function (d) { return [r.ok, d]; }); });
  }

  function showDevice(st) {
    var dev = st.device || {};
    $('sc-device').textContent = dev.text || '';
    var chip = $('sc-chip');
    chip.textContent = dev.can_make_card ? 'SEALED' : (dev.message_key && !dev.unlocked ? 'LOCKED' : 'NOT SEALED');
    chip.className = 'status-chip ' + (dev.can_make_card ? 'status-functional' : 'status-wireframe');
    var id = $('sc-identity'), root = $('sc-home-root');
    id.textContent = dev.identity ? 'this device\'s identity (both signing keys): ' + dev.identity : '';
    id.style.display = dev.identity ? 'block' : 'none';
    root.textContent = dev.root ? 'its home root: ' + dev.root : '';
    root.style.display = dev.root ? 'block' : 'none';
    var w = $('sc-waiting'), parts = [];
    if (st.held) { parts.push(st.held + ' sealed message(s) wait: they open when this device is unlocked'); }
    if (st.failed) { parts.push(st.failed + ' sealed message(s) could not be opened (see the inbox)'); }
    w.textContent = parts.join('; ');
    w.style.display = parts.length ? 'block' : 'none';
    var ar = $('sc-at-rest'), rest = st.at_rest || null;     /* messages kept on this device */
    if (ar) {
      ar.textContent = rest ? (rest.text || '') : '';
      ar.style.color = (rest && rest.sealing && !rest.readable && !rest.other_key) ? '#79e08f' : '#d4c879';
      ar.style.display = (rest && rest.text) ? 'block' : 'none';
    }
    var back = $('sc-back');                                   /* the way back, for a rollback */
    if (back) {
      back.style.display = (rest && (rest.paused || (rest.can_open && rest.sealed))) ? 'block' : 'none';
      $('sc-open-all').style.display = (rest && rest.can_open) ? '' : 'none';
      $('sc-seal-again').style.display = (rest && rest.paused) ? '' : 'none';
      $('sc-seal-again').disabled = !(rest && rest.unlocked);
    }
    $('sc-my-btn').disabled = !dev.can_make_card;
  }

  /* Trust taken back: nothing from this key is accepted and nothing goes to it. The entry stays, as revoked. */
  function stopTrusting(p) {
    if (!window.confirm('Stop trusting ' + p.name + '?\n\nHOM3 refuses every message from this key and sends it nothing. ' +
                        'The same key cannot be added again: this peer would need a new one.')) { return; }
    post('/api/peers/revoke', {pubkey_hex: p.pubkey_hex}).then(function (x) {
      if (!x[0] || !x[1].ok) { window.alert(x[1].detail || x[1].error || 'not done'); }
      load();
    });
  }

  function showPeers(st) {
    var box = $('sc-peers');
    box.textContent = '';
    var peers = st.peers || [];
    if (!peers.length) {
      line(box, '', 'No peers yet. Add a peer\'s contact card above.');
      return;
    }
    peers.forEach(function (p) {
      var row = document.createElement('div');
      row.className = 'listing-row';
      row.setAttribute('data-peer', p.pubkey_hex);
      var left = document.createElement('div');
      var name = document.createElement('strong');
      name.textContent = p.name;
      left.appendChild(name);
      var how = document.createElement('div');
      how.className = 'sc-how';
      how.style.color = (p.how === 'sealed' && p.can_send) ? '#79e08f' : '#d4c879';
      how.textContent = p.trust_level === 'revoked' ? 'revoked' :
        (p.text + (p.why ? ' (' + p.why + ')' : ''));
      left.appendChild(how);
      if (p.identity) {
        var idl = document.createElement('div');
        idl.className = 'pubkey';
        idl.textContent = 'identity ' + p.identity + (p.root ? '  home root ' + p.root : '  no root certificate');
        left.appendChild(idl);
      }
      if (p.trust_level !== 'revoked') {
        var at = document.createElement('div');
        at.className = 'meta sc-at';
        at.textContent = p.gateway_url ? 'takes messages at ' + p.gateway_url :
          'no address here for this peer: carry a bundle by hand (Sneakernet below)';
        left.appendChild(at);
        var usb = document.createElement('button');
        usb.type = 'button';
        usb.className = 'sc-usb';
        usb.style.cssText = 'font-size:11px; padding:4px 10px; margin-top:4px; cursor:pointer; border-radius:3px; ' +
          'background:#1c1c2a; border:1px solid var(--rule-dim, #2a2a3a); color:var(--ink, #d8d8d8);';
        usb.textContent = 'write to this peer by USB bundle';
        usb.addEventListener('click', function () {
          var f = $('sneak-recipient');
          if (!f) { return; }
          f.value = p.pubkey_hex;
          if (f.scrollIntoView) { f.scrollIntoView({block: 'center'}); }
          var b = $('sneak-body');
          if (b) { b.focus(); }
        });
        left.appendChild(usb);
        var stop = usb.cloneNode(false);
        stop.className = 'sc-stop';
        stop.style.marginLeft = '6px';
        stop.textContent = 'stop trusting';
        stop.addEventListener('click', function () { stopTrusting(p); });
        left.appendChild(stop);
      }
      var meta = document.createElement('div');
      meta.className = 'meta';
      meta.textContent = p.trust_level + (p.card ? '' : ' -- no contact card');
      row.appendChild(left);
      row.appendChild(meta);
      box.appendChild(row);
    });
  }

  /* the page's own lists: how the next message to each peer would go, and how each one went */
  function annotate(st) {
    var by = {};
    (st.peers || []).forEach(function (p) { by[p.pubkey_hex] = p; });
    ['compose-peer-select', 'peer-select'].forEach(function (id) {
      var sel = $(id);
      if (!sel) { return; }
      (st.peers || []).forEach(function (p) {        /* a peer added since the page was drawn */
        if (p.trust_level === 'revoked') { return; }
        if (Array.prototype.some.call(sel.options, function (o) { return o.value === p.pubkey_hex; })) { return; }
        var o = document.createElement('option');
        o.value = p.pubkey_hex;
        o.setAttribute('data-trust', p.trust_level);
        o.textContent = p.name + ' (' + p.trust_level + ')';
        if (id === 'compose-peer-select' && window.CM) {   /* Compose's own trust filter, as the page applies it */
          var t = window.CM.trust, tr = p.trust_level;
          o.style.display = (t === 'family' ? tr === 'family' : t === 'peer') ? '' : 'none';
        }
        sel.appendChild(o);
      });
      Array.prototype.forEach.call(sel.options, function (o) {
        var p = by[o.value];
        if (!p) { return; }
        if (!o.getAttribute('data-sc-label')) { o.setAttribute('data-sc-label', o.textContent.trim()); }
        o.textContent = o.getAttribute('data-sc-label') + ' -- ' +
          (p.how === 'sealed' ? (p.can_send ? 'sealed' : 'cannot send: see above') : 'NOT sealed');
      });
    });
    var marks = st.marks;
    if (!marks) { return; }                    /* the marks could not be read: say nothing rather than guess */
    Array.prototype.forEach.call(document.querySelectorAll('[data-mid]'), function (row) {
      var dir = row.getAttribute('data-dir') === 'out' ? 'out' : 'in';
      var mk = (marks[dir] || {})[row.getAttribute('data-mid')];
      var tag = row.querySelector('.sc-mark');
      if (!tag) {
        tag = document.createElement('div');
        tag.className = 'sc-mark meta';
        (row.firstElementChild || row).appendChild(tag);
      }
      /* no mark: a message from before sealed messages, or from a peer without a card */
      tag.textContent = mk ? mk.text : 'signed with Ed25519 only; NOT sealed';
      tag.style.color = (mk && mk.how === 'sealed' && mk.state !== 'failed') ? '#79e08f' : '#d4c879';
    });
  }

  function load() {
    return fetch('/api/comms/sealed/status', {credentials: 'same-origin', cache: 'no-store'})
      .then(function (r) { return r.json(); })
      .then(function (st) {
        if (!st || !st.ok) { $('sc-device').textContent = (st && (st.error || st.detail)) || 'status unavailable'; return; }
        last = st;
        showDevice(st);
        showPeers(st);
        annotate(st);
      })
      .catch(function (e) { $('sc-device').textContent = 'status error: ' + e.message; });
  }

  /* Open every message back to readable for a rollback, or seal them again */
  window.scAtRest = function (open) {
    if (open && !window.confirm('Put every message on this device back readable on its disk, for a rollback? ' +
        'Nothing is sealed again until you press "seal them again".')) {
      return Promise.resolve();
    }
    say('sc-back-msg', open ? 'opening (signed into the logbook)...' : 'sealing...');
    return post('/api/comms/sealed/at_rest', {open: !!open})
      .then(function (x) {
        var d = x[1];
        if (!x[0] || !d.ok) { say('sc-back-msg', (open ? 'not opened: ' : 'not sealed: ') + (d.error || d.detail || 'refused'), true); return; }
        var n = d.done || {};
        say('sc-back-msg', open ? ('opened: ' + ((n.inbox || 0) + (n.outbox || 0) + (n.reject || 0) + (n.local || 0)) +
          ' readable now' + (n.kept_sealed ? '; ' + n.kept_sealed + ' stay sealed' : '')) :
          ('sealed again: ' + ((n.inbox || 0) + (n.sent || 0) + (n.outbox || 0) + (n.reject || 0) + (n.local || 0))));
        if (d.status) { last = d.status; showDevice(d.status); showPeers(d.status); annotate(d.status); }
      })
      .catch(function (e) { say('sc-back-msg', 'error: ' + e.message, true); });
  };

  window.scMyCard = function () {
    say('sc-my-msg', 'signing the card...');
    return post('/api/comms/sealed/my_card', {name: $('sc-my-name').value, gateway_url: $('sc-my-url').value})
      .then(function (x) {
        var d = x[1];
        if (!x[0] || !d.ok) { say('sc-my-msg', d.error || d.detail || 'refused', true); return; }
        var a = document.createElement('a');
        var url = URL.createObjectURL(new Blob([d.card], {type: 'application/json'}));
        a.href = url;
        a.download = d.file_name;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
        say('sc-my-msg', 'saved ' + d.file_name + '. Read your peer this identity: ' + d.facts.identity);
      })
      .catch(function (e) { say('sc-my-msg', 'error: ' + e.message, true); });
  };

  window.scCheck = function () {
    checked = null;
    $('sc-checked').style.display = 'none';
    say('sc-add-msg', '');
    var text = $('sc-card').value;
    if (!text.trim()) { say('sc-check-msg', 'pick a card file, or paste a card', true); return Promise.resolve(); }
    say('sc-check-msg', 'checking the signatures...');
    return post('/api/comms/sealed/check_card', {card: text})
      .then(function (x) {
        var d = x[1];
        if (!x[0] || !d.ok) { say('sc-check-msg', 'not added: ' + (d.error || d.detail || 'refused'), true); return; }
        var f = d.facts, box = $('sc-c-lines');
        box.textContent = '';
        line(box, 'name on the card: ', f.name);
        line(box, 'IDENTITY (compare this): ', f.identity, true);
        line(box, 'home root: ', f.root ? f.root + ' (certifies this device; ' + (d.root_text || 'three signatures') +
          ' all check)' : 'none: this card carries no root certificate');
        line(box, 'takes messages at: ', f.gateway_url || '(the card names no address)');
        line(box, 'made: ', when(f.made_unix));
        line(box, 'both signatures on the card check (Ed25519 and ML-DSA-87)', '');
        var notes = [];
        if (d.this_device) { notes.push('This is THIS device\'s own card.'); }
        if (d.same_root && d.same_root.length) {
          notes.push('Same home root as your peer' + (d.same_root.length > 1 ? 's ' : ' ') + d.same_root.join(', ') + '.');
        }
        if (d.known && d.known.card && d.known.same_card) { notes.push('You already hold this card (' + (d.known.name || '') + ').'); }
        else if (d.known && d.known.card && d.known.same_identity) { notes.push('You hold another card from this same device (' + (d.known.name || '') + '): this one replaces it if it is newer.'); }
        else if (d.known && d.known.card) { notes.push('WARNING: you hold a card for this Ed25519 key with ANOTHER identity. This one will be refused.'); }
        else if (d.known) { notes.push('This is your peer ' + (d.known.name || '') + ' (' + (d.known.trust_level || '') + '), known so far by its Ed25519 key alone.'); }
        if (d.warn) { notes.push(d.warn); }
        if (d.note) { notes.push(d.note); }
        notes.forEach(function (n) { line(box, '', n).style.color = '#d4c879'; });
        checked = {text: text, identity: f.identity};
        $('sc-c-name').value = (d.known && d.known.name) || f.name;
        if (d.known && d.known.trust_level && d.known.trust_level !== 'revoked') { $('sc-c-trust').value = d.known.trust_level; }
        $('sc-checked').style.display = 'block';
        say('sc-check-msg', 'the card checks; compare the identity below');
      })
      .catch(function (e) { say('sc-check-msg', 'error: ' + e.message, true); });
  };

  window.scAdd = function () {
    if (!checked || checked.text !== $('sc-card').value) {
      say('sc-add-msg', 'the card changed: check it again', true);
      return Promise.resolve();
    }
    say('sc-add-msg', 'adding (signed into the logbook)...');
    return post('/api/comms/sealed/add_card', {card: checked.text, identity: checked.identity,
      name: $('sc-c-name').value, trust_level: $('sc-c-trust').value})
      .then(function (x) {
        var d = x[1];
        if (!x[0] || !d.ok) { say('sc-add-msg', 'not added: ' + (d.error || d.detail || 'refused'), true); return; }
        say('sc-add-msg', (d.action === 'same' ? 'already in your trust ring: ' : (d.action === 'updated' ? 'card replaced for ' : 'added: ')) +
          d.name + '. Messages to it are now sealed.');
        if (d.status) { last = d.status; showDevice(d.status); showPeers(d.status); annotate(d.status); }
      })
      .catch(function (e) { say('sc-add-msg', 'error: ' + e.message, true); });
  };

  function boot() {
    if (!$('sc-root')) { return; }
    var file = $('sc-file');
    if (file) {
      file.addEventListener('change', function () {
        var f = file.files && file.files[0];
        if (!f) { return; }
        if (f.size > 400000) { say('sc-check-msg', 'this file is too large to be a contact card', true); return; }
        var rd = new FileReader();
        rd.onload = function () { $('sc-card').value = String(rd.result || ''); window.scCheck(); };
        rd.onerror = function () { say('sc-check-msg', 'the file could not be read', true); };
        rd.readAsText(f);
      });
    }
    var url = $('sc-my-url');
    if (url && !url.value && !/^(localhost|127\.|\[?::1)/.test(location.hostname)) {
      url.value = location.origin + '/api/comms/gateway/receive';
    }
    load();
    setInterval(load, 20000);
  }
  if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', boot); }
  else { boot(); }
})();

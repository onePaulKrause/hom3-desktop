/* HOM3 Music player.
 * ASCII-only.
 *
 * One player for the whole app. _base.html loads this on every page. The
 * MUSIC tab (/music) drives it; on every other page it draws a small dock,
 * so your music keeps going while you move around HOM3. Each page change
 * picks up where the last page left off: a song continues from the same
 * second, a station reconnects. If the browser refuses to start sound on
 * its own (phones do), the dock says "tap play to continue".
 *
 * Two audio elements: one for your own songs (same origin: seekable, and the
 * only one the MUSIC tab's spectrum listens to) and one for stations
 * (another site: never routed through Web Audio, which would silence it).
 *
 * HLS stations (.m3u8): HOM3's own small HLS player first
 * (static/js/hom3_hls.js, loaded only then). It feeds the stations element
 * through Media Source Extensions and reads song titles from the stream.
 * When it cannot play a station for good (a station closed to other web
 * pages, a codec it cannot read, encryption), the browser's own HLS takes
 * over where there is one, and the reason is kept should that fail too.
 * iPhone Safari has only the managed kind of Media Source (it wants
 * AirPlay switched off for the element), so there its own HLS plays, as
 * before -- it passes the stream's titles on itself. A station that fails
 * without an .m3u8 address is checked once: if it answers with an HLS
 * playlist, it is played as one.
 *
 * What is kept, in this browser only (localStorage): the song or station
 * you were on, your queue, volume, shuffle/repeat and a sleep timer.
 * Songs played "from this device" are never stored anywhere; they stop
 * when you leave the MUSIC tab. Only one HOM3 tab plays at a time.
 */
(function () {
  "use strict";
  if (window.HOM3Music) { return; }
  // Top-level app pages only: never inside a frame (an embedded page must
  // not start a second player) and never on the OBS stage, the avatar, the
  // doors or setup.
  try { if (window.top !== window.self) { return; } } catch (e) { return; }
  if (/^\/(stage|avatar|login|setup|room\/)/.test(location.pathname)) { return; }
  var d = document;
  var KS = "hom3.music.state", KQ = "hom3.music.queue", KD = "hom3.music.dial", KC = "hom3.music.claim";
  var TAB = (function () {          // one id per browser tab, kept across page changes
    var t = null;
    try { t = sessionStorage.getItem("hom3.music.tabid"); } catch (e) {}
    if (!t) {
      t = Math.random().toString(36).slice(2) + Date.now().toString(36);
      try { sessionStorage.setItem("hom3.music.tabid", t); } catch (e) {}
    }
    return t;
  })();
  var ON_PAGE = /^\/music\/?$/.test(location.pathname);

  function rd(k, def) { try { var v = localStorage.getItem(k); return v ? JSON.parse(v) : def; } catch (e) { return def; } }
  function wr(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
  function num(v, def) { return (typeof v === "number" && isFinite(v)) ? v : def; }
  function cleanFrom(f) {                 // the list a song plays from: {kind, id, name}, shown on the MUSIC tab
    return (f && typeof f === "object" && f.name) ?
      { kind: String(f.kind || "").slice(0, 20), id: String(f.id || "").slice(0, 40), name: String(f.name).slice(0, 80) } : null;
  }
  function arr(v) { return Object.prototype.toString.call(v) === "[object Array]" ? v : []; }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }

  var saved = rd(KS, {}) || {};
  var S = {
    item: saved.item || null, index: num(saved.index, -1), pos: num(saved.pos, 0),
    playing: !!saved.playing, vol: clamp(num(saved.vol, 0.85), 0, 1), muted: !!saved.muted,
    shuffle: !!saved.shuffle, repeat: (["off", "all", "one"].indexOf(saved.repeat) >= 0) ? saved.repeat : "off",
    sleepAt: num(saved.sleepAt, 0), sleepEnd: !!saved.sleepEnd, updated: num(saved.updated, 0),
    status: "idle", error: "", dur: 0, now: null, blocked: false, from: cleanFrom(saved.from)
  };
  var qs = rd(KQ, {}) || {};
  var Q = arr(qs.q).filter(function (x) { return x && x.kind === "track"; });
  var Q0 = qs.q0 ? arr(qs.q0).filter(function (x) { return x && x.kind === "track"; }) : null;
  var DIAL = arr(rd(KD, [])).filter(function (x) { return x && x.kind === "station"; });
  var airgap = false, cspBlocked = false, pendingSeek = 0, retry = 0, retryTimer = null;
  var srcGen = 0, errGen = -1;        // which source a failure belongs to: one failure, one answer
  var lastRadioProgress = 0, nowTimer = null, subs = [], blobs = [];

  var aL = new Audio(); aL.preload = "metadata";
  var aR = new Audio(); aR.preload = "none";
  function cur() { return (S.item && S.item.kind === "station") ? aR : aL; }
  function srcOf(it) {
    if (it.kind === "track") { return "/api/music/file/" + encodeURIComponent(it.id); }
    if (it.kind === "station") { return it.url; }
    return it.src;
  }
  function isRemote(it) { return it && it.kind === "station" && !it.local; }

  // --------------------------------------------------------------- state
  function owner() { var c = rd(KC, null); return !c || c.tab === TAB || Date.now() - num(c.t, 0) > 8000; }
  function claim() { wr(KC, { tab: TAB, t: Date.now() }); }
  function otherTabPlaying() { var c = rd(KC, null); return !!(c && c.tab !== TAB && Date.now() - num(c.t, 0) < 8000); }
  function save() {
    if (!owner()) { return; }
    var it = (S.item && S.item.kind === "device") ? null : S.item;
    wr(KS, { item: it, index: S.index, pos: S.pos, playing: !!(S.playing && it), vol: S.vol,
             muted: S.muted, shuffle: S.shuffle, repeat: S.repeat, sleepAt: S.sleepAt,
             sleepEnd: S.sleepEnd, updated: Date.now(), from: it ? S.from : null });
  }
  function saveQ() {
    if (!owner()) { return; }
    var dev = Q.some(function (x) { return x.kind === "device"; });
    wr(KQ, dev ? { q: [], q0: null } : { q: Q, q0: Q0 });
  }
  function emit(kind) {
    for (var i = 0; i < subs.length; i++) { try { subs[i](kind || "state", api.state()); } catch (e) {} }
    if (kind !== "time") { ms(); }
    dock(kind);
  }
  function applyVol() { var v = S.muted ? 0 : S.vol; aL.volume = v; aR.volume = v; }

  // ------------------------------------------------------------- loading
  function load(item, pos) {
    var a = item.kind === "station" ? aR : aL, other = (a === aL) ? aR : aL;
    if (other === aR) { dropHls(); }
    try { other.pause(); other.removeAttribute("src"); other.load(); } catch (e) {}
    clearTimeout(retryTimer); retry = 0;
    S.item = item; S.error = ""; S.now = null; S.blocked = false;
    S.dur = num(item.duration, 0); S.pos = (item.kind === "station") ? 0 : (pos || 0);
    pendingSeek = (item.kind === "station") ? 0 : (pos || 0);
    if (item.kind === "station") { attachStation(item); } else { srcGen++; a.src = srcOf(item); }
    applyVol();
  }
  function playEl(a, it) {
    var p = null, g = srcGen;
    try { p = a.play(); } catch (e) { p = null; }
    if (p && p.catch) {
      p.catch(function (err) {
        if (a !== cur() || S.item !== it || g !== srcGen) { return; }   // a source since replaced
        var n = err && err.name;
        if (n === "NotAllowedError") { S.blocked = true; S.status = "paused"; emit(); }
        else if (n !== "AbortError") { onError(a); }
      });
    }
  }
  function start() {
    if (!S.item) { return; }
    var a = cur();
    if (isRemote(S.item) && airgap) {
      S.playing = false; S.status = "error";
      S.error = "Airgap is on: internet radio is sealed (nothing leaves this machine). Your own music still plays.";
      emit(); return;
    }
    claim();
    S.playing = true; S.blocked = false;
    if (S.status !== "playing") { S.status = "loading"; }
    if (!a.getAttribute("src") && !hlsCtl && !hlsWait) {       // a paused station drops its stream
      if (S.item.kind === "station") { attachStation(S.item); } else { srcGen++; a.src = srcOf(S.item); }
    }
    save(); emit();
    playNow(a, S.item);
    if (S.item.kind === "station") { lastRadioProgress = Date.now(); pollNow(true); }
  }
  function onError(a, again) {
    if (!S.item || a !== cur()) { return; }
    if (!again) {                         // the element's error event and its refused play() are one failure
      if (errGen === srcGen) { return; }
      errGen = srcGen;
    }
    if (S.item.kind === "station" && S.playing && !cspBlocked && hlsInstead(S.item)) { return; }
    // HOM3's player stopped for good and the browser's own HLS then failed
    // before it ever played: that is final too (the station answered both;
    // it cannot be played here), so no reconnecting for a minute first.
    var gaveUp = S.item.kind === "station" && S.item.native && S.item.why && !S.item.nativeOk;
    if (S.item.kind === "station" && S.playing && retry < 5 && !cspBlocked && !hlsStop && !gaveUp) { reconnect(); return; }
    S.playing = false; S.status = "error";
    if (S.item.kind === "station") {
      dropHls();
      S.error = cspBlocked ? "Airgap is on: internet radio is sealed (nothing leaves this machine). Your own music still plays."
                           : stationWhy(S.item);
    } else if (S.item.kind === "device") {
      S.error = "This file does not play in this browser.";
    } else {
      S.error = "This song did not play: the file may have moved, or its format does not play in this browser. Rescan in Folders.";
    }
    save(); emit();
  }
  function reconnect() {
    retry++;
    S.status = "reconnecting"; emit();
    clearTimeout(retryTimer);
    var it = S.item;
    retryTimer = setTimeout(function () {
      if (S.item !== it || !S.playing) { return; }
      attachStation(it);
      lastRadioProgress = Date.now();
      playNow(aR, it);
    }, [1500, 3000, 6000, 12000, 20000][Math.min(retry - 1, 4)]);
  }

  // ------------------------------------------------------- HLS stations
  var HLS_MIME = "application/vnd.apple.mpegurl";
  var hlsCtl = null, hlsTok = 0, hlsLib = null, hlsErr = "", hlsStop = false, hlsWait = false;
  function playNow(a, it) {                // HOM3's player still loading: it starts the sound itself once attached
    if (a === aR && hlsWait) { return; }
    playEl(a, it);
  }
  function isHls(it) { return !!(it && it.kind === "station" && (it.hls || /\.m3u8(\?|#|$)/i.test(String(it.url || "")))); }
  function nativeHls() { try { return !!aR.canPlayType(HLS_MIME); } catch (e) { return false; } }
  function hasMse() { return !!(window.MediaSource || window.ManagedMediaSource || window.WebKitMediaSource); }
  function useHom3(it) {                   // HOM3's player first (see the top of this file)
    if (!isHls(it) || it.native) { return false; }
    return !!window.MediaSource || !nativeHls();
  }
  function stationWhy(it) {                // the reason a station stopped for good, in words
    if (hlsErr) {
      return hlsErr + ((hlsStop && isHls(it) && !it.native && !nativeHls()) ?
        " This browser has no HLS player of its own to try instead." : "");
    }
    if (it.native && it.why) { return it.why + " The browser's own HLS player could not play it either."; }
    return "The station is not answering. It may be offline, or it sends a stream this browser cannot play.";
  }
  function loadHls() {
    if (window.HOM3HLS) { return Promise.resolve(window.HOM3HLS); }
    if (!hlsLib) {
      hlsLib = new Promise(function (ok, bad) {
        var sc = d.createElement("script");
        sc.src = "/static/js/hom3_hls.js"; sc.async = true;
        sc.onload = function () { if (window.HOM3HLS) { ok(window.HOM3HLS); } else { hlsLib = null; bad(new Error("no player")); } };
        sc.onerror = function () { hlsLib = null; bad(new Error("not loaded")); };
        (d.head || d.documentElement).appendChild(sc);
      });
    }
    return hlsLib;
  }
  function dropHls() {
    hlsTok++; hlsWait = false;
    if (hlsCtl) { try { hlsCtl.destroy(); } catch (e) {} hlsCtl = null; }
  }
  function attachStation(it) {             // the one place a station's stream is (re)attached
    dropHls();
    srcGen++;
    hlsErr = ""; hlsStop = false;
    if (!useHom3(it)) { aR.src = srcOf(it); return; }
    try { aR.removeAttribute("src"); } catch (e) {}
    S.now = null;
    if (!S.playing) { return; }             // HOM3's player fetches only while playing (start() attaches it)
    var tok = hlsTok;
    function go(H) {
      if (tok !== hlsTok || S.item !== it) { return false; }
      hlsWait = false;
      hlsCtl = H.attach(aR, it.url, {
        onTitle: function (t) { if (tok === hlsTok && S.item === it) { setTitle(t); } },
        onError: function (err) { if (tok === hlsTok) { hlsFail(it, err); } }
      });
      return true;
    }
    if (window.HOM3HLS) { go(window.HOM3HLS); return; }
    hlsWait = true;
    loadHls().then(function (H) { if (go(H) && S.playing) { playEl(aR, it); } }, function () {
      if (tok === hlsTok) { hlsWait = false; hlsFail(it, { message: "HOM3's HLS player (static/js/hom3_hls.js) did not load. Reload the page.", permanent: true }); }
    });
  }
  function hlsFail(it, err) {
    if (S.item !== it) { return; }
    hlsErr = String((err && err.message) || "");
    hlsStop = !!(err && err.permanent);
    dropHls();
    onError(aR, hlsStop);                 // a final reason always gets its answer
  }
  function setTitle(t) {
    var was = S.now && S.now.title;
    S.now = t ? { title: String(t).slice(0, 200) } : null;
    if ((S.now && S.now.title) !== was) { emit(); }
  }
  function probe(url) {                    // does this address answer with an HLS playlist?
    var ac = window.AbortController ? new AbortController() : null;
    var t = setTimeout(function () { try { if (ac) { ac.abort(); } } catch (e) {} }, 6000);
    function head(u8) {
      var s = "";
      for (var i = 0; i < u8.length && i < 4096; i++) { s += String.fromCharCode(u8[i]); }
      return /^(\xef\xbb\xbf)?\s*#EXTM3U/.test(s) && s.indexOf("#EXT-X-") >= 0;
    }
    return fetch(url, { cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", signal: ac ? ac.signal : undefined })
      .then(function (r) {
        if (!r.ok) { return false; }
        if (!r.body || !r.body.getReader) { return r.arrayBuffer().then(function (b) { return head(new Uint8Array(b)); }); }
        var rd = r.body.getReader();
        return rd.read().then(function (c) { try { rd.cancel(); } catch (e) {} return head(c.value || new Uint8Array(0)); });
      })
      .catch(function () { return false; })
      .then(function (v) { clearTimeout(t); try { if (ac) { ac.abort(); } } catch (e) {} return v; });
  }
  function hlsInstead(it) {                // a failing station: once per pick, the other way to play it
    if (isHls(it)) {
      // HOM3's player stopped for good: the browser's own HLS, where there
      // is one, may still play it (it needs no CORS, and plays Dolby on
      // some devices). HOM3's reason is kept in case it cannot either.
      // (Not for an address the browser itself already failed: .probed.)
      if (it.native || it.probed || !hlsStop || !nativeHls()) { return false; }
      it.native = true; it.why = hlsErr.slice(0, 300); save();
      S.status = "loading"; emit();
      attachStation(it); playNow(aR, it);
      return true;
    }
    if (it.probed || !hasMse() || !(window.MediaSource || !nativeHls())) { return false; }   // only for HOM3's player
    it.probed = true; save();              // a plain address that fails: is it HLS after all?
    S.status = "loading"; emit();
    probe(it.url).then(function (yes) {
      if (S.item !== it || !S.playing) { return; }
      if (yes) { it.hls = true; save(); attachStation(it); playNow(aR, it); }
      else { onError(aR, true); }
    });
    return true;
  }
  if (aR.textTracks && aR.textTracks.addEventListener) {      // built-in HLS: titles, where the browser passes them on
    aR.textTracks.addEventListener("addtrack", function (e) {
      var tr = e && e.track;
      if (!tr || tr.kind !== "metadata") { return; }
      try { tr.mode = "hidden"; } catch (x) {}
      tr.addEventListener("cuechange", function () {
        if (!isHls(S.item) || hlsCtl) { return; }
        var cues = tr.activeCues || [], t = "", ar = "";
        for (var i = 0; i < cues.length; i++) {
          var v = cues[i].value;
          if (v && (v.key === "TIT2" || v.key === "TT2") && v.data) { t = String(v.data); }
          if (v && (v.key === "TPE1" || v.key === "TP1") && v.data) { ar = String(v.data); }
        }
        if (t) { setTitle(ar ? ar + " - " + t : t); }
      });
    });
  }

  [aL, aR].forEach(function (a) {
    a.addEventListener("playing", function () {
      if (a !== cur()) { return; }
      S.status = "playing"; S.error = ""; S.blocked = false; S.playing = true; retry = 0; hlsErr = ""; hlsStop = false;
      if (a === aR) { lastRadioProgress = Date.now(); }
      if (a === aR && S.item && S.item.native && !S.item.nativeOk) { S.item.nativeOk = true; save(); }   // it plays here: later failures reconnect
      if (actx && actx.state !== "running") { try { actx.resume(); } catch (e) {} }
      emit();
    });
    a.addEventListener("pause", function () {
      if (a !== cur() || S.status === "reconnecting") { return; }
      if (S.status === "playing" || S.status === "loading") { S.status = "paused"; emit(); }
    });
    a.addEventListener("waiting", function () {
      if (a === cur() && S.playing && S.status !== "reconnecting") { S.status = "loading"; emit(); }
    });
    a.addEventListener("error", function () { onError(a); });
  });
  aR.addEventListener("timeupdate", function () { lastRadioProgress = Date.now(); });
  aR.addEventListener("ended", function () { if (S.item && S.item.kind === "station" && S.playing) { reconnect(); } });
  aL.addEventListener("loadedmetadata", function () {
    if (isFinite(aL.duration) && aL.duration > 0) { S.dur = aL.duration; }
    if (pendingSeek > 0 && pendingSeek < (S.dur || Infinity) - 1) { try { aL.currentTime = pendingSeek; } catch (e) {} }
    pendingSeek = 0;
    emit("time");
  });
  var lastSave = 0, lastTimeEmit = 0;
  aL.addEventListener("timeupdate", function () {
    if (!S.item || S.item.kind === "station") { return; }
    S.pos = aL.currentTime || 0;
    if (isFinite(aL.duration) && aL.duration > 0) { S.dur = aL.duration; }
    var now = Date.now();
    if (now - lastTimeEmit > 250) { lastTimeEmit = now; emit("time"); }
    if (now - lastSave > 2000) { lastSave = now; save(); }
  });
  aL.addEventListener("ended", function () {
    if (S.sleepEnd) { S.sleepEnd = false; S.playing = false; S.status = "paused"; save(); emit(); return; }
    next(true);
  });
  d.addEventListener("securitypolicyviolation", function (e) {
    if (/media-src/.test((e && (e.effectiveDirective || e.violatedDirective)) || "")) { cspBlocked = true; }
  });

  // ------------------------------------------------------------ actions
  function playList(items, i, from) {
    items = arr(items).filter(function (x) { return x && (x.kind === "track" || x.kind === "device"); });
    if (!items.length) { return; }
    i = clamp(num(i, 0), 0, items.length - 1);
    Q = items.slice(); Q0 = null; S.index = i; S.from = cleanFrom(from);
    if (S.shuffle) {
      Q0 = Q.slice();
      var first = Q[i], rest = Q.filter(function (x, k) { return k !== i; });
      shuffleArr(rest); Q = [first].concat(rest); S.index = 0;
    }
    saveQ();
    load(Q[S.index], 0); start();
  }
  function playStation(st, dial) {
    if (!st || !st.url) { return; }
    var item = { kind: "station", id: st.id || st.url, name: st.name || st.url, url: st.url,
                 tags: arr(st.tags).slice(0, 4), local: !!st.local, hls: !!st.hls };
    if (dial) {
      DIAL = arr(dial).filter(function (x) { return x && x.url; }).slice(0, 200).map(function (x) {
        return { kind: "station", id: x.id || x.url, name: x.name || x.url, url: x.url, tags: arr(x.tags).slice(0, 4), local: !!x.local, hls: !!x.hls };
      });
      wr(KD, DIAL);
    }
    S.from = null;
    load(item, 0); start();
  }
  function playDevice(files, i) {
    blobs.forEach(function (u) { try { URL.revokeObjectURL(u); } catch (e) {} });
    blobs = [];
    var items = [];
    for (var k = 0; k < files.length; k++) {
      var f = files[k], u = URL.createObjectURL(f);
      blobs.push(u);
      var stem = String(f.name || "song").replace(/\.[^.]+$/, ""), m = stem.split(" - ");
      items.push({ kind: "device", id: "dev-" + k, src: u, size: f.size,
                   title: m.length > 1 ? m.slice(1).join(" - ") : stem, artist: m.length > 1 ? m[0] : "" });
    }
    playList(items, i || 0);
  }
  function resume() {
    if (!S.item) { if (Q.length) { jump(Math.max(S.index, 0)); } return; }
    if (S.status === "error") { load(S.item, S.pos); }
    start();
  }
  function pause() {
    S.playing = false; clearTimeout(retryTimer);
    try { cur().pause(); } catch (e) {}
    if (S.item && S.item.kind === "station") { dropHls(); try { aR.removeAttribute("src"); aR.load(); } catch (e) {} }
    S.status = S.item ? "paused" : "idle";
    save(); emit();
  }
  function toggle() { if (S.playing && !S.blocked) { pause(); } else { resume(); } }
  function stop() {
    pause();
    try { aL.removeAttribute("src"); aL.load(); } catch (e) {}
    S.item = null; S.status = "idle"; S.now = null; S.error = ""; S.from = null;
    save(); emit();
  }
  function jump(i) {
    if (i < 0 || i >= Q.length) { return; }
    S.index = i; saveQ(); load(Q[i], 0); start();
  }
  function dialStep(dir) {
    if (!DIAL.length || !S.item) { return; }
    var k = -1;
    for (var j = 0; j < DIAL.length; j++) { if (DIAL[j].url === S.item.url) { k = j; break; } }
    var n = DIAL[(k + dir + DIAL.length) % DIAL.length];
    if (n) { S.from = null; load(n, 0); start(); }
  }
  function next(auto) {
    if (S.item && S.item.kind === "station") { dialStep(1); return; }
    if (!Q.length) { return; }
    if (auto && S.repeat === "one") { seek(0); start(); return; }
    var i = S.index + 1;
    if (i >= Q.length) {
      if (auto && S.repeat !== "all") { S.playing = false; S.status = "paused"; S.pos = 0; save(); emit(); return; }
      i = 0;
    }
    jump(i);
  }
  function prev() {
    if (S.item && S.item.kind === "station") { dialStep(-1); return; }
    if (S.item && (aL.currentTime || 0) > 3) { seek(0); return; }
    if (!Q.length) { return; }
    var i = S.index - 1;
    if (i < 0) { i = (S.repeat === "all") ? Q.length - 1 : 0; }
    jump(i);
  }
  function seek(t) {
    if (!S.item || S.item.kind === "station") { return; }
    t = clamp(num(+t, 0), 0, S.dur || aL.duration || 0);
    try { aL.currentTime = t; } catch (e) {}
    S.pos = t; save(); emit("time");
  }
  function seekBy(dt) { seek((aL.currentTime || 0) + dt); }
  function setVolume(v) { S.vol = clamp(num(+v, S.vol), 0, 1); S.muted = false; applyVol(); save(); emit(); }
  function toggleMute() { S.muted = !S.muted; applyVol(); save(); emit(); }
  function shuffleArr(a) {
    for (var i = a.length - 1; i > 0; i--) { var j = Math.floor(Math.random() * (i + 1)), t = a[i]; a[i] = a[j]; a[j] = t; }
    return a;
  }
  function setShuffle(on) {
    on = !!on;
    if (on === S.shuffle) { return; }
    S.shuffle = on;
    var c = Q[S.index];
    if (on && Q.length) {
      Q0 = Q.slice();
      var rest = Q.filter(function (x, k) { return k !== S.index; });
      shuffleArr(rest);
      Q = c ? [c].concat(rest) : rest; S.index = c ? 0 : -1;
    } else if (!on && Q0) {
      Q = Q0; Q0 = null;
      S.index = -1;
      for (var k = 0; c && k < Q.length; k++) { if (Q[k].id === c.id) { S.index = k; break; } }
    }
    saveQ(); save(); emit();
  }
  function cycleRepeat() {
    S.repeat = { off: "all", all: "one", one: "off" }[S.repeat] || "off";
    save(); emit();
  }
  function setSleep(v) {
    if (v === "end") { S.sleepEnd = true; S.sleepAt = 0; }
    else { var m = +v || 0; S.sleepEnd = false; S.sleepAt = m > 0 ? Date.now() + m * 60000 : 0; }
    applyVol(); save(); emit();
  }
  function enqueue(items, where) {
    items = arr(items).filter(function (x) { return x && x.kind === "track"; });
    if (!items.length) { return; }
    if (Q.some(function (x) { return x.kind === "device"; })) { Q = []; S.index = -1; }
    if (where === "next" && S.index >= 0) { Q.splice.apply(Q, [S.index + 1, 0].concat(items)); }
    else { Q = Q.concat(items); }
    if (Q0) { Q0 = Q0.concat(items); }
    saveQ(); emit();
  }
  function removeAt(i) {
    if (i < 0 || i >= Q.length) { return; }
    var gone = Q.splice(i, 1)[0];
    if (Q0 && gone) { Q0 = Q0.filter(function (x) { return x.id !== gone.id; }); }
    if (i < S.index) { S.index--; }
    else if (i === S.index) { S.index = Math.min(S.index, Q.length - 1); if (S.item && S.item.kind !== "station") { stop(); } }
    saveQ(); save(); emit();
  }
  function clearQueue() {
    var keep = S.item && S.item.kind !== "station" && S.index >= 0 ? Q[S.index] : null;
    Q = keep ? [keep] : []; Q0 = null; S.index = keep ? 0 : -1;
    saveQ(); save(); emit();
  }

  // -------------------------------------------------- now playing (radio)
  function pollNow(soon) {
    clearTimeout(nowTimer);
    var it = S.item;
    if (!it || it.kind !== "station" || airgap || isHls(it)) { return; }   // HLS: titles come with the stream
    function go() {
      if (S.item !== it || !S.playing || isHls(it)) { return; }       // found to be HLS since: no more
      if (d.hidden) { nowTimer = setTimeout(go, 5000); return; }
      fetch("/api/music/nowplaying?url=" + encodeURIComponent(it.url), { credentials: "same-origin", cache: "no-store" })
        .then(function (r) { return r.json(); })
        .then(function (j) {
          if (S.item !== it || isHls(it)) { return; }
          var n = (j && j.ok && j.now) ? j.now : null, was = S.now && S.now.title;
          S.now = n;
          if ((n && n.title) !== was) { emit(); }
        })
        .catch(function () {})
        .then(function () { if (S.item === it && S.playing) { nowTimer = setTimeout(go, 20000); } });
    }
    nowTimer = setTimeout(go, soon ? 800 : 20000);
  }

  // ------------------------------------------------------ media session
  function info(it) {
    it = it || S.item;
    if (!it) { return { title: "", sub: "", album: "", art: "" }; }
    if (it.kind === "station") {
      var t = S.now && S.now.title && it === S.item ? S.now.title : "";
      return { title: t || it.name, sub: t ? it.name : "Live radio", album: "Live radio", art: "" };
    }
    if (it.kind === "device") { return { title: it.title, sub: it.artist || "From this device", album: "", art: "" }; }
    return { title: it.title || it.file || "Untitled", sub: it.artist || "", album: it.album || "",
             art: it.cover ? "/api/music/cover/" + encodeURIComponent(it.id)
               + (typeof it.cover === "string" ? "?v=" + encodeURIComponent(it.cover) : "") : "" };
  }
  var msWired = false;
  function ms() {
    var M = navigator.mediaSession;
    if (!M || typeof window.MediaMetadata !== "function") { return; }
    try {
      if (!msWired) {
        msWired = true;
        var h = { play: resume, pause: pause, stop: stop, previoustrack: prev, nexttrack: function () { next(false); } };
        Object.keys(h).forEach(function (k) { try { M.setActionHandler(k, h[k]); } catch (e) {} });
      }
      if (!S.item) { M.metadata = null; M.playbackState = "none"; return; }
      var i = info();
      M.metadata = new window.MediaMetadata({ title: i.title, artist: i.sub, album: i.album,
        artwork: i.art ? [{ src: i.art, sizes: "512x512" }] : [] });
      M.playbackState = (S.status === "playing") ? "playing" : "paused";
      var seekable = S.item.kind !== "station";
      try { M.setActionHandler("seekbackward", seekable ? function () { seekBy(-10); } : null); } catch (e) {}
      try { M.setActionHandler("seekforward", seekable ? function () { seekBy(10); } : null); } catch (e) {}
      try { M.setActionHandler("seekto", seekable ? function (e) { seek(e.seekTime); } : null); } catch (e) {}
      if (seekable && M.setPositionState && isFinite(aL.duration) && aL.duration > 0) {
        M.setPositionState({ duration: aL.duration, playbackRate: 1, position: clamp(aL.currentTime || 0, 0, aL.duration) });
      }
    } catch (e) {}
  }

  // ---------------------------------------------------- spectrum (local)
  var actx = null, an = null;
  function analyser() {
    if (an) { return an; }
    var AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) { return null; }
    try {
      if (!actx) { actx = new AC(); }
      if (actx.state !== "running") { actx.resume(); return null; }
      var src = actx.createMediaElementSource(aL);
      an = actx.createAnalyser(); an.fftSize = 256; an.smoothingTimeConstant = 0.82;
      src.connect(an); an.connect(actx.destination);
      return an;
    } catch (e) { return null; }
  }

  // ------------------------------------------------------- timers, boot
  var beat = 0;
  setInterval(function () {
    if (S.playing && ++beat % 4 === 0) { claim(); }          // "this tab is the one playing"
    if (S.sleepAt && S.playing) {
      var left = S.sleepAt - Date.now(), v = S.muted ? 0 : S.vol;
      if (left <= 0) { S.sleepAt = 0; pause(); applyVol(); }
      else if (left < 10000) { cur().volume = v * left / 10000; }
    } else if (S.sleepAt && Date.now() > S.sleepAt) { S.sleepAt = 0; save(); emit(); }
    if (S.item && S.item.kind === "station" && S.playing && S.status === "playing"
        && Date.now() - lastRadioProgress > 15000) { reconnect(); }
  }, 1000);

  window.addEventListener("storage", function (e) {
    if (e.key !== KC) { return; }
    var c = rd(KC, null);
    if (c && c.tab !== TAB && S.playing) {          // another HOM3 tab took over
      S.playing = false; S.status = "paused";
      try { cur().pause(); } catch (x) {}
      emit();
    }
  });
  window.addEventListener("pagehide", function () {
    if (S.item && S.item.kind === "track") { S.pos = aL.currentTime || S.pos; }
    save();
  });
  window.addEventListener("pageshow", function (e) {
    if (e && e.persisted) {                         // back/forward cache: re-sync
      var s2 = rd(KS, {}) || {};
      if (s2.item && s2.playing && !S.playing) { load(s2.item, num(s2.pos, 0)); start(); }
    }
  });

  function boot() {
    applyVol();
    if (!S.item) { return; }
    if (S.item.kind === "device") { S.item = null; S.playing = false; return; }
    var fresh = Date.now() - S.updated < 12 * 3600 * 1000, wasPlaying = S.playing && fresh && !otherTabPlaying();
    load(S.item, S.pos);
    S.status = "paused"; S.playing = false;
    if (wasPlaying) { start(); }
  }

  // ---------------------------------------------------------- the dock
  var ICON = {
    play: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>',
    pause: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 5h4v14H7zM13 5h4v14h-4z"/></svg>',
    next: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l8.5 6L6 18zM16 6h2v12h-2z"/></svg>',
    close: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6.4 5L5 6.4 10.6 12 5 17.6 6.4 19 12 13.4 17.6 19 19 17.6 13.4 12 19 6.4 17.6 5 12 10.6z"/></svg>',
    note: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M10 4v10.6A3.5 3.5 0 1 0 12 17.7V8h6V4z"/></svg>',
    radio: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9h16v11H4zM6 11v7h7v-7zM15 12h3v1.6h-3zM15 15.4h3V17h-3zM5.6 7.6 17.2 3.4l.6 1.6L6.2 9.2z"/></svg>'
  };
  function mk(tag, cls, html) { var e = d.createElement(tag); if (cls) { e.className = cls; } if (html) { e.innerHTML = html; } return e; }
  var dockEl = null, dockParts = {};
  function buildDock() {
    dockEl = mk("div", "h3m-dock");
    dockEl.id = "h3m-dock";
    dockEl.setAttribute("role", "region");
    dockEl.setAttribute("aria-label", "Music");
    var art = mk("a", "h3m-d-art"); art.href = "/music"; art.setAttribute("aria-label", "Open Music");
    var meta = mk("a", "h3m-d-meta"); meta.href = "/music";
    var title = mk("b", "h3m-d-title"), sub = mk("span", "h3m-d-sub");
    meta.appendChild(title); meta.appendChild(sub);
    var play = mk("button", "h3m-d-btn h3m-d-play"); play.type = "button";
    var nx = mk("button", "h3m-d-btn h3m-d-next", ICON.next); nx.type = "button"; nx.setAttribute("aria-label", "Next");
    var cl = mk("button", "h3m-d-btn h3m-d-close", ICON.close); cl.type = "button"; cl.setAttribute("aria-label", "Stop music");
    var bar = mk("i", "h3m-d-bar"), fill = mk("i", "");
    bar.appendChild(fill);
    play.addEventListener("click", function (e) { e.preventDefault(); toggle(); });
    nx.addEventListener("click", function (e) { e.preventDefault(); next(false); });
    cl.addEventListener("click", function (e) { e.preventDefault(); stop(); });
    [art, meta, play, nx, cl, bar].forEach(function (x) { dockEl.appendChild(x); });
    dockParts = { art: art, title: title, sub: sub, play: play, next: nx, fill: fill, bar: bar };
    (d.body || d.documentElement).appendChild(dockEl);
  }
  function dock(kind) {
    if (ON_PAGE || !d.body) { return; }
    if (!S.item) { if (dockEl) { dockEl.hidden = true; d.documentElement.classList.remove("h3m-docked"); } return; }
    if (!dockEl) { buildDock(); }
    dockEl.hidden = false;
    d.documentElement.classList.add("h3m-docked");
    var p = dockParts, i = info(), live = S.item.kind === "station";
    if (kind !== "time") {
      p.title.textContent = i.title || "";
      p.sub.textContent = S.blocked ? "Tap play to continue" : (S.status === "error" ? (S.error || "Stopped")
        : (S.status === "reconnecting" ? "Reconnecting..." : (S.status === "loading" ? "Loading..." : i.sub)));
      var playing = S.playing && !S.blocked && S.status !== "error";
      p.play.innerHTML = playing ? ICON.pause : ICON.play;
      p.play.setAttribute("aria-label", playing ? "Pause" : "Play");
      p.play.classList.toggle("h3m-pulse", !!S.blocked);
      p.next.hidden = live ? DIAL.length < 2 : Q.length < 2;
      p.bar.hidden = live;
      dockEl.classList.toggle("h3m-live", live);
      dockEl.classList.toggle("h3m-err", S.status === "error");
      if (p.artKey !== i.art + live) {
        p.artKey = i.art + live;
        p.art.innerHTML = "";
        if (i.art) {
          var img = d.createElement("img"); img.alt = ""; img.src = i.art;
          img.onerror = function () { p.art.innerHTML = ICON.note; };
          p.art.appendChild(img);
        } else { p.art.innerHTML = live ? ICON.radio : ICON.note; }
      }
    }
    if (!live) {
      var dur = S.dur || 0;
      p.fill.style.width = dur ? (clamp((S.pos || 0) / dur, 0, 1) * 100).toFixed(2) + "%" : "0%";
    }
  }

  // ------------------------------------------------------------ the API
  var api = {
    version: 2,
    onPage: ON_PAGE,
    state: function () {
      return { item: S.item, index: S.index, pos: S.pos, dur: S.dur, playing: S.playing, status: S.status,
               error: S.error, blocked: S.blocked, vol: S.vol, muted: S.muted, shuffle: S.shuffle,
               repeat: S.repeat, sleepAt: S.sleepAt, sleepEnd: S.sleepEnd, now: S.now,
               queueLength: Q.length, dialLength: DIAL.length, airgap: airgap, from: S.from,
               hls: (S.item && isHls(S.item)) ? (useHom3(S.item) ? "hom3" : "browser") : "" };
    },
    queue: function () { return Q.slice(); },
    dial: function () { return DIAL.slice(); },
    info: info,
    on: function (fn) { subs.push(fn); return function () { subs = subs.filter(function (x) { return x !== fn; }); }; },
    playList: playList, playStation: playStation, playDevice: playDevice,
    play: resume, pause: pause, toggle: toggle, stop: stop, next: function () { next(false); }, prev: prev,
    seek: seek, seekBy: seekBy, setVolume: setVolume, toggleMute: toggleMute,
    setShuffle: setShuffle, cycleRepeat: cycleRepeat, setSleep: setSleep,
    enqueue: enqueue, removeAt: removeAt, jump: jump, clearQueue: clearQueue,
    analyser: analyser, element: function () { return cur(); },
    setAirgap: function (on) { airgap = !!on; emit(); }
  };
  window.HOM3Music = api;

  boot();
  if (d.readyState === "loading") { d.addEventListener("DOMContentLoaded", function () { dock(); }); }
  else { dock(); }
})();

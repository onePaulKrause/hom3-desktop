/* HOM3 HLS player. ASCII-only. No third-party code.
 *
 * Plays an HLS radio station (a .m3u8 address) using the browser's Media
 * Source Extensions: it reads the station's playlists, fetches each new
 * piece (segment) of the stream and hands the audio to the <audio>
 * element. hom3_music.js loads this file for an HLS station and plays it
 * here first (song titles come with it); where this player stops for good,
 * the browser's own HLS takes over if it has one.
 *
 * Reads: master playlists (picks an audio-only stream, else an audio
 * rendition, else the smallest stream and plays only its audio), live and
 * on-demand media playlists (live ones are re-read as the station adds
 * pieces), MPEG-TS pieces carrying AAC (ADTS) or MPEG audio (MP3/MP2),
 * packed audio pieces (.aac / .mp3 with an ID3 header), and fragmented MP4
 * (fMP4/CMAF) audio. Song titles come from the stream's ID3 tags
 * (TIT2/TPE1) or from title="" artist="" on #EXTINF lines, shown when that
 * piece starts playing.
 *
 * Says so plainly, and stops, for: encrypted streams (AES-128 or
 * SAMPLE-AES: no decryption here), Dolby AC-3 / E-AC-3 audio, AAC in LATM,
 * fMP4 streams that carry video, audio this browser cannot decode, and
 * stations that do not let other web pages read their stream (no CORS) --
 * those play only in a browser's own HLS player. A read that fails is
 * asked once more without reading (no-cors): if the station answers that,
 * it is there but closed to web pages (said at once); if not, it is
 * offline (retried).
 *
 * Nothing is stored and nothing is sent anywhere but the station: requests
 * go without cookies and without a referrer. The same file runs under node
 * for the tests (module.exports).
 */
(function (root, make) {
  "use strict";
  var api = make(root);
  if (typeof module === "object" && module && module.exports) { module.exports = api; }
  else if (root) { root.HOM3HLS = api; }
})(typeof window !== "undefined" ? window : this, function (root) {
  "use strict";
  root = root || {};

  var MSG = {
    noMse: "This browser cannot play HLS stations (it has no Media Source Extensions).",
    notHls: "This address did not answer with an HLS playlist.",
    reach: "The station did not answer; it may be offline.",
    cors: "This station does not let other web pages read its stream (no CORS), so HOM3's player cannot " +
          "play it.",
    ac3: "This station sends Dolby audio (AC-3), which this player cannot play.",
    latm: "This station sends AAC in a form (LATM) this player cannot read.",
    noAudio: "This stream carries no audio this player can read.",
    video: "This stream is video; HOM3's player plays audio-only HLS in fMP4.",
    form: "This station sends its audio in a form this player cannot read.",
    decode: "The station's audio could not be decoded; reconnecting.",
    noMap: "This stream's pieces need a header (EXT-X-MAP) the playlist does not give.",
    changed: "The station changed its audio format mid-stream; reconnecting."
  };
  function fail(msg, permanent) {
    var e = new Error(msg);
    e.hls = true; e.permanent = !!permanent;
    return e;
  }
  function encrypted(method) {
    return fail("This station's stream is encrypted (" + method + "); HOM3's player does not decrypt streams.", true);
  }

  // ------------------------------------------------------------ helpers
  function abs(u, base) { try { return new URL(u, base).href; } catch (e) { return null; } }
  function clean(s) { return String(s || "").replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 200); }
  function ss(b, o) { return ((b[o] & 0x7f) << 21) | ((b[o + 1] & 0x7f) << 14) | ((b[o + 2] & 0x7f) << 7) | (b[o + 3] & 0x7f); }
  function u32(b, o) { return ((b[o] << 24) >>> 0) + ((b[o + 1] << 16) | (b[o + 2] << 8) | b[o + 3]); }
  function str(b, o, n) { var s = ""; for (var i = 0; i < n && o + i < b.length; i++) { s += String.fromCharCode(b[o + i]); } return s; }
  function cat(list) {
    var n = 0, i, o = 0;
    for (i = 0; i < list.length; i++) { n += list[i].length; }
    var out = new Uint8Array(n);
    for (i = 0; i < list.length; i++) { out.set(list[i], o); o += list[i].length; }
    return out;
  }

  // ---------------------------------------------------------- playlists
  function attrs(s) {
    var out = {}, re = /([A-Z0-9-]+)=("[^"]*"|[^,]*)/g, m;
    while ((m = re.exec(s))) { out[m[1]] = m[2].charAt(0) === "\"" ? m[2].slice(1, -1) : m[2]; }
    return out;
  }
  function inf(s) {
    var m = /^\s*(-?[0-9.]+)/.exec(s), dur = m ? parseFloat(m[1]) : 0;
    var t = /(?:^|[\s,])title="([^"]*)"/i.exec(s), a = /(?:^|[\s,])artist="([^"]*)"/i.exec(s);
    var title = (t && clean(t[1])) ? (a && clean(a[1]) ? clean(a[1]) + " - " : "") + clean(t[1]) : "";
    return { dur: dur > 0 ? dur : 0, title: title };
  }
  function parsePlaylist(text, base) {
    var lines = String(text || "").replace(/^\ufeff/, "").split(/\r?\n/);
    if (!/^\s*#EXTM3U/.test(lines[0] || "")) { throw fail(MSG.notHls, false); }
    var pl = { master: false, variants: [], audio: [], segments: [], target: 6, seq: 0, ended: false };
    var stream = null, info = null, key = null, map = null, disc = false, range = null, next = 0, i, line;
    for (i = 1; i < lines.length; i++) {
      line = lines[i].trim();
      if (!line) { continue; }
      if (line.charAt(0) === "#") {
        var c = line.indexOf(":"), tag = c < 0 ? line : line.slice(0, c), val = c < 0 ? "" : line.slice(c + 1);
        if (tag === "#EXT-X-STREAM-INF") { stream = attrs(val); pl.master = true; }
        else if (tag === "#EXT-X-MEDIA") {
          var a = attrs(val);
          pl.master = true;
          if (a.TYPE === "AUDIO") { pl.audio.push({ group: a["GROUP-ID"] || "", uri: a.URI ? abs(a.URI, base) : null, def: a.DEFAULT === "YES" }); }
        }
        else if (tag === "#EXT-X-TARGETDURATION") { pl.target = parseFloat(val) || 6; }
        else if (tag === "#EXT-X-MEDIA-SEQUENCE") { pl.seq = parseInt(val, 10) || 0; }
        else if (tag === "#EXT-X-ENDLIST") { pl.ended = true; }
        else if (tag === "#EXT-X-KEY") { var k = attrs(val); key = (k.METHOD && k.METHOD !== "NONE") ? k.METHOD : null; }
        else if (tag === "#EXT-X-MAP") { var mp = attrs(val); map = mp.URI ? { uri: abs(mp.URI, base) } : null; }
        else if (tag === "#EXT-X-DISCONTINUITY") { disc = true; }
        else if (tag === "#EXT-X-BYTERANGE") {
          var br = /^(\d+)(?:@(\d+))?/.exec(val);
          if (br) { var off = br[2] != null ? parseInt(br[2], 10) : next; range = [off, parseInt(br[1], 10)]; next = off + range[1]; }
        }
        else if (tag === "#EXTINF") { info = inf(val); }
        continue;
      }
      var uri = abs(line, base);
      if (!uri) { continue; }
      if (stream) {
        pl.variants.push({ uri: uri, bw: parseInt(stream.BANDWIDTH, 10) || 0, codecs: stream.CODECS || "",
                           audio: stream.AUDIO || "", res: stream.RESOLUTION || "" });
        stream = null;
        continue;
      }
      pl.segments.push({ uri: uri, dur: info ? (info.dur || pl.target) : pl.target, title: info ? info.title : "",
                         sn: pl.seq + pl.segments.length, disc: disc, key: key, map: map, range: range });
      info = null; disc = false; range = null;
    }
    return pl;
  }
  function audioCodec(codecs) {
    var list = String(codecs || "").split(",");
    for (var i = 0; i < list.length; i++) {
      var c = list[i].trim();
      if (/^(mp4a|opus|flac|fLaC|ac-3|ec-3|mp3)/i.test(c)) { return c; }
    }
    return "";
  }
  function pickVariant(pl) {
    var vs = pl.variants.map(function (v) {
      var c = String(v.codecs || "").toLowerCase();
      return { v: v, video: /(avc1|avc3|hvc1|hev1|vp09|vp8|av01|mp4v|dvh1|dvhe)/.test(c) || !!v.res,
               dolby: /(ac-3|ec-3)/.test(c) && !/(mp4a|mp3|opus|flac)/.test(c) };
    });
    var audioOnly = vs.filter(function (x) { return !x.video && !x.dolby; });
    if (audioOnly.length) {
      audioOnly.sort(function (a, b) { return b.v.bw - a.v.bw; });
      return { uri: audioOnly[0].v.uri, codecs: audioOnly[0].v.codecs };
    }
    var rend = pl.audio.filter(function (r) { return r.uri; });
    if (rend.length) {
      rend.sort(function (a, b) { return (b.def ? 1 : 0) - (a.def ? 1 : 0); });
      var user = vs.filter(function (x) { return x.v.audio === rend[0].group; })[0];
      return { uri: rend[0].uri, codecs: audioCodec(user ? user.v.codecs : "") };
    }
    var rest = vs.filter(function (x) { return !x.dolby; });
    if (!rest.length) { return { error: vs.length ? MSG.ac3 : MSG.notHls }; }
    rest.sort(function (a, b) { return a.v.bw - b.v.bw; });   // video too: the smallest; only its audio plays
    return { uri: rest[0].v.uri, codecs: audioCodec(rest[0].v.codecs), muxed: true };
  }

  // ---------------------------------------------------------------- ID3
  function id3Size(b, o) {
    return 10 + ss(b, o + 6) + ((b[o + 5] & 0x10) ? 10 : 0);
  }
  function isId3(b, o) { return b.length >= o + 10 && b[o] === 0x49 && b[o + 1] === 0x44 && b[o + 2] === 0x33; }
  function utf8(b) {
    try { return new TextDecoder("utf-8").decode(b); } catch (e) {}
    var s = str(b, 0, b.length);
    try { return decodeURIComponent(escape(s)); } catch (e2) { return s; }
  }
  function decodeText(b, enc) {
    var s = "", i = 0;
    if (enc === 1 || enc === 2) {
      var le = enc === 1;
      if (enc === 1 && b.length >= 2) {
        if (b[0] === 0xff && b[1] === 0xfe) { le = true; i = 2; } else if (b[0] === 0xfe && b[1] === 0xff) { le = false; i = 2; }
      }
      for (; i + 1 < b.length; i += 2) {
        var ch = le ? (b[i] | (b[i + 1] << 8)) : ((b[i] << 8) | b[i + 1]);
        if (!ch) { break; }
        s += String.fromCharCode(ch);
      }
      return s;
    }
    var n = 0;
    while (n < b.length && b[n]) { n++; }
    return enc === 3 ? utf8(b.subarray(0, n)) : str(b, 0, n);
  }
  function textFrame(d) { return d.length ? decodeText(d.subarray(1), d[0]) : ""; }
  function txxx(d) {
    if (!d.length) { return { d: "", v: "" }; }
    var enc = d[0], b = d.subarray(1), i = 0, w = (enc === 1 || enc === 2) ? 2 : 1;
    while (i + w <= b.length && !(b[i] === 0 && (w === 1 || b[i + 1] === 0))) { i += w; }
    return { d: decodeText(b.subarray(0, i), enc), v: decodeText(b.subarray(i + w), enc) };
  }
  function parseID3(b, o) {
    o = o || 0;
    if (!isId3(b, o)) { return null; }
    var ver = b[o + 3], size = id3Size(b, o), end = Math.min(b.length, o + 10 + ss(b, o + 6)), p = o + 10, f = {};
    if (b[o + 5] & 0x40) { p += ver === 4 ? ss(b, p) : u32(b, p) + 4; }
    var hl = ver === 2 ? 6 : 10;
    while (p + hl <= end) {
      var id = str(b, p, ver === 2 ? 3 : 4);
      var fs = ver === 2 ? ((b[p + 3] << 16) | (b[p + 4] << 8) | b[p + 5]) : (ver === 4 ? ss(b, p + 4) : u32(b, p + 4));
      if (!/^[A-Z0-9]{3,4}$/.test(id) || fs <= 0) { break; }
      var d = b.subarray(p + hl, Math.min(p + hl + fs, end));
      if (id === "TIT2" || id === "TT2") { f.title = textFrame(d); }
      else if (id === "TPE1" || id === "TP1") { f.artist = textFrame(d); }
      else if (id === "TXXX" || id === "TXX") { var x = txxx(d); if (/^streamtitle$/i.test(x.d)) { f.stream = x.v; } }
      p += hl + fs;
    }
    var t = clean(f.title), a = clean(f.artist);
    return { title: t ? (a ? a + " - " + t : t) : clean(f.stream), size: size };
  }
  function id3Title(b) {
    for (var o = 0; o < 16 && o < b.length; o++) {        // a timed-metadata cell may sit before the tag
      if (isId3(b, o)) { var t = parseID3(b, o); return t ? t.title : ""; }
    }
    return "";
  }

  // ------------------------------------------------------------- MPEG-TS
  function esKind(type, desc) {
    if (type === 0x0f) { return "aac"; }
    if (type === 0x03 || type === 0x04) { return "mp3"; }
    if (type === 0x11) { return "latm"; }
    if (type === 0x81 || type === 0x87) { return "ac3"; }
    if (type === 0x15) { return "id3"; }
    if (type === 0xcf || type === 0xc1 || type === 0xc2 || type === 0xdb) { return "encrypted"; }
    if (type === 0x1b || type === 0x24 || type === 0x02 || type === 0x10 || type === 0x01) { return "video"; }
    if (type === 0x06) {
      for (var i = 0; i + 2 <= desc.length; i += 2 + desc[i + 1]) {
        var tag = desc[i];
        if (tag === 0x6a || tag === 0x7a) { return "ac3"; }
        if (tag === 0x05) {
          var reg = str(desc, i + 2, 4);
          if (reg === "AC-3" || reg === "EAC3") { return "ac3"; }
          if (reg === "ID3 ") { return "id3"; }
        }
      }
    }
    return "other";
  }
  function section(pay) {
    var p = pay[0] + 1;
    if (p + 3 > pay.length) { return null; }
    var len = ((pay[p + 1] & 0x0f) << 8) | pay[p + 2];
    return { p: p, table: pay[p], end: Math.min(p + 3 + len - 4, pay.length) };
  }
  function pat(pay, st) {
    var s = section(pay);
    if (!s || s.table !== 0x00) { return; }
    for (var i = s.p + 8; i + 4 <= s.end; i += 4) {
      if (((pay[i] << 8) | pay[i + 1]) !== 0) { st.pmt = ((pay[i + 2] & 0x1f) << 8) | pay[i + 3]; return; }
    }
  }
  function pmt(pay, st) {
    var s = section(pay);
    if (!s || s.table !== 0x02) { return; }
    var i = s.p + 12 + (((pay[s.p + 10] & 0x0f) << 8) | pay[s.p + 11]), seen = [];
    st.apid = st.mpid = undefined;
    while (i + 5 <= s.end) {
      var type = pay[i], pid = ((pay[i + 1] & 0x1f) << 8) | pay[i + 2], el = ((pay[i + 3] & 0x0f) << 8) | pay[i + 4];
      var kind = esKind(type, pay.subarray(i + 5, Math.min(i + 5 + el, s.end)));
      seen.push(kind);
      if (st.apid === undefined && (kind === "aac" || kind === "mp3")) { st.apid = pid; st.audio = kind; }
      if (st.mpid === undefined && kind === "id3") { st.mpid = pid; }
      i += 5 + el;
    }
    st.seen = seen;
  }
  function pesDone(pid, st, out) {
    var cur = st.pes[pid];
    delete st.pes[pid];
    if (!cur) { return; }
    var b = cat(cur);
    if (b.length < 9 || b[0] !== 0 || b[1] !== 0 || b[2] !== 1) { return; }
    var len = (b[4] << 8) | b[5], start = 9 + b[8], stop = len ? Math.min(b.length, 6 + len) : b.length;
    if (start >= stop) { return; }
    (pid === st.apid ? out.es : out.meta).push(b.subarray(start, stop));
  }
  function resync(b, from) {
    for (var i = from; i + 188 <= b.length; i++) {
      if (b[i] === 0x47 && (i + 188 === b.length || b[i + 188] === 0x47)) { return i; }
    }
    return -1;
  }
  function demuxTS(b, st) {
    st.pes = st.pes || {};
    var out = { es: [], meta: [] }, o = resync(b, 0);
    while (o >= 0 && o + 188 <= b.length) {
      if (b[o] !== 0x47) { o = resync(b, o + 1); continue; }
      var pusi = (b[o + 1] & 0x40) !== 0, pid = ((b[o + 1] & 0x1f) << 8) | b[o + 2], afc = (b[o + 3] >> 4) & 3, p = o + 4;
      if (afc === 3) { p += 1 + b[o + 4]; }
      if ((afc === 1 || afc === 3) && p < o + 188) {
        var pay = b.subarray(p, o + 188);
        if (pid === 0) { if (pusi) { pat(pay, st); } }
        else if (pid === st.pmt) { if (pusi) { pmt(pay, st); } }
        else if (pid === st.apid || pid === st.mpid) {
          if (pusi) { pesDone(pid, st, out); st.pes[pid] = []; }
          if (st.pes[pid]) { st.pes[pid].push(pay); }
        }
      }
      o += 188;
    }
    if (st.apid !== undefined) { pesDone(st.apid, st, out); }
    if (st.mpid !== undefined) { pesDone(st.mpid, st, out); }
    if (st.apid === undefined) {
      var seen = st.seen || [];
      if (seen.indexOf("encrypted") >= 0) { throw encrypted("SAMPLE-AES"); }
      if (seen.indexOf("ac3") >= 0) { throw fail(MSG.ac3, true); }
      if (seen.indexOf("latm") >= 0) { throw fail(MSG.latm, true); }
      throw fail(MSG.noAudio, true);
    }
    return { kind: st.audio, data: cat(out.es), titles: out.meta.map(id3Title).filter(Boolean) };
  }

  // ------------------------------------------------- packed audio, fMP4
  function sniff(b) {
    if (b.length >= 188 && b[0] === 0x47 && (b.length < 376 || b[188] === 0x47)) { return "ts"; }
    var o = 0;
    while (isId3(b, o)) { o += id3Size(b, o); }
    if (o + 2 <= b.length && b[o] === 0xff) {
      if ((b[o + 1] & 0xf6) === 0xf0) { return "aac"; }
      if ((b[o + 1] & 0xe0) === 0xe0 && (b[o + 1] & 0x06) !== 0) { return "mp3"; }
    }
    if (o + 188 <= b.length && b[o] === 0x47 && b[o + 188] === 0x47) { return "ts"; }
    if (b.length >= 8 && /^(ftyp|styp|moof|sidx|emsg|prft|moov|free)$/.test(str(b, 4, 4))) { return "mp4"; }
    return "";
  }
  function packed(b, kind) {
    var o = 0, titles = [];
    while (isId3(b, o)) {
      var t = parseID3(b, o);
      if (t && t.title) { titles.push(t.title); }
      o += id3Size(b, o);
    }
    return { kind: kind, data: b.subarray(Math.min(o, b.length)), titles: titles };
  }
  function boxes(b, start, end, cb) {
    var o = start;
    while (o + 8 <= end) {
      var size = u32(b, o), type = str(b, o + 4, 4), h = 8;
      if (size === 1) { size = u32(b, o + 12) + u32(b, o + 8) * 4294967296; h = 16; }
      else if (size === 0) { size = end - o; }
      if (size < h || o + size > end) { return; }
      if (cb(type, o + h, o + size) === false) { return; }
      o += size;
    }
  }
  function mp4Audio(b) {
    // the handler of every track, and the first sound sample entry (mp4a, Opus, fLaC, ac-3 ...)
    var out = { handlers: [], entry: "" };
    function walk(start, end) {
      boxes(b, start, end, function (type, s, e) {
        if (type === "moov" || type === "trak" || type === "mdia" || type === "minf" || type === "stbl") { walk(s, e); }
        else if (type === "hdlr") { out.handlers.push(str(b, s + 8, 4)); }
        else if (type === "stsd" && !out.entry && out.handlers[out.handlers.length - 1] === "soun") { out.entry = str(b, s + 12, 4); }
      });
    }
    walk(0, b.length);
    return out;
  }
  function fmp4Codec(entry, codecs) {
    var c = audioCodec(codecs);
    if (/^(ac-3|ec-3)$/i.test(entry) || /^(ac-3|ec-3)/i.test(c)) { throw fail(MSG.ac3, true); }
    if (/^(enca|encv)$/.test(entry)) { throw encrypted("SAMPLE-AES"); }
    if (c && !/^mp3/i.test(c)) { return c; }
    if (entry === "Opus") { return "opus"; }
    if (entry === "fLaC") { return "flac"; }
    return "mp4a.40.2";
  }
  function unpack(b, st) {
    var kind = sniff(b);
    if (kind === "ts") { return demuxTS(b, st); }
    if (kind === "aac" || kind === "mp3") { return packed(b, kind); }
    if (kind === "mp4") { return { kind: "mp4", data: b, titles: [] }; }
    throw fail(MSG.form, true);
  }

  // -------------------------------------------------------------- player
  function attach(audio, url, opt) {
    opt = opt || {};
    var env = {
      MediaSource: opt.MediaSource || root.MediaSource || root.ManagedMediaSource || root.WebKitMediaSource,
      fetch: opt.fetch || (root.fetch ? root.fetch.bind(root) : null),
      URL: opt.URL || root.URL,
      setTimeout: opt.setTimeout || function (f, ms) { return setTimeout(f, ms); },     // never called as env.setTimeout:
      clearTimeout: opt.clearTimeout || function (id) { clearTimeout(id); },          // browsers refuse that ("Illegal invocation")
      AbortController: opt.AbortController || root.AbortController
    };
    var P = { dead: false, ms: null, sb: null, mime: "", codecs: "", media: "", target: 6, live: true,
              lastQ: -Infinity, queue: [], busy: false, timer: 0, ptimer: 0, ts: {}, maps: {}, map: "",
              titles: [], shown: null, fails: 0, segFails: 0, ended: false, ac: null, fmp4: "" };
    var ctl = { destroy: destroy, url: url, state: function () { return { mime: P.mime, media: P.media, queued: P.queue.length, live: P.live, last: P.lastQ }; } };

    function done(e) {
      if (P.dead) { return; }
      destroy();
      if (opt.onError) { try { opt.onError(e && e.hls ? e : fail("HOM3's HLS player stopped: " + ((e && e.message) || e), false)); } catch (x) {} }
    }
    function destroy() {
      if (P.dead) { return; }
      P.dead = true;
      env.clearTimeout(P.timer); env.clearTimeout(P.ptimer);
      try { if (P.ac) { P.ac.abort(); } } catch (e) {}
      try { audio.removeEventListener("timeupdate", onTime); } catch (e) {}
    }
    function signal() { return P.ac ? P.ac.signal : undefined; }
    function get(u, bin, range, seg) {
      var h = {};
      if (range) { h.Range = "bytes=" + range[0] + "-" + (range[0] + range[1] - 1); }
      return env.fetch(u, { cache: "no-store", credentials: "omit", mode: "cors", referrerPolicy: "no-referrer",
                           headers: h, signal: signal() }).then(function (r) {
        if (!r.ok) {
          var e = fail("The station answered " + r.status + " for " + (seg ? "a piece of its stream." : "its stream playlist."),
                       r.status === 401 || r.status === 403 || (!seg && (r.status === 404 || r.status === 410)));
          e.gone = !!seg && (r.status === 404 || r.status === 410);
          throw e;
        }
        return bin ? r.arrayBuffer().then(function (x) { return new Uint8Array(x); }) : r.text();
      }, function (e) {
        if (e && e.name === "AbortError") { throw e; }
        // is the station there at all? A no-cors request is answered (opaque)
        // when it is, and fails when it is not.
        return env.fetch(u, { cache: "no-store", credentials: "omit", mode: "no-cors", referrerPolicy: "no-referrer",
                              signal: signal() }).then(function () { throw fail(MSG.cors, true); }, function (e2) {
          if (e2 && e2.hls) { throw e2; }
          if (e2 && e2.name === "AbortError") { throw e2; }
          throw fail(MSG.reach, false);
        });
      });
    }
    function quiet(e) { return P.dead || (e && e.name === "AbortError"); }

    if (!env.MediaSource || !env.fetch || !env.URL) {
      env.setTimeout(function () { done(fail(MSG.noMse, true)); }, 0);
      return ctl;
    }
    try { P.ac = env.AbortController ? new env.AbortController() : null; } catch (e) { P.ac = null; }
    P.ms = new env.MediaSource();
    var objUrl = env.URL.createObjectURL(P.ms);
    function onOpen() {
      P.ms.removeEventListener("sourceopen", onOpen);
      try { env.URL.revokeObjectURL(objUrl); } catch (e) {}
      if (!P.dead) { top(); }
    }
    P.ms.addEventListener("sourceopen", onOpen);
    audio.addEventListener("timeupdate", onTime);
    audio.src = objUrl;

    // playlists
    function top() {
      get(url, false).then(function (text) {
        var pl = parsePlaylist(text, url);
        if (!pl.master) { P.media = url; return pl; }
        var ch = pickVariant(pl);
        if (ch.error) { throw fail(ch.error, true); }
        P.codecs = ch.codecs || "";
        return get(ch.uri, false).then(function (t2) {
          var p2 = parsePlaylist(t2, ch.uri);
          if (p2.master) { throw fail(MSG.notHls, true); }
          P.media = ch.uri;
          return p2;
        });
      }).then(function (pl) { media(pl, true); }).catch(function (e) { if (!quiet(e)) { done(e); } });
    }
    function media(pl, first) {
      if (P.dead) { return; }
      for (var i = 0; i < pl.segments.length; i++) {
        if (pl.segments[i].key) { throw encrypted(pl.segments[i].key); }
      }
      P.target = Math.max(1, Math.min(pl.target || 6, 30));
      P.live = !pl.ended;
      var segs = pl.segments, added = 0;
      if (segs.length) {
        var lo = segs[0].sn, hi = segs[segs.length - 1].sn;
        if (first) { P.lastQ = P.live ? segs[Math.max(0, segs.length - 3)].sn - 1 : lo - 1; }
        else if (lo > P.lastQ + 1) { P.lastQ = lo - 1; }                         // fell behind: skip ahead
        else if (hi < P.lastQ - 50) { P.lastQ = segs[Math.max(0, segs.length - 3)].sn - 1; }   // numbering restarted
      }
      segs.forEach(function (s) { if (s.sn > P.lastQ) { P.queue.push(s); P.lastQ = s.sn; added++; } });
      if (P.live) { P.timer = env.setTimeout(reload, (added ? P.target : P.target / 2) * 1000); }
      pump();
    }
    function reload() {
      if (P.dead) { return; }
      get(P.media, false).then(function (t) {
        var pl = parsePlaylist(t, P.media);
        if (pl.master) { throw fail(MSG.notHls, true); }
        P.fails = 0;
        media(pl, false);
      }).catch(function (e) {
        if (quiet(e)) { return; }
        if ((e && e.permanent) || ++P.fails >= 4) { done(e); return; }
        P.timer = env.setTimeout(reload, P.target * 1000);
      });
    }

    // segments
    function ahead() {
      var b = P.sb && P.sb.buffered;
      return (b && b.length) ? b.end(b.length - 1) - (audio.currentTime || 0) : 0;
    }
    function end() {
      var b = P.sb && P.sb.buffered;
      return (b && b.length) ? b.end(b.length - 1) : 0;
    }
    function pump() {
      if (P.dead || P.busy) { return; }
      env.clearTimeout(P.ptimer);
      if (!P.queue.length) { finish(); return; }
      if (ahead() > 30) { P.ptimer = env.setTimeout(pump, 1000); return; }
      var seg = P.queue.shift();
      P.busy = true;
      header(seg).then(function () { return get(seg.uri, true, seg.range, true); }).then(function (b) {
        return feed(seg, b);
      }).then(function () {
        P.busy = false; P.segFails = 0;
        pump();
      }, function (e) {
        P.busy = false;
        if (quiet(e)) { return; }
        if (e && e.gone) { pump(); return; }                          // expired from a live stream: next
        if ((e && e.permanent) || ++P.segFails >= 3) { done(e); return; }
        P.queue.unshift(seg);
        P.ptimer = env.setTimeout(pump, 1000);
      });
    }
    function header(seg) {
      if (!seg.map || P.maps[seg.map.uri]) { return Promise.resolve(); }
      return get(seg.map.uri, true, null, true).then(function (b) {
        var a = mp4Audio(b);
        if (a.handlers.indexOf("vide") >= 0) { throw fail(MSG.video, true); }
        if (a.handlers.indexOf("soun") < 0) { throw fail(MSG.noAudio, true); }
        P.maps[seg.map.uri] = { data: b, codec: fmp4Codec(a.entry, P.codecs) };
      });
    }
    function feed(seg, b) {
      var out = unpack(b, P.ts), codec = "";
      if (out.kind === "mp4") {
        if (!seg.map) { throw fail(MSG.noMap, true); }
        codec = P.maps[seg.map.uri].codec;
      }
      var mime = out.kind === "aac" ? "audio/aac" : out.kind === "mp3" ? "audio/mpeg" : "audio/mp4; codecs=\"" + codec + "\"";
      buffer(mime);
      var at = end(), chain = Promise.resolve();
      out.titles.concat(seg.title ? [seg.title] : []).forEach(function (t) { P.titles.push({ at: at, title: t }); });
      if (out.kind === "mp4" && P.map !== seg.map.uri) {
        var init = P.maps[seg.map.uri].data;
        chain = chain.then(function () { return append(init); }).then(function () { P.map = seg.map.uri; });
      }
      if (out.data.length) { chain = chain.then(function () { return append(out.data); }); }
      return chain.then(trim);
    }
    function buffer(mime) {
      if (P.sb && P.mime === mime) { return; }
      var MS = env.MediaSource;
      if (MS.isTypeSupported && !MS.isTypeSupported(mime)) { throw fail("This browser cannot play this station's audio (" + mime + ").", true); }
      if (P.sb) {
        if (typeof P.sb.changeType !== "function") { throw fail(MSG.changed, false); }
        P.sb.changeType(mime);
      } else {
        if (P.ms.readyState !== "open") { throw fail(MSG.decode, false); }
        P.sb = P.ms.addSourceBuffer(mime);
      }
      try { P.sb.mode = "sequence"; } catch (e) {}
      P.mime = mime; P.map = "";
    }
    function append(data, again) {
      return new Promise(function (ok, bad) {
        var sb = P.sb;
        function off() { sb.removeEventListener("updateend", fine); sb.removeEventListener("error", wrong); }
        function fine() { off(); ok(); }
        function wrong() { off(); bad(fail(MSG.decode, false)); }
        sb.addEventListener("updateend", fine);
        sb.addEventListener("error", wrong);
        try { sb.appendBuffer(data); }
        catch (e) {
          off();
          if (e && e.name === "QuotaExceededError" && !again) { cut(5).then(function () { return append(data, true); }).then(ok, bad); }
          else { bad(fail(MSG.decode, false)); }
        }
      });
    }
    function cut(keep) {
      var b = P.sb && P.sb.buffered, now = audio.currentTime || 0;
      if (!b || !b.length || P.sb.updating || now - b.start(0) <= keep) { return Promise.resolve(); }
      return new Promise(function (ok) {
        var sb = P.sb;
        function fin() { sb.removeEventListener("updateend", fin); ok(); }
        sb.addEventListener("updateend", fin);
        try { sb.remove(b.start(0), now - keep); } catch (e) { sb.removeEventListener("updateend", fin); ok(); }
      });
    }
    function trim() {
      var b = P.sb && P.sb.buffered;
      if (b && b.length && (audio.currentTime || 0) - b.start(0) > 90) { return cut(30); }
      return null;
    }
    function finish() {
      if (P.live || P.ended || P.busy || !P.ms || P.ms.readyState !== "open") { return; }
      if (P.sb && P.sb.updating) { P.ptimer = env.setTimeout(finish, 200); return; }
      P.ended = true;
      try { P.ms.endOfStream(); } catch (e) {}
    }
    function onTime() {
      var now = audio.currentTime || 0, show = null;
      while (P.titles.length && P.titles[0].at <= now + 0.3) { show = P.titles.shift().title; }
      if (show !== null && show !== P.shown) {
        P.shown = show;
        if (opt.onTitle) { try { opt.onTitle(show); } catch (e) {} }
      }
      if (!P.busy && P.queue.length && !P.dead) { pump(); }
    }
    return ctl;
  }

  function canPlay() {
    var MS = root.MediaSource || root.ManagedMediaSource || root.WebKitMediaSource;
    return !!(MS && root.fetch && (!MS.isTypeSupported || MS.isTypeSupported("audio/aac") || MS.isTypeSupported("audio/mp4; codecs=\"mp4a.40.2\"")));
  }

  return {
    version: 1, attach: attach, canPlay: canPlay, MSG: MSG,
    // the parts, for the tests
    parsePlaylist: parsePlaylist, pickVariant: pickVariant, parseID3: parseID3, demuxTS: demuxTS,
    sniff: sniff, unpack: unpack, mp4Audio: mp4Audio, inf: inf, audioCodec: audioCodec
  };
});

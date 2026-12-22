/* HOM3: how a value that came from outside is written into a page.
   H3E(v)  as text, or inside a quoted attribute value
   H3J(v)  inside a script string in an on... attribute
   H3U(v)  as a link or image address: http, https, mailto, tel, a path on
           this machine or an inline image; any other scheme becomes "#"
   Loaded first on every page (templates/_base.html). */
(function (w) {
  "use strict";
  var MAP = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"};
  function H3E(v) {
    return String(v).replace(/[&<>"'`]/g, function (c) { return MAP[c]; });
  }
  function H3J(v) {
    return String(v).replace(/[^A-Za-z0-9_.\-]/g, function (c) {
      return "\\u" + ("0000" + c.charCodeAt(0).toString(16)).slice(-4);
    });
  }
  function H3U(v) {
    var s = String(v == null ? "" : v);
    // browsers drop these characters before they read the scheme
    var bare = s.replace(/[\u0000-\u0020\u007f-\u00a0\u1680\u2000-\u200f\u2028\u2029\u202f\u205f\u3000\ufeff]/g, "");
    var m = /^([A-Za-z][A-Za-z0-9+.\-]*):/.exec(bare);
    if (m) {
      var scheme = m[1].toLowerCase();
      var ok = scheme === "http" || scheme === "https" || scheme === "mailto" || scheme === "tel" || scheme === "blob" ||
        (scheme === "data" && /^data:image\/(png|jpe?g|gif|webp|avif|bmp|x-icon)[;,]/i.test(bare));
      if (!ok) return "#";
    }
    return H3E(s);
  }
  w.H3E = H3E; w.H3J = H3J; w.H3U = H3U;
})(window);

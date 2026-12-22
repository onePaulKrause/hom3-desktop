/* Merged MEDIA console. bigopt fork + capture. ASCII. */
(function () {
  "use strict";
  var root = document.getElementById("hom3-media");
  if (!root || root.getAttribute("data-wired")) { return; }
  root.setAttribute("data-wired", "1");

  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"'`]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]; }); }
  var reduce = window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function show(mode) {
    $("m1-fork").hidden = true;
    $("m1-shell").hidden = false;
    var s = (mode === "s");
    $("m1-seg-s").classList.toggle("on", s);
    $("m1-seg-c").classList.toggle("on", !s);
    $("m1-stream").hidden = !s;
    $("m1-create").hidden = s;
    if (s) { loadGrid(); }
  }
  function toFork() {
    $("m1-shell").hidden = true;
    $("m1-fork").hidden = false;
  }

  function loadGrid() {
    fetch("/media/library").then(function (r) { return r.json(); })
      .then(function (d) {
        var items = d.items || [];
        $("m1-grid").innerHTML = items.length ? items.map(function (m) {
          return '<div class="m1-tile' + (m.verified ? " ok" : "") + '">' +
            (m.verified ? '<span class="m1-tick">SHA OK</span>' : "") +
            '<span class="m1-name">' + esc(m.name) + "</span></div>";
        }).join("") :
          '<div class="m1-empty">no media yet -- switch to CREATE</div>';
      }).catch(function () {
        $("m1-grid").innerHTML = '<div class="m1-empty">library unavailable</div>';
      });
  }

  Array.prototype.forEach.call(root.querySelectorAll(".m1-opt"),
    function (b) {
      b.onclick = function () {
        var mode = b.getAttribute("data-mode");
        b.classList.add("win");
        setTimeout(function () { show(mode); }, reduce ? 0 : 360);
      };
    });
  $("m1-seg-s").onclick = function () { show("s"); };
  $("m1-seg-c").onclick = function () { show("c"); };

  /* ---- capture: getUserMedia + MediaRecorder, save on stop ---- */
  var rec = null, chunks = [], stream = null, timer = null, active = null;

  function stopTracks() {
    if (stream) {
      stream.getTracks().forEach(function (t) { t.stop(); });
      stream = null;
    }
  }

  function saveBlob(kind, blob) {
    fetch("/media/save?kind=" + encodeURIComponent(kind), {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: blob
    }).then(function (r) { return r.json(); }).then(function () {
      loadGrid();
    }).catch(function () {});
  }

  function startCapture(kind, btn) {
    var media;
    if (kind === "audio") {
      media = navigator.mediaDevices.getUserMedia({ audio: true });
    } else if (kind === "screen") {
      media = navigator.mediaDevices.getDisplayMedia({ video: true });
    } else {
      media = navigator.mediaDevices.getUserMedia({ video: true, audio: true });
    }
    media.then(function (s) {
      stream = s;
      chunks = [];
      rec = new MediaRecorder(s);
      rec.ondataavailable = function (e) {
        if (e.data && e.data.size) { chunks.push(e.data); }
      };
      rec.onstop = function () {
        stopTracks();
        var blob = new Blob(chunks, { type: "video/webm" });
        if (blob.size) { saveBlob(kind, blob); }
      };
      rec.start();
      active = btn;
      btn.classList.add("rec");
      var start = Date.now();
      var tm = btn.querySelector(".m1-timer");
      timer = setInterval(function () {
        var sec = Math.floor((Date.now() - start) / 1000);
        tm.textContent = "REC " + Math.floor(sec / 60) + ":" +
          ("0" + (sec % 60)).slice(-2);
      }, 250);
    }).catch(function () {
      btn.querySelector(".m1-timer").textContent = "no device/permission";
    });
  }

  function stopCapture(btn) {
    clearInterval(timer);
    btn.classList.remove("rec");
    btn.querySelector(".m1-timer").textContent = "";
    if (rec && rec.state !== "inactive") { rec.stop(); }
    rec = null; active = null;
  }

  Array.prototype.forEach.call(root.querySelectorAll(".m1-cap-b"),
    function (btn) {
      btn.onclick = function () {
        var kind = btn.getAttribute("data-kind");
        if (active === btn) { stopCapture(btn); return; }
        if (active) { stopCapture(active); }
        if (!navigator.mediaDevices) {
          btn.querySelector(".m1-timer").textContent = "capture unsupported";
          return;
        }
        startCapture(kind, btn);
      };
    });

  document.addEventListener("keydown", function (e) {
    if ($("hom3-media") !== root) { return; }
    if (e.key === "Escape" && !$("m1-shell").hidden) { toFork(); }
  });
})();

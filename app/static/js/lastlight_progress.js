/* LastLight PROGRESSION BANNER. Driven by the game's own
   /api/lastlight/journey (the derived read-model over the signed
   quest chain). Makes the shore legible: where you are, what clears
   the stage, and the moment the next stage opens. Additive only. */
(function () {
  "use strict";
  function esc(s) { return String(s).replace(/[&<>"'`]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]; }); }
  var last = null;

  function mount() {
    if (document.getElementById("ll-progress")) return true;
    var stage = document.querySelector(".ll-stage");
    var cv = stage || document.querySelector("canvas");
    if (!cv) return false;
    var bar = document.createElement("div");
    bar.id = "ll-progress";
    bar.className = "llp";
    bar.innerHTML =
      '<div class="llp-row">' +
      '<span class="llp-stage" id="llp-stage">the shore</span>' +
      '<span class="llp-dots" id="llp-dots"></span>' +
      '<span class="llp-obj" id="llp-obj"></span>' +
      '<button type="button" class="llp-how" id="llp-how-btn">' +
      'HOW THE SHORE WORKS</button></div>' +
      '<div class="llp-hownote" id="llp-how" hidden>' +
      'The shore is a quest chain: <b>Driftwake &rarr; The Salt' +
      ' March &rarr; Hollowtide</b>. To advance: <b>accept the' +
      ' stage quest</b>, then <b>clear every echo wave</b> (the' +
      ' counter above tracks it). When the last wave falls, the' +
      ' threshold crosses on its own -- the world recolors and the' +
      ' next stage opens. Cleared stages read KEPT on the rail.' +
      '</div>' +
      '<div class="llp-toast" id="llp-toast" hidden></div>';
    var host = stage ? stage.parentNode : cv.parentNode;
    var ref = stage || cv;
    host.insertBefore(bar, ref);
    document.getElementById("llp-how-btn").onclick = function () {
      var h = document.getElementById("llp-how");
      h.hidden = !h.hidden;
    };
    return true;
  }

  function paint(j) {
    var stages = j.stages || [];
    var cur = stages[j.current] || stages[0] || {};
    document.getElementById("llp-stage").textContent =
      (cur.name || cur.title || "the shore");
    document.getElementById("llp-dots").innerHTML =
      stages.map(function (s) {
        var cls = s.status === "cleared" ? "kept" :
          (s.status === "current" ? "here" : "locked");
        return '<span class="llp-dot ' + cls + '" title="' +
          esc(s.name || s.title || "") + '"></span>';
      }).join("");
    var obj = "";
    if (cur.progress) obj = esc(String(cur.progress));
    else if (typeof cur.cleared_waves === "number" &&
             typeof cur.total_waves === "number")
      obj = "clear the echo waves -- " + cur.cleared_waves + "/" +
        cur.total_waves;
    else if (cur.objective) obj = esc(cur.objective);
    else if (cur.status === "current")
      obj = "accept the quest, then clear every echo wave";
    document.getElementById("llp-obj").textContent = obj;
    if (last !== null && j.current > last) {
      var nxt = stages[j.current] || {};
      var t = document.getElementById("llp-toast");
      t.innerHTML = "THE THRESHOLD CROSSES &mdash; <b>" +
        esc(nxt.name || "the next stage") + "</b> OPENS";
      t.hidden = false;
      setTimeout(function () { t.hidden = true; }, 6000);
    }
    last = j.current;
  }

  function poll() {
    fetch("/api/lastlight/journey")
      .then(function (r) { return r.json(); })
      .then(function (j) { if (j && j.stages) paint(j); })
      .catch(function () {});
  }

  function start() {
    var tries = 0;
    var t = setInterval(function () {
      tries += 1;
      if (mount() || tries >= 24) {
        clearInterval(t);
        if (document.getElementById("ll-progress")) {
          poll();
          setInterval(poll, 5000);
        }
      }
    }, 250);
  }
  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", start);
  else start();
})();

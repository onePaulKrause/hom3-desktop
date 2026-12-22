/* VOICES OF THE SHORE. Stage-aware characters and
   dialogue on every level, driven by the game's own journey API.
   Shows the current stage's characters, rotates their lines, plays
   the entry beat on arrival and the clear beat at the threshold.
   Mirrors the data appended to lastlight_content.py so the engine's
   T-to-talk system can adopt the same characters natively. Additive
   only; the game is never touched. */
(function () {
  "use strict";
  var V = {
    driftwake: {
      entry: "Dusk again. The echoes beat you ashore.",
      clear: "The shoreline holds. Walk while it does.",
      npcs: [["The Keeper", "#d9a441"], ["Sable", "#8895a5"],
             ["Widow Tarrant", "#e0b35d"]],
      lines: [
        ["The Keeper", "Mind the logs on the tide-line. What the" +
         " sea leaves, it leaves on purpose."],
        ["The Keeper", "Clear the waves and the threshold opens" +
         " itself. The shore keeps its own ledger."],
        ["Sable", "*low growl toward the water*"],
        ["Widow Tarrant", "My beacons burn while I have matches." +
         " Bring dry ones and they burn longer."],
        ["The Keeper", "You are not the first light to walk this" +
         " sand. Be the one that does not go out."]]
    },
    salt_march: {
      entry: "Brine in the air. The march drinks your footsteps.",
      clear: "The march releases you. It keeps the boots.",
      npcs: [["Quartermaster Vesh", "#7dd3a8"],
             ["Brother Caul", "#6fd0a8"],
             ["The Drowned Pilot", "#5da9e0"]],
      lines: [
        ["Quartermaster Vesh", "Fair weight, fair trade. Three of" +
         " those and I will open the sealed manifest."],
        ["Brother Caul", "Sit by the brazier. A hundred of anything" +
         " mends here, once a night."],
        ["The Drowned Pilot", "Ask your heading. One answer per" +
         " crossing. Then I ask mine."],
        ["Quartermaster Vesh", "The dead do not barter. It is" +
         " their one honest quality."],
        ["Brother Caul", "Carry a name to the wall for me. The" +
         " wall is patient. I am less so."]]
    },
    hollowtide: {
      entry: "The color goes out of the world here. Hold your own.",
      clear: "Even the hollow keeps a threshold. You kept yours.",
      npcs: [["Marlowe", "#e8e6df"], ["The Collector", "#b98ad4"],
             ["The Keeper", "#d9a441"]],
      lines: [
        ["Marlowe", "The map corrects itself in places nobody" +
         " changed. Bring me readings. Bring me anything."],
        ["The Collector", "Everything has a weight in supplies." +
         " Even that. ESPECIALLY that."],
        ["The Keeper", "This far out the lamp is the only" +
         " argument. Make it loudly."],
        ["Marlowe", "Three roads seal this shore. I have drawn" +
         " two. The third draws itself."],
        ["The Collector", "Sell me nothing, then. The nights grow" +
         " darker on their own schedule. Mostly."]]
    }
  };
  var ORDER = ["driftwake", "salt_march", "hollowtide"];
  var cur = null, lineIdx = 0, timer = null;

  function esc(s) { return String(s).replace(/[&<>"'`]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]; }); }
  function el(i) { return document.getElementById(i); }

  function slugOf(stage, idx) {
    var n = (stage && (stage.id || stage.slug || stage.name) ||
             "").toLowerCase().replace(/[^a-z0-9]+/g, "_")
      .replace(/^the_/, "").replace(/^_+|_+$/g, "");
    if (V[n]) return n;
    return ORDER[Math.min(idx, ORDER.length - 1)];
  }

  function mount() {
    if (el("ll-voices")) return true;
    var anchor = el("ll-progress") ||
      document.querySelector(".ll-stage") ||
      document.querySelector("canvas");
    if (!anchor) return false;
    var box = document.createElement("div");
    box.id = "ll-voices";
    box.className = "llv";
    box.innerHTML =
      '<div class="llv-row">' +
      '<span class="llv-title">Voices of the Shore</span>' +
      '<span class="llv-npcs" id="llv-npcs"></span></div>' +
      '<div class="llv-beat" id="llv-beat" hidden></div>' +
      '<div class="llv-line" id="llv-line"></div>';
    anchor.parentNode.insertBefore(box, anchor.nextSibling);
    return true;
  }

  function showStage(slug, isEntry) {
    var z = V[slug];
    if (!z) return;
    el("llv-npcs").innerHTML = z.npcs.map(function (n) {
      return '<span class="llv-npc"><span class="llv-dot"' +
        ' style="background:' + H3E(n[1]) + '"></span>' + esc(n[0]) +
        '</span>';
    }).join("");
    if (isEntry) {
      var b = el("llv-beat");
      b.textContent = z.entry;
      b.hidden = false;
      setTimeout(function () { b.hidden = true; }, 7000);
    }
    lineIdx = 0;
    rotate(slug);
    if (timer) clearInterval(timer);
    timer = setInterval(function () { rotate(slug); }, 6000);
  }

  function rotate(slug) {
    var z = V[slug];
    if (!z) return;
    var pair = z.lines[lineIdx % z.lines.length];
    lineIdx += 1;
    el("llv-line").innerHTML = '<b>' + esc(pair[0]) + ':</b> ' +
      esc(pair[1]);
  }

  function poll() {
    fetch("/api/lastlight/journey")
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j || !j.stages) return;
        var idx = j.current || 0;
        var slug = slugOf(j.stages[idx], idx);
        if (slug !== cur) {
          var wasCleared = cur && V[cur];
          if (wasCleared) {
            var b = el("llv-beat");
            b.textContent = V[cur].clear;
            b.hidden = false;
            setTimeout(function () {
              b.hidden = true;
              showStage(slug, true);
            }, 3500);
          } else {
            showStage(slug, true);
          }
          cur = slug;
        }
      }).catch(function () {});
  }

  function start() {
    var tries = 0;
    var t = setInterval(function () {
      tries += 1;
      if (mount() || tries >= 24) {
        clearInterval(t);
        if (el("ll-voices")) { poll(); setInterval(poll, 5000); }
      }
    }, 250);
  }
  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", start);
  else start();
})();

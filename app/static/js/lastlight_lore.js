/* THE SHORE BIBLE, in the room. A tabbed Lore Archive
   below the Depth Codex: Cosmology / Ages / Factions / Legends /
   Chronicles / Volumes / The Three Roads. Stage-aware (the current
   zone's chronicle is marked HERE via the journey API); volumes open
   as readable pages -- paired sources per zone that ARGUE. Mirrors
   the data appended to lastlight_content.py; dispatches
   lastlight:lore-ready for native adoption. Additive only. */
(function () {
  "use strict";
  var LORE = {
    forces: [
      ["The Light", "keeps what is tended",
       "A kept flame keeps its keeper.",
       "lanterns, beacons, the point"],
      ["The Undertow", "keeps what is owed",
       "The sea forgets nothing it has touched.",
       "brine, bells heard underwater, the drowned"],
      ["The Ledger", "keeps what is true",
       "What is recorded cannot be untaken; what is unrecorded" +
       " never held.", "notches, manifests, the chain of names"]],
    note: "The Light and the Undertow contend. The Ledger only" +
      " counts. On the Night of Bells, all three signed the same" +
      " page -- nobody agrees in which hand.",
    ages: [
      ["The First Kindling", "The point is raised; the first" +
       " Keeper trades a name to the Ledger for a flame that" +
       " argues back."],
      ["The Long Watch", "Nine generations keep the chain of" +
       " beacons. The Salt Court forms below, keeping its own" +
       " ledger of the unreturned."],
      ["The Night of Bells", "Every bell on the shore rings once," +
       " uncommanded. The tide comes in standing. The chapel bell" +
       " cracks. Accounts differ on everything except the hour."],
      ["The Last Light (now)", "One lamp still argues. Three roads" +
       " seal the shore. The last page is dated tomorrow."]],
    factions: [
      ["Keepers of the Point", "light",
       "relight the beacon chain end to end",
       "the lamp has started answering, and the order is divided" +
       " on whether to listen",
       "if the chain lights, the Undertow recedes -- and the Court" +
       " calls that theft"],
      ["The Salt Court", "undertow",
       "collect the arrears -- every name the sea touched and the" +
       " shore kept",
       "the Court is lawful; it does not raid, it FORECLOSES, and" +
       " it believes the living are in default",
       "the Echo Choir is its voice; the waves you clear are its" +
       " writs"],
      ["The Collectors' Concord", "ledger",
       "acquire everything that carries a weight",
       "impeccable manners, dry boots, and every relic sold makes" +
       " the nights measurably darker",
       "trades with both sides; keeps the only complete manifest" +
       " of what the shore has lost"],
      ["The Cartographers' Remnant", "ledger",
       "draw the third road before it draws itself",
       "the map self-corrects in places nobody changed; Marlowe" +
       " insists that is the map WORKING",
       "two sealed roads are drawn; whoever holds the finished" +
       " chart chooses the ending"]],
    legends: [
      ["The Warding Lantern",
       "First Kindling -- glass blown from beacon sand, oil that" +
       " has never been replenished",
       "every Keeper of the Point, hand to hand, unbroken",
       "held the point alone through the Night of Bells; the tide" +
       " stood in the doorway and did not cross",
       "each bearer leaves one memory in the flame; none may" +
       " choose which",
       "it has never gone out -- but the oil line has never moved" +
       " either"],
      ["The Long-Nine",
       "Long Watch -- the point's signal gun, re-bored by the last" +
       " armorer of the south light",
       "fired twice a generation to prove the watch; Widow Tarrant" +
       " holds the tally",
       "its shot is entered in the Ledger before it lands",
       "the report is heard underwater, and answered",
       "the ninth notch on the barrel predates the gun"],
      ["The Daybreak Repeater",
       "Concord work -- no maker's mark, which is itself a maker's" +
       " mark",
       "sold four times, returned three; the Collector will not" +
       " say by whom",
       "ended a night shift at the breakwater that had lasted" +
       " eleven days",
       "whoever lights it owes the Concord one unspecified" +
       " acquisition",
       "its volleys land in threes; the third strikes something" +
       " no one else sees"],
      ["Keel-Splitter",
       "Long Watch -- shipbreaker's axe from the yards, tempered" +
       " in bilge and prayer",
       "no named owner survives two seasons; it is loaned, never" +
       " given",
       "scuttled the Salt Court's foreclosure barge at the mouth" +
       " of Hollowtide",
       "what it ends stays ended -- including three roads it has" +
       " already closed elsewhere",
       "the haft is newer than the head, always, no matter when" +
       " you look"],
      ["The Stormglass Staff",
       "Night of Bells -- a barometer fused into driftwood by the" +
       " hour itself",
       "refused by the Keepers, catalogued by the Concord, stolen" +
       " by the Remnant",
       "read the anomaly at the march and slowed the standing tide" +
       " long enough to count it",
       "the glass falls when its bearer lies",
       "it reads weather that has not happened; twice now it has" +
       " been right early"],
      ["The Twin Bells",
       "cast from the cracked chapel bell after the Night;" +
       " lead-filled, knuckle-strapped",
       "Brother Caul blesses them; he will not touch them",
       "their peal turns the dead toward SOUND, and once turned a" +
       " whole writ back into the water",
       "the faithful they call are not always living",
       "struck together they ring a third note; the chapel" +
       " registry lists three bells"]],
    chronicles: {
      driftwake: ["Driftwake",
        "the landing beach and the first light -- where names were" +
        " entered on arrival",
        "the logs came ashore stacked, as if unloaded; the" +
        " Keeper's dog would not stop pointing at the water",
        "who stacked the logs -- and why in cords, like payment",
        "the FIRST ROAD is the beacon chain relit -- it begins" +
        " here"],
      salt_march: ["The Salt March",
        "the drowned fields -- richest soil on the shore, one" +
        " flood a generation as rent",
        "the rent came due all at once; the Court holds the march" +
        " as collateral",
        "why the Court forecloses but never occupies",
        "the SECOND ROAD is the arrears paid -- Vesh knows the sum" +
        " and will not name it"],
      hollowtide: ["Hollowtide",
        "the far anchorage, where color goes to settle its" +
        " accounts",
        "nothing. Hollowtide has no account of the Night at all --" +
        " the only blank page on the shore",
        "what did Hollowtide trade to be left out of that page",
        "the THIRD ROAD draws itself -- Marlowe's map corrects" +
        " toward here"]},
    volumes: [
      ["driftwake", "The Keeper's Log, Vol. IX", [
        "Bells at the third hour. All of them. I rang nothing.",
        "The tide stood in the door like a man deciding. The lamp" +
        " spoke first. I will not write what it said.",
        "Logs on the beach at dawn, corded and stacked. We did not" +
        " cut them. I have entered them as PAYMENT RECEIVED," +
        " sender unknown, and I am afraid of my own handwriting."]],
      ["driftwake", "Writ of the Salt Court (recovered," +
       " waterlogged)", [
        "Entered: the shore remains in default. The kindling of" +
        " lights against collection is noted as obstruction.",
        "Entered: payment of timber tendered at the landing beach" +
        " was NOT of our issue. A third hand writes in this" +
        " account.",
        "Entered: the lamp at the point is hereby disputed. It" +
        " burns oil that was never owed to it."]],
      ["salt_march", "Chapel Registry, final pages", [
        "Buried the parish. The bell cracked at the last name," +
        " which I take as the bell's own signature.",
        "They came back polite. That is the part the histories" +
        " will not believe.",
        "I bless the Twin Bells and will not hold them. A tool" +
        " that calls the faithful should not care whether the" +
        " faithful are breathing."]],
      ["salt_march", "Quartermaster's Manifest (sealed stock)", [
        "The Court pays in salvage and never haggles. Honest" +
        " custom. I hate it.",
        "Caul says they came back polite. They came back ITEMIZED." +
        " There is a difference and it is the whole difference.",
        "Sum of the arrears: known. Price of knowing: higher. Ask" +
        " me when you can afford both."]],
      ["hollowtide", "Corrections to the Chart, unnumbered", [
        "The map moved the anchorage eleven feet. I measured. The" +
        " ANCHORAGE moved eleven feet. The map was early.",
        "Hollowtide has no entry for the Night. Either nothing" +
        " happened here, or the entry was the price of it.",
        "The third road is drawing itself toward the hollow. I" +
        " have stopped correcting it. One of us is the" +
        " instrument."]],
      ["hollowtide", "Catalogue of the Concord, p. 404", [
        "Item: one blank page, provenance Hollowtide, Night of" +
        " Bells. Priceless, therefore for sale.",
        "Marlowe calls the chart an instrument. A chart that moves" +
        " anchorages is not an instrument. It is a WILL, and wills" +
        " have executors.",
        "The nights darken on schedule. I keep the schedule. Do" +
        " not mistake bookkeeping for causation -- or do. The" +
        " price is the same."]]],
    roads: [
      "One road is LIT: beacon to beacon, the chain remade, the" +
      " Undertow shown its ebb.",
      "One road is PAID: the arrears met in full, the Court" +
      " satisfied, the march given back its mornings.",
      "One road DRAWS ITSELF: toward the blank page, where the" +
      " Ledger keeps what neither Light nor Undertow may."]
  };
  var ORDER = ["driftwake", "salt_march", "hollowtide"];
  var TABS = ["Cosmology", "Ages", "Factions", "Legends",
              "Chronicles", "Volumes", "The Three Roads"];
  var curZone = "driftwake";

  function esc(s) { return String(s).replace(/[&<>"'`]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]; }); }

  function tabBody(i) {
    if (i === 0) {
      return LORE.forces.map(function (f) {
        return '<div class="lb-card lb-' + f[0].split(" ").pop()
          .toLowerCase() + '"><div class="lb-name">' + esc(f[0]) +
          '</div><div class="lb-k">' + esc(f[1]) + '</div>' +
          '<div class="lb-law">&ldquo;' + esc(f[2]) +
          '&rdquo;</div><div class="lb-sign">signs: ' + esc(f[3]) +
          '</div></div>';
      }).join("") + '<div class="lb-note">' + esc(LORE.note) +
        '</div>';
    }
    if (i === 1) {
      return '<div class="lb-timeline">' +
        LORE.ages.map(function (a, n) {
          return '<div class="lb-age"><span class="lb-agedot">' +
            (H3E(n) + 1) + '</span><div><div class="lb-name">' +
            esc(a[0]) + '</div><div class="lb-body">' + esc(a[1]) +
            '</div></div></div>';
        }).join("") + '</div>';
    }
    if (i === 2) {
      return LORE.factions.map(function (f) {
        return '<div class="lb-card"><div class="lb-name">' +
          esc(f[0]) + ' <span class="lb-force lb-' + H3E(f[1]) + '">' +
          H3E(f[1]) + '</span></div>' +
          '<div class="lb-body"><b>goal:</b> ' + esc(f[2]) +
          '</div><div class="lb-body"><b>tension:</b> ' + esc(f[3]) +
          '</div><div class="lb-body"><b>stake:</b> ' + esc(f[4]) +
          '</div></div>';
      }).join("");
    }
    if (i === 3) {
      return LORE.legends.map(function (g) {
        return '<div class="lb-card lb-legend">' +
          '<div class="lb-name">' + esc(g[0]) + '</div>' +
          '<div class="lb-body"><b>forged:</b> ' + esc(g[1]) +
          '</div><div class="lb-body"><b>lineage:</b> ' + esc(g[2]) +
          '</div><div class="lb-body"><b>deed:</b> ' + esc(g[3]) +
          '</div><div class="lb-body"><b>cost:</b> ' + esc(g[4]) +
          '</div><div class="lb-q">? ' + esc(g[5]) + '</div></div>';
      }).join("");
    }
    if (i === 4) {
      return ORDER.map(function (z) {
        var c = LORE.chronicles[z];
        var here = z === curZone;
        return '<div class="lb-card' + (here ? " lb-here" : "") +
          '"><div class="lb-name">' + esc(c[0]) +
          (here ? ' <span class="lb-herebadge">YOU ARE HERE' +
           '</span>' : "") + '</div>' +
          '<div class="lb-body"><b>was:</b> ' + esc(c[1]) + '</div>' +
          '<div class="lb-body"><b>that night:</b> ' + esc(c[2]) +
          '</div><div class="lb-q">? ' + esc(c[3]) + '</div>' +
          '<div class="lb-road">' + esc(c[4]) + '</div></div>';
      }).join("");
    }
    if (i === 5) {
      return LORE.volumes.map(function (v, n) {
        return '<div class="lb-vol" data-vol="' + H3E(n) + '">' +
          '<button type="button" class="lb-volbtn">' +
          '<span class="lb-volzone">' + esc(v[0].replace("_", " ")) +
          '</span> ' + esc(v[1]) + '</button>' +
          '<div class="lb-pages" hidden>' + v[2].map(function (e) {
            return '<p class="lb-entry">' + esc(e) + '</p>';
          }).join("") + '</div></div>';
      }).join("") + '<div class="lb-note">Two sources per zone.' +
        ' They do not agree. That is the point.</div>';
    }
    return '<div class="lb-roads">' + LORE.roads.map(function (r) {
      return '<div class="lb-road lb-card">' + esc(r) + '</div>';
    }).join("") + '<div class="lb-note">Three sealed endings. The' +
      ' shore keeps all three roads open until one is walked.' +
      '</div></div>';
  }

  function render(active) {
    var head = TABS.map(function (t, i) {
      return '<button type="button" class="lb-tab' +
        (i === active ? " on" : "") + '" data-tab="' + H3E(i) + '">' +
        esc(t) + '</button>';
    }).join("");
    var box = document.getElementById("lb-inner");
    box.innerHTML = '<div class="lb-tabs">' + head + '</div>' +
      '<div class="lb-body-host">' + tabBody(active) + '</div>';
    Array.prototype.forEach.call(
      box.querySelectorAll(".lb-tab"), function (b) {
        b.onclick = function () {
          render(parseInt(b.getAttribute("data-tab"), 10));
        };
      });
    Array.prototype.forEach.call(
      box.querySelectorAll(".lb-volbtn"), function (b) {
        b.onclick = function () {
          var pg = b.parentNode.querySelector(".lb-pages");
          pg.hidden = !pg.hidden;
        };
      });
  }

  function mount() {
    if (document.getElementById("ll-lore")) return true;
    var after = document.getElementById("ll-codex") ||
      document.querySelector(".ll-stage") ||
      document.querySelector("canvas");
    if (!after) return false;
    var box = document.createElement("div");
    box.id = "ll-lore";
    box.className = "lb";
    box.innerHTML =
      '<button type="button" class="lb-toggle" id="lb-toggle">' +
      'THE SHORE BIBLE -- cosmology, factions, legends, volumes' +
      ' <span id="lb-arrow">&#9662;</span></button>' +
      '<div class="lb-wrap" id="lb-body" hidden>' +
      '<div id="lb-inner"></div></div>';
    after.parentNode.insertBefore(box, after.nextSibling);
    document.getElementById("lb-toggle").onclick = function () {
      var b = document.getElementById("lb-body");
      b.hidden = !b.hidden;
      document.getElementById("lb-arrow").innerHTML =
        b.hidden ? "&#9662;" : "&#9652;";
      if (!b.hidden && !document.querySelector(".lb-tab"))
        render(0);
    };
    try { window.LastLightLore = LORE; } catch (e) {}
    try {
      document.dispatchEvent(new CustomEvent("lastlight:lore-ready",
        { detail: LORE }));
    } catch (e) {}
    return true;
  }

  function poll() {
    fetch("/api/lastlight/journey")
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j || !j.stages) return;
        var idx = j.current || 0;
        var st = j.stages[idx] || {};
        var n = (st.id || st.slug || st.name || "").toLowerCase()
          .replace(/[^a-z0-9]+/g, "_").replace(/^the_/, "")
          .replace(/^_+|_+$/g, "");
        curZone = LORE.chronicles[n] ? n :
          ORDER[Math.min(idx, ORDER.length - 1)];
        var on = document.querySelector(".lb-tab.on");
        if (on && on.getAttribute("data-tab") === "4") render(4);
      }).catch(function () {});
  }

  function start() {
    var tries = 0;
    var t = setInterval(function () {
      tries += 1;
      if (mount() || tries >= 24) {
        clearInterval(t);
        if (document.getElementById("ll-lore")) {
          poll();
          setInterval(poll, 6000);
        }
      }
    }, 250);
  }
  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", start);
  else start();
})();

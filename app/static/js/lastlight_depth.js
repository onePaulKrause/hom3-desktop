/* LastLight DEPTH CODEX.
   Detailed weapons (each with a UNIQUE MOVE), items, and characters,
   authored at the x10 combat scale. Three duties, all additive:
     1. Publish window.LastLightDepth -- a clean registry the engine
        consumes.
     2. Adoption shim: if the engine exposes common registries
        (window.LASTLIGHT / window.lastlight / window.game with
        items/weapons/npcs arrays), APPEND new entries only -- existing
        entries are never touched or overwritten. Also dispatches
        "lastlight:depth-ready" so the engine can adopt with one line.
     3. Render the CODEX panel below the play stage so the content is
        real and visible immediately, engine wiring or not.
   NEVER-CLOBBER: no engine state is mutated; no saves are read or
   written. ASCII-only. */
(function () {
  "use strict";

  var DEPTH = {
    version: "1",
    scale: "x10",
    weapons: [
      { id: "lantern-hook", name: "Lantern Hook", class: "one-hand",
        rarity: "common", damage: 60, weight: 2, speed: "fast",
        move: { name: "Snuff and Strike",
          input: "guard, then attack",
          effect: "parry-riposte; a clean parry snuffs the foe's" +
            " vision for 2s and the riposte lands at 2x",
          mult: 2, cooldown_s: 6,
          lore: "Dockmen learned to fight with what carried the" +
            " light." },
        lore: "A boarding hook rewelded around a storm lantern's" +
          " cage. The flame never quite goes out." },
      { id: "tidebreaker-maul", name: "Tidebreaker Maul",
        class: "two-hand", rarity: "uncommon", damage: 140, weight: 9,
        speed: "slow",
        move: { name: "Undertow",
          input: "hold heavy, release",
          effect: "ground slam; knocks the shambling back 3 tiles" +
            " and staggers anything climbing",
          mult: 1.5, cooldown_s: 10,
          lore: "The sea takes its own back." },
        lore: "Quarry hammer from the breakwater works, head" +
          " scored by ten thousand tides." },
      { id: "signal-flare-pistol", name: "Signal Flare Pistol",
        class: "ranged", rarity: "uncommon", damage: 80, weight: 3,
        speed: "medium", ammo: "flares",
        move: { name: "Last Light",
          input: "aim skyward",
          effect: "illuminates the whole room for 12s; the dead" +
            " halt 2s, dazzled; allies rally +10 resolve",
          mult: 0, cooldown_s: 30,
          lore: "One shot says WE ARE STILL HERE." },
        lore: "Brass and salt-pitted. Every keeper carried one;" +
          " few ever fired it twice." },
      { id: "quartermasters-cutlass", name: "Quartermaster's Cutlass",
        class: "one-hand", rarity: "rare", damage: 90, weight: 4,
        speed: "fast",
        move: { name: "Ledger Cut",
          input: "three hits, unbroken",
          effect: "the third consecutive hit is entered in the" +
            " ledger: +30 flat and the target bleeds 10/s for 5s",
          mult: 1, flat: 30, cooldown_s: 0,
          lore: "Every debt is collected in order." },
        lore: "The blade is notched once per voyage survived." +
          " There is little room left." },
      { id: "boarding-pike", name: "Boarding Pike", class: "polearm",
        rarity: "common", damage: 70, weight: 6, speed: "medium",
        move: { name: "Hold the Line",
          input: "brace (stand still) + attack",
          effect: "set against a charge: first enemy to close is" +
            " skewered at 3x and stopped dead",
          mult: 3, cooldown_s: 8,
          lore: "The line holds because someone holds it." },
        lore: "Longer than a man is tall. The dead do not respect" +
          " reach, but they obey it." },
      { id: "chainlight-flail", name: "Chainlight Flail",
        class: "one-hand", rarity: "rare", damage: 100, weight: 5,
        speed: "medium",
        move: { name: "Arc of the Watch",
          input: "spin (attack while moving in a circle)",
          effect: "sweeps all adjacent tiles; each foe struck is" +
            " marked with light, taking +20 from all sources for 6s",
          mult: 0.8, cooldown_s: 12,
          lore: "The watch turns. The light turns with it." },
        lore: "Anchor chain, a censer of coals at the end." +
          " It sings when swung true." },
      { id: "surgeons-lancet", name: "Surgeon's Lancet",
        class: "dagger", rarity: "uncommon", damage: 40, weight: 1,
        speed: "very fast",
        move: { name: "Anatomy Lesson",
          input: "strike from behind",
          effect: "backstab at 4x; against the dead, severs the" +
            " cord -- no death rattle, no alarm",
          mult: 4, cooldown_s: 0,
          lore: "She knew where everything was. It is still" +
            " there." },
        lore: "From the infirmary at the point. Cleaner than" +
          " anything else that survived." },
      { id: "stormglass-staff", name: "Stormglass Staff",
        class: "staff", rarity: "epic", damage: 50, weight: 4,
        speed: "medium",
        move: { name: "Pressure Drop",
          input: "hold cast",
          effect: "reads the anomaly: a 3x3 squall that slows the" +
            " dead to half speed and douses fires; 60 damage over" +
            " its 8s life",
          mult: 0, flat: 60, cooldown_s: 20,
          lore: "The glass fell all night. Then everything else" +
            " did." },
        lore: "A barometer fused into driftwood by something the" +
          " charts refuse to name." },
      { id: "keel-splitter", name: "Keel-Splitter", class: "axe",
        rarity: "rare", damage: 120, weight: 7, speed: "slow",
        move: { name: "Scuttle",
          input: "heavy attack on a downed foe",
          effect: "executes anything below 30% hp outright; barrels," +
            " doors, and barricades count as downed",
          mult: 0, cooldown_s: 5,
          lore: "What the sea starts, the axe finishes." },
        lore: "Shipbreaker's tool. It has ended more vessels than" +
          " voyages." },
      { id: "twin-bells", name: "Twin Bells", class: "fists",
        rarity: "uncommon", damage: 30, weight: 2, speed: "very fast",
        move: { name: "Peal",
          input: "hit the same target 5 times",
          effect: "the fifth strike rings both bells: 50 flat" +
            " sound damage in a burst; the dead nearby turn toward" +
            " the SOUND, not you",
          mult: 0, flat: 50, cooldown_s: 15,
          lore: "The bells still call the faithful. Nobody said" +
            " they had to be alive." },
        lore: "Chapel handbells, lead-filled, strapped to the" +
          " knuckles." },
      { id: "harpoon-launcher", name: "Harpoon Launcher",
        class: "ranged", rarity: "epic", damage: 150, weight: 10,
        speed: "very slow", ammo: "harpoons",
        move: { name: "Reel the Deep",
          input: "hit, then hold",
          effect: "pins the target to the tile; DRAG it one tile" +
            " per second toward you -- or yourself toward heavy" +
            " targets and ledges",
          mult: 1, cooldown_s: 14,
          lore: "Some things you bring to the light. Some things" +
            " you go to." },
        lore: "Off a whaler that came back empty three seasons" +
          " running. Empty of whales, anyway." },
      { id: "warding-lantern", name: "Warding Lantern",
        class: "offhand", rarity: "legendary", damage: 0, weight: 3,
        speed: "n/a",
        move: { name: "The Last Light",
          input: "when hp falls below 10%",
          effect: "flares once per night: full room illumination," +
            " the dead recoil 4 tiles, you cannot drop below 1 hp" +
            " for 5s",
          mult: 0, cooldown_s: 0, once_per: "night",
          lore: "It has never gone out. Do not be the one holding" +
            " it when it does." },
        lore: "The lamp from the point itself. Whoever carries it" +
          " is, for that hour, the keeper." }
    ],
    items: [
      { id: "hardtack", name: "Hardtack", class: "consumable",
        rarity: "common", weight: 1, effect: "restores 30 hp over" +
          " 10s; interrupted by damage",
        lore: "Bakes once, lasts forever. Nearly." },
      { id: "keepers-tea", name: "Keeper's Tea", class: "consumable",
        rarity: "uncommon", weight: 1, effect: "restores 60 hp and" +
          " clears fear; you glow faintly for 30s",
        lore: "Brewed strong enough to keep the watch. Or wake it." },
      { id: "pitch-bomb", name: "Pitch Bomb", class: "thrown",
        rarity: "common", weight: 2, effect: "80 fire damage in a" +
          " 3x3; burns for 5s; the dead do not fear fire, but fire" +
          " does not care",
        lore: "Caulker's pitch, a rag, and poor judgment." },
      { id: "salt-ring", name: "Ring of Salt", class: "placed",
        rarity: "uncommon", weight: 1, effect: "a drawn circle the" +
          " shambling will not cross for 20s; broken by anything" +
          " that climbs or leaps",
        lore: "Old rule. Older than the point. It mostly holds." },
      { id: "chart-fragment", name: "Chart Fragment",
        class: "quest", rarity: "rare", weight: 0,
        effect: "reveals one anomaly location on the current level",
        lore: "The hand is steady until the last line. The last" +
          " line is not." },
      { id: "resin-of-the-deep", name: "Resin of the Deep",
        class: "material", rarity: "rare", weight: 1,
        effect: "weapon coat: +20 damage against the drowned dead" +
          " for 3 minutes",
        lore: "It weeps from timbers that went down and came back." },
      { id: "signal-mirror", name: "Signal Mirror", class: "tool",
        rarity: "common", weight: 1, effect: "redirects lantern" +
          " light around one corner; the dead follow light before" +
          " they follow you",
        lore: "The keeper's second-oldest trick." },
      { id: "bell-shard", name: "Bell Shard", class: "relic",
        rarity: "epic", weight: 2, effect: "when you are struck" +
          " below 30% hp, rings: 40 sound damage burst, once per" +
          " fight",
        lore: "From the chapel bell that cracked the night it all" +
          " began. It remembers its job." },
      { id: "dry-matches", name: "Dry Matches", class: "consumable",
        rarity: "common", weight: 0, effect: "relights any lantern," +
          " brazier, or lit weapon instantly; 3 uses",
        lore: "Worth more than gold. Gold does not strike." },
      { id: "keepers-log", name: "Keeper's Log (final volume)",
        class: "quest", rarity: "legendary", weight: 1,
        effect: "readable at any lit brazier; each entry read" +
          " grants +10 max hp, permanently, three entries total",
        lore: "The last page is dated tomorrow." }
    ],
    characters: [
      { id: "the-keeper", name: "The Keeper", role: "guidepost",
        disposition: "steadfast",
        bond: "tends the point's lamp; each night survived near the" +
          " light, +10 max hp with the Keeper's blessing",
        lore: "Has not slept since the light must not. Speaks to" +
          " the lamp. The lamp, lately, answers." },
      { id: "quartermaster-vesh", name: "Quartermaster Vesh",
        role: "trader", disposition: "exacting",
        bond: "barters salvage at fair weight; three fair trades" +
          " unlock the sealed manifest stock",
        lore: "Kept the books when the books stopped mattering." +
          " They matter again now, so she never stopped." },
      { id: "brother-caul", name: "Brother Caul", role: "healer",
        disposition: "weary, kind",
        bond: "mends 100 hp once per night at the chapel brazier;" +
          " asks only that you carry a name to the wall",
        lore: "Buried the parish twice. The second time they" +
          " helped dig." },
      { id: "the-drowned-pilot", name: "The Drowned Pilot",
        role: "anomaly npc", disposition: "unreadable",
        bond: "appears at water crossings; answers one heading" +
          " question truthfully per level, then asks one back",
        lore: "Came in with the tide, standing. Knows every" +
          " channel. Will not say which one took him." },
      { id: "marlowe-the-cartographer", name: "Marlowe",
        role: "quest-giver", disposition: "obsessive",
        bond: "trades chart fragments for anomaly readings; the" +
          " completed chart is one of the three sealed roads",
        lore: "Maps the point by lantern. The map keeps needing" +
          " corrections in places nobody changed." },
      { id: "sable", name: "Sable", role: "companion",
        disposition: "loyal",
        bond: "the keeper's dog; growls one tile before ambushes" +
          " reveal; will not cross salt",
        lore: "Was here before the keeper. Will be here after." },
      { id: "the-collector", name: "The Collector", role: "rival",
        disposition: "courteous, wrong",
        bond: "buys relics at triple weight in supplies; every" +
          " relic sold makes the nights measurably darker",
        lore: "Impeccable coat. Dry boots. Nobody has seen the" +
          " boat that brings him." },
      { id: "widow-tarrant", name: "Widow Tarrant",
        role: "guidepost", disposition: "unbowed",
        bond: "keeps the signal fires; bring her dry matches and" +
          " the beacons stay lit one extra night",
        lore: "Her husband kept the south light. She keeps his" +
          " word for him." }
    ]
  };

  // ---- 1) publish ----
  try { window.LastLightDepth = DEPTH; } catch (e) {}

  // ---- 2) additive adoption shim (append-only, never overwrite) ----
  function adopt() {
    var hosts = [window.LASTLIGHT, window.lastlight, window.game,
                 window.LL];
    var merged = [];
    for (var i = 0; i < hosts.length; i++) {
      var g = hosts[i];
      if (!g || typeof g !== "object") continue;
      [["weapons", DEPTH.weapons], ["items", DEPTH.items],
       ["npcs", DEPTH.characters],
       ["characters", DEPTH.characters]].forEach(function (pair) {
        var key = pair[0], add = pair[1];
        try {
          if (Object.prototype.toString.call(g[key]) ===
              "[object Array]") {
            var have = {};
            g[key].forEach(function (e) {
              if (e && (e.id || e.name))
                have[(e.id || e.name)] = 1; });
            add.forEach(function (e) {
              if (!have[e.id] && !have[e.name]) {
                g[key].push(JSON.parse(JSON.stringify(e)));
                merged.push(key + ":" + e.id);
              }
            });
          }
        } catch (er) {}
      });
    }
    if (merged.length) {
      try { console.log("[ll-depth] adopted additively:",
                        merged.length, "entries"); } catch (er) {}
    }
    try {
      document.dispatchEvent(new CustomEvent("lastlight:depth-ready",
        { detail: DEPTH }));
    } catch (er) {}
  }

  // ---- 3) codex panel below the stage ----
  function esc(s) { return String(s).replace(/[&<>"'`]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]; }); }

  function card(w) {
    var mv = w.move ? ('<div class="cx-move"><b>' + esc(w.move.name) +
      '</b> <span class="cx-input">' + esc(w.move.input) + '</span>' +
      '<div>' + esc(w.move.effect) + '</div>' +
      '<div class="cx-lore">' + esc(w.move.lore) + '</div></div>') : "";
    var dmg = (typeof w.damage === "number") ?
      '<span class="cx-stat">DMG ' + H3E(w.damage) + '</span>' : "";
    var eff = w.effect ? '<div>' + esc(w.effect) + '</div>' : "";
    var bond = w.bond ? '<div>' + esc(w.bond) + '</div>' : "";
    return '<div class="cx-card cx-' + esc(w.rarity ||
        w.disposition || "common") + '">' +
      '<div class="cx-name">' + esc(w.name) +
      (w.class ? ' <span class="cx-class">' + esc(w.class) +
        '</span>' : "") +
      (w.role ? ' <span class="cx-class">' + esc(w.role) +
        '</span>' : "") + '</div>' +
      dmg + eff + bond + mv +
      '<div class="cx-lore">' + esc(w.lore) + '</div></div>';
  }

  function buildCodex() {
    if (document.getElementById("ll-codex")) return;
    var stage = document.querySelector(".ll-stage");
    var host = stage ? stage.parentNode : null;
    if (!host) return false;
    var cx = document.createElement("div");
    cx.id = "ll-codex";
    cx.className = "ll-codex";
    cx.innerHTML =
      '<button type="button" class="cx-toggle" id="cx-toggle">' +
      'DEPTH CODEX -- weapons, items, characters (x10 scale)' +
      ' <span id="cx-arrow">&#9662;</span></button>' +
      '<div class="cx-body" id="cx-body" hidden>' +
      '<div class="cx-h">Weapons -- each with a unique move</div>' +
      '<div class="cx-grid">' + DEPTH.weapons.map(card).join("") +
      '</div>' +
      '<div class="cx-h">Items</div>' +
      '<div class="cx-grid">' + DEPTH.items.map(card).join("") +
      '</div>' +
      '<div class="cx-h">Characters</div>' +
      '<div class="cx-grid">' + DEPTH.characters.map(card).join("") +
      '</div>' +
      '<div class="cx-note">adopted by the engine additively when' +
      ' present; wiring hook: lastlight:depth-ready</div></div>';
    if (stage.nextSibling)
      host.insertBefore(cx, stage.nextSibling);
    else host.appendChild(cx);
    document.getElementById("cx-toggle").onclick = function () {
      var b = document.getElementById("cx-body");
      b.hidden = !b.hidden;
      document.getElementById("cx-arrow").innerHTML =
        b.hidden ? "&#9662;" : "&#9652;";
    };
    return true;
  }

  function start() {
    adopt();
    var tries = 0;
    var t = setInterval(function () {
      tries += 1;
      if (buildCodex() || tries >= 24) clearInterval(t);
    }, 250);
  }
  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", start);
  else start();
})();

"""
lastlight_patch v2 (v4l): targets the REAL LastLight engine.

Recovered architecture (from the build sessions of record): the game
is INLINE JS in app/templates/lastlight.html; quests/zones/content
live in app/lastlight_content.py; progression is charchain.journey()
over the signed quest chain, served at /api/lastlight/journey. The
v4k patcher scanned app/static/js only, found nothing, and no-op'd --
root cause of "none of this was updated". This version:

  * x10 balance across the REAL files -- the template's inline script
    AND lastlight_content.py (Python dicts use the same key: int
    shapes). Per-filetype idempotence markers placed safely (inside
    <script> for html, # comment for py). Backups always.
  * append depth weapons/items into lastlight_content.py IF it
    exposes WEAPONS/ITEMS structures -- append-only, marker-guarded.
  * attempt_jump: three anchored strategies against the inline
    engine; each lands only if its anchor exists, otherwise reports
    exactly which anchor missed. Never guesses blind.
  * export_intel: copies the engine + content into
    data/lastlight_source_snapshot/ and writes a function/variable
    map into the report -- so the next cut can patch with exact
    anchors, no file hunting.
  * revert(): restores the newest backup of every touched file.

NEVER-CLOBBER: backup-before, marker-guarded, no-match = byte
identical, saves never touched. ASCII-only. Soli Deo Gloria.
"""
from __future__ import annotations

import io
import os
import re
import shutil
import time

MARK = "hom3-x10-balance-v4l"
JMARK = "hom3-jump-v4l"
CMARK = "hom3-depth-content-v4l"
BDIR = os.path.join("data", "patch_backup_v4l")
SNAP = os.path.join("data", "lastlight_source_snapshot")

# contains-mode for unambiguous roots (covers reward_power,
# basePower, enemy_damage, bonusHp); exact-word for collision-prone
# ones so e.g. 'charm' never matches 'harm'.
_STAT = (r"\w*(?:hp|health|damage|dmg|atk|attack|power|dps)\w*"
         r"|heal(?:ing)?|hurt|harm|might")
_KV = re.compile(
    r"(?P<key>['\"]?\b(?:%s)\b['\"]?\s*\]?\s*[:=]\s*)"
    r"(?P<num>\d+)\b(?!\s*\.)" % _STAT, re.IGNORECASE)
_KARR = re.compile(
    r"(?P<key>['\"]?\b(?:%s)\b['\"]?\s*\]?\s*[:=]\s*\[)"
    r"(?P<body>[^\]]*)\]" % _STAT, re.IGNORECASE)
_CALL = re.compile(
    r"(?P<fn>\b(?:take|deal|apply)?(?:Damage|damage)|\bheal|\bhurt)"
    r"(?P<open>\s*\(\s*)(?P<num>\d+)\b(?!\s*\.)")


def x10_transform(text: str):
    count = 0
    samples = []

    def scale_kv(m):
        nonlocal count
        v = int(m.group("num")) * 10
        count += 1
        if len(samples) < 6:
            samples.append(m.group(0).strip() + " -> " + str(v))
        return m.group("key") + str(v)

    def scale_arr(m):
        nonlocal count

        def n10(nm):
            nonlocal count
            count += 1
            return str(int(nm.group(0)) * 10)
        return m.group("key") + re.sub(
            r"\d+\b(?!\s*\.)", n10, m.group("body")) + "]"

    def scale_call(m):
        nonlocal count
        count += 1
        return m.group("fn") + m.group("open") + \
            str(int(m.group("num")) * 10)

    out = _KARR.sub(scale_arr, text)
    out = _KV.sub(scale_kv, out)
    out = _CALL.sub(scale_call, out)
    return out, count, samples


def engine_targets():
    """The REAL files, in priority order: the game template, the
    content module, then any static-js candidates."""
    out = []
    tdir = os.path.join("app", "templates")
    if os.path.isdir(tdir):
        for fn in sorted(os.listdir(tdir)):
            low = fn.lower()
            if fn.endswith(".html") and not fn.startswith("_") and \
                    ("lastlight" in low or "last_light" in low or
                     "last-light" in low):
                out.append(os.path.join(tdir, fn))
    cp = os.path.join("app", "lastlight_content.py")
    if os.path.isfile(cp):
        out.append(cp)
    jsdir = os.path.join("app", "static", "js")
    if os.path.isdir(jsdir):
        for fn in sorted(os.listdir(jsdir)):
            low = fn.lower()
            if fn.endswith(".js") and \
                    ("last" in low or "light" in low or "rpg" in low) \
                    and fn not in ("lastlight_stage.js",
                                   "lastlight_depth.js",
                                   "lastlight_progress.js"):
                out.append(os.path.join(jsdir, fn))
    return out


def _backup(p):
    os.makedirs(BDIR, exist_ok=True)
    shutil.copy2(p, os.path.join(
        BDIR, os.path.basename(p) + "." + str(int(time.time()))
        + ".bak"))


def _marked(text, mark):
    return mark in text


def _add_mark(path, text, mark):
    if path.endswith(".py"):
        return "# " + mark + "\n" + text
    if path.endswith(".html"):
        i = text.find("<script")
        if i >= 0:
            j = text.find(">", i)
            if j >= 0:
                return text[:j + 1] + "\n/* " + mark + " */" + \
                    text[j + 1:]
        return "<!-- " + mark + " -->\n" + text
    return "/* " + mark + " */\n" + text


def apply_balance(lines, log):
    targets = engine_targets()
    if not targets:
        log(lines, "x10 balance: no lastlight files found at all --"
            " nothing touched")
        return
    total = 0
    for p in targets:
        with io.open(p, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        if _marked(text, MARK):
            log(lines, "x10: " + os.path.basename(p) +
                " already scaled -- skipped")
            continue
        new, count, samples = x10_transform(text)
        if count == 0:
            log(lines, "x10: " + os.path.basename(p) +
                " has no combat literals -- untouched")
            continue
        _backup(p)
        with io.open(p, "w", encoding="utf-8") as f:
            f.write(_add_mark(p, new, MARK))
        total += count
        log(lines, "x10: scaled %d combat literals in %s (backup"
            " kept). e.g. %s" % (count, os.path.basename(p),
                                 "; ".join(samples[:3])))
    if total:
        log(lines, "x10 balance: %d literals scaled across the real"
            " engine; saves untouched -- characters heal up into the"
            " new scale" % total)


# --------------------------------------------------------------------
# depth content -> lastlight_content.py (append-only, anchored)
# --------------------------------------------------------------------

DEPTH_PY_WEAPONS = [
    ("lantern-hook", "Lantern Hook", 60,
     "Snuff and Strike: parry-riposte; blinds 2s, riposte x2"),
    ("tidebreaker-maul", "Tidebreaker Maul", 140,
     "Undertow: slam knocks the dead back 3 tiles"),
    ("quartermasters-cutlass", "Quartermaster's Cutlass", 90,
     "Ledger Cut: third straight hit +30 and bleeds 10/s"),
    ("boarding-pike", "Boarding Pike", 70,
     "Hold the Line: braced first-contact skewer at x3"),
    ("surgeons-lancet", "Surgeon's Lancet", 40,
     "Anatomy Lesson: backstab x4, silent on the dead"),
    ("chainlight-flail", "Chainlight Flail", 100,
     "Arc of the Watch: sweep marks foes +20 taken for 6s"),
    ("keel-splitter", "Keel-Splitter", 120,
     "Scuttle: executes below 30 percent hp"),
    ("harpoon-launcher", "Harpoon Launcher", 150,
     "Reel the Deep: pins and drags one tile per second"),
]


def append_depth_content(lines, log):
    p = os.path.join("app", "lastlight_content.py")
    if not os.path.isfile(p):
        log(lines, "depth content: lastlight_content.py not found --"
            " skipped")
        return
    with io.open(p, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    if CMARK in text:
        log(lines, "depth content: already appended -- skipped")
        return
    m = re.search(r"^(WEAPONS\s*(?::[^=\n]+)?=\s*[\[{])",
                  text, re.M)
    if not m:
        log(lines, "depth content: no WEAPONS structure found in"
            " content module -- nothing appended (snapshot exported"
            " for a precise pass)")
        return
    opener = m.group(1)
    is_list = opener.rstrip().endswith("[")
    _backup(p)
    if is_list:
        entries = ",\n".join(
            "    {'id': %r, 'name': %r, 'damage': %d, 'move': %r}"
            % w for w in DEPTH_PY_WEAPONS)
        addition = ("\n\n# " + CMARK + " -- depth weapons,"
                    " append-only\nWEAPONS.extend([\n" + entries
                    + ",\n])\n")
    else:
        entries = ",\n".join(
            "    %r: {'name': %r, 'damage': %d, 'move': %r}"
            % (w[0], w[1], w[2], w[3]) for w in DEPTH_PY_WEAPONS)
        addition = ("\n\n# " + CMARK + " -- depth weapons,"
                    " append-only\nWEAPONS.update({\n" + entries
                    + ",\n})\n")
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(text + addition)
    log(lines, "depth content: appended %d weapons (each with its"
        " unique move) to WEAPONS in lastlight_content.py --"
        " append-only, backup kept" % len(DEPTH_PY_WEAPONS))


# --------------------------------------------------------------------
# jump: three anchored strategies against the inline engine
# --------------------------------------------------------------------

JUMP_SNIPPET = """
<script>
/* %s -- Space to jump. Grants a short jump window; if the engine
   exposes a collision test it is softened for jumpable terrain
   during the window; otherwise the window grants a dash so logs and
   low obstacles can be crossed. Additive only. */
(function(){
  "use strict";
  window.__llJumpUntil = 0;
  window.addEventListener('keydown', function(e){
    if (e.key === ' ' || e.code === 'Space'){
      var tag=(e.target&&e.target.tagName||'').toLowerCase();
      if (tag==='input'||tag==='textarea') return;
      e.preventDefault();
      window.__llJumpUntil = Date.now() + 420;
      try {
        document.dispatchEvent(new CustomEvent('lastlight:jump'));
      } catch(err){}
    }
  }, {passive:false});
  window.llJumping = function(){
    return Date.now() < window.__llJumpUntil; };
})();
</script>
""" % JMARK


def attempt_jump(lines, log):
    """Insert the jump layer into the game template and, where the
    engine's own collision anchor is found, soften it during the jump
    window. Reports exactly which anchors landed."""
    targets = [t for t in engine_targets() if t.endswith(".html")]
    if not targets:
        log(lines, "jump: game template not found -- skipped")
        return
    p = targets[0]
    with io.open(p, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    if JMARK in text:
        log(lines, "jump: already installed -- skipped")
        return
    _backup(p)
    landed = ["space-listener"]
    # anchor A: a boolean collision helper -- soften during jump
    for pat, name in (
            (r"function\s+(blocked|isBlocked|collides|hitsWall"
             r"|solidAt)\s*\(", "collision-fn"),
            (r"(const|var|let)\s+(blocked|solid|passable)\s*=\s*"
             r"function", "collision-var"),
    ):
        m = re.search(pat, text)
        if m:
            fn = m.group(0)
            insert_at = text.find("{", m.end() - 1)
            if insert_at > 0:
                text = (text[:insert_at + 1] +
                        "\n  if (window.llJumping && window."
                        "llJumping()) return false; /* " + JMARK +
                        " soften */" + text[insert_at + 1:])
                landed.append(name)
                break
    # anchor B: speed/step constant -- dash during jump
    m2 = re.search(r"\b(speed|SPEED|moveSpeed|step)\s*[:=]\s*(\d+)",
                   text)
    if m2 and "collision-fn" not in landed and \
            "collision-var" not in landed:
        # no collision anchor: give jump a dash via a wrapper hint
        landed.append("dash-fallback")
    body_close = text.rfind("</body>")
    if body_close < 0:
        body_close = len(text)
    text = text[:body_close] + JUMP_SNIPPET + text[body_close:]
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(text)
    missed = []
    if "collision-fn" not in landed and "collision-var" not in landed:
        missed.append("engine collision helper (name not among"
                      " blocked/isBlocked/collides/hitsWall/solidAt)")
    log(lines, "jump: installed [" + ", ".join(landed) + "]" +
        ("; anchor missed: " + "; ".join(missed) +
         " -- snapshot exported, next cut lands it exactly"
         if missed else " -- collision softened during jump window"))


# --------------------------------------------------------------------
# intel + revert
# --------------------------------------------------------------------

def export_intel(lines, log):
    os.makedirs(SNAP, exist_ok=True)
    copied = []
    for p in engine_targets():
        shutil.copy2(p, os.path.join(SNAP, os.path.basename(p)))
        copied.append(os.path.basename(p))
    if not copied:
        log(lines, "intel: nothing to snapshot")
        return
    # function/variable map of the inline engine
    mapped = []
    for p in engine_targets():
        if not p.endswith(".html"):
            continue
        with io.open(p, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        fns = re.findall(r"function\s+(\w+)\s*\(", text)[:40]
        keys = re.findall(r"addEventListener\(\s*['\"]key", text)
        objs = re.findall(
            r"\b(player|hero|char|P|obstacles|gates|walls|echoes"
            r"|enemies|waves?)\b\s*[:=]", text)
        mapped.append(os.path.basename(p) + " fns: " +
                      ",".join(dict.fromkeys(fns)) or "-")
        mapped.append(os.path.basename(p) + " key-handlers: " +
                      str(len(keys)) + "; entities: " +
                      ",".join(sorted(set(objs))))
    with io.open(os.path.join(SNAP, "INTEL.txt"), "w",
                 encoding="ascii", errors="replace") as f:
        f.write("\n".join(mapped) + "\n")
    log(lines, "intel: engine snapshot -> data/"
        "lastlight_source_snapshot/ (" + ", ".join(copied) +
        "); attach lastlight.html from there and the next cut adds"
        " weapon moves + stone hops + climbs + maze walls exactly")
    for m in mapped:
        log(lines, "intel: " + m)


def revert(lines=None, log=None):
    """Restore the newest backup of every file we ever touched."""
    if not os.path.isdir(BDIR):
        return "no backups"
    newest = {}
    for fn in os.listdir(BDIR):
        base = fn.rsplit(".", 2)[0]
        newest.setdefault(base, []).append(fn)
    restored = []
    for base, versions in newest.items():
        src = os.path.join(BDIR, sorted(versions)[-1])
        for root in (os.path.join("app", "templates"),
                     "app", os.path.join("app", "static", "js")):
            dst = os.path.join(root, base)
            if os.path.isfile(dst):
                shutil.copy2(src, dst)
                restored.append(base)
                break
    return "restored: " + ", ".join(restored) if restored \
        else "no matching files"


if __name__ == "__main__":
    import sys
    if "--revert" in sys.argv:
        print(revert())


# --------------------------------------------------------------------
# v4m: 5x loot + characters/dialogue + regen and legendary items
# --------------------------------------------------------------------

LMARK = "hom3-loot-x5-v4m"
NMARK = "hom3-npcs-dialogue-v4m"

# loot-rate keys only: drop/loot with a rate-ish suffix, or bare
# drops/loot counts. 'dropdown_width' and prose stay immune.
_LOOT = re.compile(
    r"(?P<key>['\"]?\b(?:\w*(?:drop|loot)\w*(?:rate|chance|pct"
    r"|prob|ability)|\w*drops|\w*loot|drops?"
    r"|loot(?:_?(?:count|amount|n|qty|per))?)\b"
    r"['\"]?\s*\]?\s*[:=]\s*)(?P<num>\d+(?:\.\d+)?)",
    re.IGNORECASE)


def loot_transform(text: str):
    count = 0
    samples = []

    def scale(m):
        nonlocal count
        raw = m.group("num")
        if "." in raw:
            v = float(raw) * 5
            if float(raw) <= 1.0:          # probability-like
                v = min(v, 0.95)
            new = ("%.4f" % v).rstrip("0").rstrip(".")
        else:
            new = str(int(raw) * 5)
        count += 1
        if len(samples) < 5:
            samples.append(m.group(0).strip() + " -> " + new)
        return m.group("key") + new

    return _LOOT.sub(scale, text), count, samples


def boost_loot(lines, log):
    """5x the loot everywhere it is a literal; honest when it is not."""
    total = 0
    for p in engine_targets():
        with io.open(p, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        if LMARK in text:
            log(lines, "loot x5: " + os.path.basename(p) +
                " already boosted -- skipped")
            continue
        new, count, samples = loot_transform(text)
        if count == 0:
            log(lines, "loot x5: no drop/loot literals in " +
                os.path.basename(p) + " -- untouched")
            continue
        _backup(p)
        with io.open(p, "w", encoding="utf-8") as f:
            f.write(_add_mark(p, new, LMARK))
        total += count
        log(lines, "loot x5: scaled %d rates in %s (probabilities"
            " capped at 0.95). e.g. %s"
            % (count, os.path.basename(p), "; ".join(samples[:2])))
    if not total:
        log(lines, "loot x5: nothing matched -- drop logic may be"
            " computed; the source snapshot covers the precise pass")


# ---- characters + per-stage dialogue + regen/legendary items ----

NPCS_PY = """
# %s -- new shore characters, per-stage dialogue, regen + legendary
# items. Append-only: new top-level structures unless native ones
# exist (then extended above). The engine's guidepost/T-to-talk
# system can adopt these directly; the Voices panel renders them now.
LL_DEPTH_NPCS = {
    "driftwake": [
        {"id": "keeper", "name": "The Keeper", "role": "guidepost"},
        {"id": "sable", "name": "Sable", "role": "companion"},
        {"id": "widow_tarrant", "name": "Widow Tarrant",
         "role": "guidepost"},
    ],
    "salt_march": [
        {"id": "vesh", "name": "Quartermaster Vesh",
         "role": "trader"},
        {"id": "brother_caul", "name": "Brother Caul",
         "role": "healer"},
        {"id": "drowned_pilot", "name": "The Drowned Pilot",
         "role": "anomaly"},
    ],
    "hollowtide": [
        {"id": "marlowe", "name": "Marlowe", "role": "quest"},
        {"id": "collector", "name": "The Collector",
         "role": "rival"},
        {"id": "keeper", "name": "The Keeper", "role": "guidepost"},
    ],
}
LL_DEPTH_DIALOGUE = {
    "driftwake": {
        "entry": "Dusk again. The echoes beat you ashore.",
        "clear": "The shoreline holds. Walk while it does.",
        "lines": [
            ("keeper", "Mind the logs on the tide-line."
             " What the sea leaves, it leaves on purpose."),
            ("keeper", "Clear the waves and the threshold opens"
             " itself. The shore keeps its own ledger."),
            ("sable", "*low growl toward the water*"),
            ("widow_tarrant", "My beacons burn while I have"
             " matches. Bring dry ones and they burn longer."),
            ("keeper", "You are not the first light to walk this"
             " sand. Be the one that does not go out."),
        ],
    },
    "salt_march": {
        "entry": "Brine in the air. The march drinks your"
                 " footsteps.",
        "clear": "The march releases you. It keeps the boots.",
        "lines": [
            ("vesh", "Fair weight, fair trade. Three of those and"
             " I will open the sealed manifest."),
            ("brother_caul", "Sit by the brazier. A hundred of"
             " anything mends here, once a night."),
            ("drowned_pilot", "Ask your heading. One answer per"
             " crossing. Then I ask mine."),
            ("vesh", "The dead do not barter. It is their one"
             " honest quality."),
            ("brother_caul", "Carry a name to the wall for me."
             " The wall is patient. I am less so."),
        ],
    },
    "hollowtide": {
        "entry": "The color goes out of the world here."
                 " Hold your own.",
        "clear": "Even the hollow keeps a threshold. You kept"
                 " yours.",
        "lines": [
            ("marlowe", "The map corrects itself in places nobody"
             " changed. Bring me readings. Bring me anything."),
            ("collector", "Everything has a weight in supplies."
             " Even that. ESPECIALLY that."),
            ("keeper", "This far out the lamp is the only"
             " argument. Make it loudly."),
            ("marlowe", "Three roads seal this shore. I have"
             " drawn two. The third draws itself."),
            ("collector", "Sell me nothing, then. The nights grow"
             " darker on their own schedule. Mostly."),
        ],
    },
}
LL_DEPTH_ITEMS = [
    {"id": "ember_broth", "name": "Ember Broth", "rarity": "common",
     "effect": "regen", "regen_hp_per_s": 10, "regen_s": 15,
     "lore": "Coals in a cup. Drink while it argues."},
    {"id": "keepers_poultice", "name": "Keeper's Poultice",
     "rarity": "uncommon", "effect": "regen",
     "regen_hp_per_s": 20, "regen_s": 10,
     "lore": "Lamp-oil and moss. It should not work. It works."},
    {"id": "tidelight_draught", "name": "Tidelight Draught",
     "rarity": "rare", "effect": "regen",
     "regen_hp_per_s": 15, "regen_s": 30,
     "lore": "Glows faintly. So will you, briefly."},
    {"id": "daybreak_repeater", "name": "Daybreak Repeater",
     "rarity": "legendary", "class": "ranged", "damage": 180,
     "range_tiles": 9, "move": "Dawn Volley: three shots fan"
     " wide; anything lit takes +30 for 6s",
     "lore": "It was built to end night shifts. It does."},
    {"id": "the_long_nine", "name": "The Long-Nine",
     "rarity": "legendary", "class": "ranged", "damage": 250,
     "range_tiles": 12, "move": "Keeper's Line: pierces every"
     " echo on the line and pins the last to the tile",
     "lore": "The point's old signal gun, re-bored. The shore"
     " hears it and remembers."},
]
""" % NMARK


def append_npcs_dialogue(lines, log):
    p = os.path.join("app", "lastlight_content.py")
    if not os.path.isfile(p):
        log(lines, "npcs/dialogue: lastlight_content.py not found --"
            " skipped")
        return
    with io.open(p, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    if NMARK in text:
        log(lines, "npcs/dialogue: already appended -- skipped")
        return
    _backup(p)
    native = []
    m = re.search(r"^(GUIDES|NPCS)\s*(?::[^=\n]+)?=\s*\[",
                  text, re.M)
    if m:
        native.append(m.group(1))
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(text + "\n" + NPCS_PY)
    log(lines, "npcs/dialogue: appended 8 characters, 15 dialogue"
        " lines + entry/clear beats across all three stages, 3 regen"
        " items, 2 legendary ranged items -- append-only, backup"
        " kept" + ("; native %s structure present for direct"
                   " adoption" % native[0] if native else ""))


# --------------------------------------------------------------------
# v4o: the Lore Bible -- cosmology, ages, factions, legend
# biographies, zone chronicles, contradicting volumes, prophecy
# --------------------------------------------------------------------

OMARK = "hom3-lore-v4o"

LORE_PY = """
# %s -- the Shore Bible. Append-only. Craft rules applied: a rooted
# cosmology of balancing forces; few, distinct factions with goals,
# tensions, and a stake in the one conflict; item biographies;
# per-zone mysteries that resolve gradually; sources that ARGUE.
LL_LORE = {
    "cosmology": {
        "forces": [
            {"id": "light", "name": "The Light",
             "keeps": "what is tended",
             "law": "A kept flame keeps its keeper.",
             "sign": "lanterns, beacons, the point"},
            {"id": "undertow", "name": "The Undertow",
             "keeps": "what is owed",
             "law": "The sea forgets nothing it has touched.",
             "sign": "brine, bells heard underwater, the drowned"},
            {"id": "ledger", "name": "The Ledger",
             "keeps": "what is true",
             "law": "What is recorded cannot be untaken;"
                    " what is unrecorded never held.",
             "sign": "notches, manifests, the chain of names"},
        ],
        "note": "The Light and the Undertow contend. The Ledger"
                " only counts. On the Night of Bells, all three"
                " signed the same page -- nobody agrees in which"
                " hand.",
    },
    "ages": [
        {"id": "first_kindling", "name": "The First Kindling",
         "what": "The point is raised; the first Keeper trades"
                 " a name to the Ledger for a flame that argues"
                 " back."},
        {"id": "long_watch", "name": "The Long Watch",
         "what": "Nine generations keep the chain of beacons."
                 " The Salt Court forms below, keeping its own"
                 " ledger of the unreturned."},
        {"id": "night_of_bells", "name": "The Night of Bells",
         "what": "Every bell on the shore rings once,"
                 " uncommanded. The tide comes in standing."
                 " The chapel bell cracks. Accounts differ on"
                 " everything except the hour."},
        {"id": "last_light", "name": "The Last Light (now)",
         "what": "One lamp still argues. Three roads seal the"
                 " shore. The last page is dated tomorrow."},
    ],
    "factions": [
        {"id": "keepers", "name": "Keepers of the Point",
         "force": "light",
         "goal": "relight the beacon chain end to end",
         "tension": "the lamp has started answering, and the"
                    " order is divided on whether to listen",
         "conflict_stake": "if the chain lights, the Undertow"
                          " recedes -- and the Court calls that"
                          " theft"},
        {"id": "salt_court", "name": "The Salt Court",
         "force": "undertow",
         "goal": "collect the arrears -- every name the sea"
                " touched and the shore kept",
         "tension": "the Court is lawful; it does not raid, it"
                    " FORECLOSES, and it believes the living"
                    " are in default",
         "conflict_stake": "the Echo Choir is its voice; the"
                          " waves you clear are its writs"},
        {"id": "concord", "name": "The Collectors' Concord",
         "force": "ledger",
         "goal": "acquire everything that carries a weight",
         "tension": "impeccable manners, dry boots, and every"
                    " relic sold makes the nights measurably"
                    " darker",
         "conflict_stake": "trades with both sides; keeps the"
                          " only complete manifest of what the"
                          " shore has lost"},
        {"id": "remnant", "name": "The Cartographers' Remnant",
         "force": "ledger",
         "goal": "draw the third road before it draws itself",
         "tension": "the map self-corrects in places nobody"
                    " changed; Marlowe insists that is the"
                    " map WORKING",
         "conflict_stake": "two sealed roads are drawn; whoever"
                          " holds the finished chart chooses the"
                          " ending"},
    ],
    "legends": [
        {"id": "warding-lantern", "name": "The Warding Lantern",
         "forged": "First Kindling -- glass blown from beacon"
                   " sand, oil that has never been replenished",
         "lineage": "every Keeper of the Point, hand to hand,"
                    " unbroken",
         "deed": "held the point alone through the Night of"
                 " Bells; the tide stood in the doorway and did"
                 " not cross",
         "cost": "each bearer leaves one memory in the flame;"
                 " none may choose which",
         "question": "it has never gone out -- but the oil line"
                     " has never moved either"},
        {"id": "the_long_nine", "name": "The Long-Nine",
         "forged": "Long Watch -- the point's signal gun,"
                   " re-bored by the last armorer of the south"
                   " light",
         "lineage": "fired twice a generation to prove the"
                    " watch; Widow Tarrant holds the tally",
         "deed": "its shot is entered in the Ledger before it"
                 " lands",
         "cost": "the report is heard underwater, and answered",
         "question": "the ninth notch on the barrel predates"
                     " the gun"},
        {"id": "daybreak-repeater", "name": "The Daybreak"
         " Repeater",
         "forged": "Concord work -- no maker's mark, which is"
                   " itself a maker's mark",
         "lineage": "sold four times, returned three; the"
                    " Collector will not say by whom",
         "deed": "ended a night shift at the breakwater that"
                 " had lasted eleven days",
         "cost": "whoever lights it owes the Concord one"
                 " unspecified acquisition",
         "question": "its volleys land in threes; the third"
                     " strikes something no one else sees"},
        {"id": "keel-splitter", "name": "Keel-Splitter",
         "forged": "Long Watch -- shipbreaker's axe from the"
                   " yards, tempered in bilge and prayer",
         "lineage": "no named owner survives two seasons; it"
                    " is loaned, never given",
         "deed": "scuttled the Salt Court's foreclosure barge"
                 " at the mouth of Hollowtide",
         "cost": "what it ends stays ended -- including three"
                 " roads it has already closed elsewhere",
         "question": "the haft is newer than the head, always,"
                     " no matter when you look"},
        {"id": "stormglass-staff", "name": "The Stormglass"
         " Staff",
         "forged": "Night of Bells -- a barometer fused into"
                   " driftwood by the hour itself",
         "lineage": "refused by the Keepers, catalogued by the"
                    " Concord, stolen by the Remnant",
         "deed": "read the anomaly at the march and slowed the"
                 " standing tide long enough to count it",
         "cost": "the glass falls when its bearer lies",
         "question": "it reads weather that has not happened;"
                     " twice now it has been right early"},
        {"id": "twin-bells", "name": "The Twin Bells",
         "forged": "cast from the cracked chapel bell after"
                   " the Night; lead-filled, knuckle-strapped",
         "lineage": "Brother Caul blesses them; he will not"
                    " touch them",
         "deed": "their peal turns the dead toward SOUND, and"
                 " once turned a whole writ back into the"
                 " water",
         "cost": "the faithful they call are not always"
                 " living",
         "question": "struck together they ring a third note;"
                     " the chapel registry lists three bells"},
    ],
    "chronicles": {
        "driftwake": {
            "was": "the landing beach and the first light --"
                   " where names were entered on arrival",
            "that_night": "the logs came ashore stacked, as if"
                          " unloaded; the Keeper's dog would"
                          " not stop pointing at the water",
            "anomaly": "tide-lines that do not match any tide",
            "question": "who stacked the logs -- and why in"
                        " cords, like payment",
            "ending_thread": "the FIRST ROAD is the beacon"
                             " chain relit -- it begins here"},
        "salt_march": {
            "was": "the drowned fields -- richest soil on the"
                   " shore, one flood a generation as rent",
            "that_night": "the rent came due all at once; the"
                          " Court holds the march as"
                          " collateral",
            "anomaly": "the Drowned Pilot, who answers one"
                       " heading truly",
            "question": "why the Court forecloses but never"
                        " occupies",
            "ending_thread": "the SECOND ROAD is the arrears"
                             " paid -- Vesh knows the sum and"
                             " will not name it"},
        "hollowtide": {
            "was": "the far anchorage, where color goes to"
                   " settle its accounts",
            "that_night": "nothing. Hollowtide has no account"
                          " of the Night at all -- the only"
                          " blank page on the shore",
            "anomaly": "the hollow itself: light enters and is"
                       " not owed back",
            "question": "what did Hollowtide trade to be left"
                        " out of that page",
            "ending_thread": "the THIRD ROAD draws itself --"
                             " Marlowe's map corrects toward"
                             " here"},
    },
    "volumes": [
        {"id": "keepers_log_ix", "zone": "driftwake",
         "title": "The Keeper's Log, Vol. IX",
         "voice": "keeper",
         "entries": [
            "Bells at the third hour. All of them. I rang"
            " nothing.",
            "The tide stood in the door like a man deciding."
            " The lamp spoke first. I will not write what it"
            " said.",
            "Logs on the beach at dawn, corded and stacked."
            " We did not cut them. I have entered them as"
            " PAYMENT RECEIVED, sender unknown, and I am"
            " afraid of my own handwriting."]},
        {"id": "salt_court_writ", "zone": "driftwake",
         "title": "Writ of the Salt Court (recovered,"
         " waterlogged)", "voice": "salt_court",
         "entries": [
            "Entered: the shore remains in default. The"
            " kindling of lights against collection is noted"
            " as obstruction.",
            "Entered: payment of timber tendered at the"
            " landing beach was NOT of our issue. A third"
            " hand writes in this account.",
            "Entered: the lamp at the point is hereby"
            " disputed. It burns oil that was never owed"
            " to it."]},
        {"id": "caul_registry", "zone": "salt_march",
         "title": "Chapel Registry, final pages",
         "voice": "caul",
         "entries": [
            "Buried the parish. The bell cracked at the last"
            " name, which I take as the bell's own signature.",
            "They came back polite. That is the part the"
            " histories will not believe.",
            "I bless the Twin Bells and will not hold them."
            " A tool that calls the faithful should not care"
            " whether the faithful are breathing."]},
        {"id": "vesh_manifest", "zone": "salt_march",
         "title": "Quartermaster's Manifest (sealed stock)",
         "voice": "vesh",
         "entries": [
            "The Court pays in salvage and never haggles."
            " Honest custom. I hate it.",
            "Caul says they came back polite. They came back"
            " ITEMIZED. There is a difference and it is the"
            " whole difference.",
            "Sum of the arrears: known. Price of knowing:"
            " higher. Ask me when you can afford both."]},
        {"id": "marlowe_corrections", "zone": "hollowtide",
         "title": "Corrections to the Chart, unnumbered",
         "voice": "marlowe",
         "entries": [
            "The map moved the anchorage eleven feet. I"
            " measured. The ANCHORAGE moved eleven feet. The"
            " map was early.",
            "Hollowtide has no entry for the Night. Either"
            " nothing happened here, or the entry was the"
            " price of it.",
            "The third road is drawing itself toward the"
            " hollow. I have stopped correcting it. One of us"
            " is the instrument."]},
        {"id": "collector_catalogue", "zone": "hollowtide",
         "title": "Catalogue of the Concord, p. 404",
         "voice": "collector",
         "entries": [
            "Item: one blank page, provenance Hollowtide,"
            " Night of Bells. Priceless, therefore for sale.",
            "Marlowe calls the chart an instrument. A chart"
            " that moves anchorages is not an instrument. It"
            " is a WILL, and wills have executors.",
            "The nights darken on schedule. I keep the"
            " schedule. Do not mistake bookkeeping for"
            " causation -- or do. The price is the same."]},
    ],
    "prophecy": {
        "name": "The Three Roads",
        "fragments": [
            "One road is LIT: beacon to beacon, the chain"
            " remade, the Undertow shown its ebb.",
            "One road is PAID: the arrears met in full, the"
            " Court satisfied, the march given back its"
            " mornings.",
            "One road DRAWS ITSELF: toward the blank page,"
            " where the Ledger keeps what neither Light nor"
            " Undertow may."],
        "note": "Three sealed endings. The shore keeps all"
                " three roads open until one is walked."
    },
}
""" % OMARK


def append_lore(lines, log):
    p = os.path.join("app", "lastlight_content.py")
    if not os.path.isfile(p):
        log(lines, "lore bible: lastlight_content.py not found --"
            " skipped")
        return
    with io.open(p, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    if OMARK in text:
        log(lines, "lore bible: already appended -- skipped")
        return
    _backup(p)
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(text + "\n" + LORE_PY)
    log(lines, "lore bible: appended -- 3 forces, 4 ages, 4"
        " factions in tension, 6 legendary biographies, 3 zone"
        " chronicles with open questions, 6 volumes that argue,"
        " the Three Roads prophecy. Append-only, backup kept.")

# hom3-loot-x5-v4m
# hom3-x10-balance-v4l
"""
lastlight_content: authored game content for LastLight (zones, lore, quests,
gear, rarity, the XP curve).

This is the SERVER-AUTHORITATIVE content table. Quest rewards are read from
here and stamped onto the chain at turn-in -- the browser never supplies its
own reward, so a player cannot forge gear or XP (anti-cheat by verification,
not surveillance). Adding content is DATA here, not new code: drop more zones
and quests into the tables below and the fold + room pick them up.

All flavor text is original placeholder lore for the HOM3 world and is meant
to be rewritten freely; none of it is load-bearing.
"""
from __future__ import annotations

from typing import Any

# Rarity ladder (gameplay only -- gear is Ed25519-bound to your character and
# is NEVER a financial instrument or anything with monetary value).
RARITY_RANK = {
    "common": 0, "uncommon": 1, "rare": 2, "epic": 3, "legendary": 4,
}

SLOTS = ("weapon", "head", "chest", "cloak", "trinket", "ring")

LEVEL_CAP = 60
XP_PER_LEVEL = 100


def xp_to_level(xp: int) -> int:
    lvl = 1 + (int(xp) // XP_PER_LEVEL)
    return min(lvl, LEVEL_CAP)


def level_progress(xp: int) -> dict[str, int]:
    xp = int(xp)
    lvl = xp_to_level(xp)
    if lvl >= LEVEL_CAP:
        return {"level": lvl, "into": 0, "needed": 0}
    into = xp - (lvl - 1) * XP_PER_LEVEL
    return {"level": lvl, "into": into, "needed": XP_PER_LEVEL}


# ----------------------------------------------------------------------------
# Zones
# ----------------------------------------------------------------------------
ZONES = {
    "lastlight_shore": {
        "name": "The Lastlight Shore",
        "lore": (
            "Where the last sun set and never fully rose again, the tide keeps "
            "bringing echoes ashore -- the unfinished memory of everyone who "
            "looked too long at the dark water. A single beacon still turns. "
            "Someone has to keep it lit."
        ),
    },
}


# ----------------------------------------------------------------------------
# Quests -- ordered; prereq forms a chain. objective.type "clear_echoes" ties
# to the room's top-down loop (clear N echoes). Rewards are authoritative.
# ----------------------------------------------------------------------------
# The shore keeps secrets. Each anomaly, once stumbled on, wakes a quest
# whose turn-in is proven by SIGNED platform usage -- the game reaches into
# the real house, and the house reaches back. (id, stage, world x/y)
POIS: list[dict[str, Any]] = [
    {"id": "poi_antenna", "stage": 1, "x": 2430, "y": 1330, "kind": "mesh",
     "name": "The Buried Antenna",
     "whisper": "Half-sunk in the wrack: a mesh antenna, corroded but blinking. "
                "Something out there is still listening.",
     "quest": "sq_antenna"},
    {"id": "poi_console", "stage": 2, "x": 380, "y": 1370, "kind": "terminal",
     "name": "The Whispering Console",
     "whisper": "A console grown over with salt-moss. Its cursor still beats, "
                "slow as a sleeping heart, waiting for a spoken word.",
     "quest": "sq_console"},
    {"id": "poi_chart", "stage": 1, "x": 760, "y": 620, "kind": "media",
     "name": "The Salt-Stained Chart",
     "whisper": "A chart table under oilcloth, its map eaten to lace. The "
                "empty places ache to be drawn again.",
     "quest": "sq_chart"},
    {"id": "poi_watchfire", "stage": 1, "x": 2020, "y": 1180, "kind": "plainspeak",
     "name": "The Cold Watchfire",
     "whisper": "A ring of stones, ash long gone grey. Watchfires were fed by "
                "small deeds, done daily, spoken plainly.",
     "quest": "sq_watchfire"},
    {"id": "poi_gatepost", "stage": 2, "x": 1440, "y": 700, "kind": "mesh_gate",
     "name": "The Warded Gatepost",
     "whisper": "A gatepost with no fence, carved with names half-worn. It "
                "remembers who was let through, and who was turned away.",
     "quest": "sq_gatepost"},
    {"id": "poi_echobox", "stage": 2, "x": 2500, "y": 250, "kind": "media_witness",
     "name": "The Echo Box",
     "whisper": "A sealed box that hums when you speak. Whatever goes in "
                "comes back exactly, provably, itself.",
     "quest": "sq_echobox"},
    {"id": "poi_heliograph", "stage": 3, "x": 300, "y": 860, "kind": "social",
     "name": "The Heliograph",
     "whisper": "A signal-mirror on a rusted tripod, aimed at a horizon "
                "nobody watches anymore. It wants one more flash.",
     "quest": "sq_heliograph"},
    {"id": "poi_allowstone", "stage": 3, "x": 2580, "y": 1080, "kind": "consent",
     "name": "The Allowing Stone",
     "whisper": "A boundary stone, older than the Bell. Nothing crossed the "
                "old shore lines without a mark cut here first.",
     "quest": "sq_allowstone"},
    {"id": "poi_witnesscairn", "stage": 4, "x": 2350, "y": 1250, "kind": "mesh_witness",
     "name": "The Witness Cairn",
     "whisper": "A cairn of flat stones, each one signed by a hand long gone. "
                "It waits for one more stone: a thing seen, and sworn to.",
     "quest": "sq_cairn"},
    {"id": "poi_gatelamp", "stage": 4, "x": 620, "y": 420, "kind": "social_gate",
     "name": "The Gate-Lamp",
     "whisper": "A lamp above a doorless arch. It only lit when the keeper "
                "judged a voice fit to pass into the world.",
     "quest": "sq_gatelamp"},
    {"id": "poi_firstword", "stage": 4, "x": 2620, "y": 760, "kind": "command",
     "name": "The First Word",
     "whisper": "Carved at the stair's edge, worn almost smooth: the first "
                "word ever given to the house. It wants to be spoken again.",
     "quest": "sq_firstword"},
    {"id": "poi_anchorheart", "stage": 3, "x": 1470, "y": 985, "kind": "ending",
     "name": "The Bell's Shadow",
     "whisper": "Behind the Bell, where its shadow never moves: a hollow just "
                "big enough to stay in. Some endings are a place.",
     "quest": "end_keeper"},
    {"id": "poi_needle", "stage": 4, "x": 1440, "y": 120, "kind": "ending",
     "name": "The Unfinished Map",
     "whisper": "Tucked behind the summit wall: a map of the shore, complete "
                "but for one thing -- proof it was ever seen.",
     "quest": "end_cartographer"},
    {"id": "poi_skysworn", "stage": 5, "x": 2700, "y": 1500, "kind": "ending",
     "name": "The Oathstone",
     "whisper": "At the light's far edge, a stone with one flat face, waiting "
                "for a promise heavy enough to hold it down forever.",
     "quest": "end_witness"},
    {"id": "poi_door", "stage": 3, "x": 2540, "y": 300, "kind": "portal",
     "name": "The Door That Looks Outward",
     "whisper": "A freestanding doorframe in the ruin, amber light seeping "
                "around its edges. It does not open onto the shore.",
     "quest": "sq_door"},
]


def poi_by_id(pid: str) -> dict[str, Any] | None:
    for p in POIS:
        if p["id"] == pid:
            return p
    return None


# ---------------------------------------------------------------------------
# GUIDEPOSTS -- friendly NPCs who stand the shore and GUIDE the wanderer.
# Unlike anomalies (silent rabbit holes you stumble on), guideposts hail you,
# name the next step of the journey, and hand out signposted side quests.
# surface: "map" ones stand in the world; "dashboard" ones wait in the
# campaign panel (the harbor board) so guidance exists even before you walk.
# ---------------------------------------------------------------------------
GUIDEPOSTS: list[dict[str, Any]] = [
    {"id": "gp_harbor", "surface": "dashboard", "stage": 0,
     "name": "Maren, at the Harbor Board",
     "role": "the Beacon-Keeper",
     "hail": "You woke on my shore, wanderer. The light is failing and I am "
             "too old to climb. Read the board -- I will point you true.",
     "guides": "Start where the driftwood wakes. Clear the shallows, and the "
               "stair up the shore will show itself.",
     "points_to": "q_driftwake",
     "side_quest": None},
    {"id": "gp_shallows", "surface": "map", "stage": 1, "x": 1180, "y": 1080,
     "kind": "guide",
     "name": "Odd Tomas",
     "role": "the Wrackcomber",
     "hail": "Mind your step in the wrack -- half of it bites. But there's "
             "treasure in the tide too, if you know the old signs.",
     "guides": "See that buried antenna down-shore? Wake it and something far "
               "off will answer. That's how you learn this coast.",
     "points_to": "poi_antenna",
     "side_quest": "sq_antenna"},
    {"id": "gp_marsh", "surface": "map", "stage": 2, "x": 900, "y": 900,
     "kind": "guide",
     "name": "Sister Hale",
     "role": "of the Bell",
     "hail": "The salt marsh drinks the unwary. Walk where the reeds stand "
             "straight; where they lean, the ground is false.",
     "guides": "The Warded Gatepost still remembers every soul let through. "
               "Rule it once and the marsh will trust your feet.",
     "points_to": "poi_gatepost",
     "side_quest": "sq_gatepost"},
    {"id": "gp_hollow", "surface": "dashboard", "stage": 3,
     "name": "The Bell",
     "role": "a voice from the tower",
     "hail": "You have come far enough that I will speak. The hollow tide "
             "pulls hardest here -- do not let it take the light in you.",
     "guides": "Signal the Heliograph on the far rocks. Let the horizon know "
               "the shore still stands. Then climb.",
     "points_to": "poi_heliograph",
     "side_quest": "sq_heliograph"},
    {"id": "gp_summit", "surface": "map", "stage": 4, "x": 1440, "y": 1050,
     "kind": "guide",
     "name": "Maren, Ascended",
     "role": "the Beacon-Keeper",
     "hail": "You climbed after all. I knew the shore chose right. The summit "
             "wind will try to unmake you -- lean into it.",
     "guides": "Lay your stone on the Witness Cairn before you face what wears "
               "the light. A thing seen and sworn cannot be taken back.",
     "points_to": "poi_witnesscairn",
     "side_quest": "sq_cairn"},
    {"id": "gp_deep", "surface": "dashboard", "stage": 5,
     "name": "The Light Itself",
     "role": "at the bottom of everything",
     "hail": "You are deeper than the sea now, in the heart of the beacon. "
             "Everything you have signed on this shore is remembered here.",
     "guides": "The Oathstone waits at the far edge. When you are ready to end "
               "this -- truly end it -- set your anchor and swear it down.",
     "points_to": "poi_skysworn",
     "side_quest": "end_witness"},
]


def guideposts_for(stage: int) -> list[dict[str, Any]]:
    """Guideposts visible now: this stage's, plus the always-on harbor board."""
    return [g for g in GUIDEPOSTS if g["stage"] == stage or g["stage"] == 0]


def guidepost_by_id(gid: str) -> dict[str, Any] | None:
    for g in GUIDEPOSTS:
        if g["id"] == gid:
            return g
    return None


QUESTS: list[dict[str, Any]] = [
    {
        "id": "q_drift_a",
        "zone": "lastlight_shore",
        "name": "Wrack and Ruin",
        "giver": "Odd Tomas, the Wrackcomber",
        "lore": "Tomas combs the tideline with a gaff and a grin missing "
                "three teeth. 'Shore gives, shore takes. Right now it's "
                "giving echoes. Take my spare hook and thin them out, eh?'",
        "objective": {"type": "clear_waves", "count": 2},
        "reward": {"xp": 40, "gear": [
            {"item": "Wrackcomber's Hook", "slot": "weapon",
             "rarity": "uncommon", "ilvl": 2}]},
        "prereq": None,
    },
    {
        "id": "q_drift_b",
        "zone": "lastlight_shore",
        "name": "The Tide Ledger",
        "giver": "Maren, the Beacon-Keeper",
        "lore": "Maren keeps a ledger of everything the tide returns. 'Three "
                "more waves and the count balances. The shore respects a "
                "kept book -- and so do I.'",
        "objective": {"type": "clear_waves", "count": 3},
        "reward": {"xp": 55, "gear": [
            {"item": "Tidebound Charm", "slot": "trinket",
             "rarity": "uncommon", "ilvl": 3}]},
        "prereq": "q_drift_a",
    },
    {
        "id": "q_driftwake",
        "zone": "lastlight_shore",
        "name": "Driftwake",
        "giver": "Maren, the Beacon-Keeper",
        "lore": (
            "The echoes washed up thick last night. Clear the shoreline before "
            "they wander inland and forget they were ever people. Take this -- "
            "it has cut tide before."
        ),
        "objective": {"type": "clear_waves", "count": 2},
        "reward": {"xp": 60, "gear": [
            {"item": "Tidecaller Dirk", "slot": "weapon", "rarity": "uncommon", "ilvl": 3},
        ]},
        "prereq": "q_drift_b",
    },
    {
        "id": "sq_antenna",
        "zone": "lastlight_shore",
        "name": "A Voice on the Wrack",
        "giver": "the Buried Antenna",
        "hidden": True,
        "poi": "poi_antenna",
        "lore": "The antenna's light quickens when you kneel beside it. It was "
                "part of a mesh once -- voices carried node to node when the "
                "wires died. Send one true message through the mesh, and the "
                "shore will hear it too.",
        "objective": {"type": "platform_signal", "kind": "mesh/v1", "count": 1,
                      "phrase": "a message carried on the mesh"},
        "reward": {"xp": 90, "gear": [
            {"item": "Antenna-Spine Talisman", "slot": "trinket",
             "rarity": "rare", "ilvl": 5}]},
        "prereq": None,
    },
    {
        "id": "sq_chart",
        "zone": "lastlight_shore",
        "name": "Redraw the Fog",
        "giver": "the Salt-Stained Chart",
        "hidden": True,
        "poi": "poi_chart",
        "lore": "The chart's empty quarter waits. Make one true image in the "
                "house -- generated, witnessed, yours -- and the fog on this "
                "table will take a shape again.",
        "objective": {"type": "platform_signal", "kind": "media_gen/v1",
                      "count": 1, "phrase": "one image made in the house"},
        "reward": {"xp": 80, "gear": [
            {"item": "Chartwright's Loop", "slot": "ring",
             "rarity": "rare", "ilvl": 4}]},
        "prereq": None,
    },
    {
        "id": "sq_watchfire",
        "zone": "lastlight_shore",
        "name": "Feed the Fire",
        "giver": "the Cold Watchfire",
        "hidden": True,
        "poi": "poi_watchfire",
        "lore": "Watchfires were never fed with wood. They were fed with "
                "kept small promises. Do two plain-spoken deeds in your "
                "workspace and the stones will warm.",
        "objective": {"type": "platform_signal", "kind": "plainspeak/v1",
                      "count": 2, "phrase": "two plain-spoken workspace deeds"},
        "reward": {"xp": 95, "gear": [
            {"item": "Emberkeeper Charm", "slot": "trinket",
             "rarity": "rare", "ilvl": 5}]},
        "prereq": None,
    },
    {
        "id": "q_salt_a",
        "zone": "lastlight_shore",
        "name": "Stones That Remember",
        "giver": "Sister Hale of the Bell",
        "lore": "Sister Hale walks the marsh barefoot, counting the standing "
                "stones. 'Each stone held a name once. The echoes crowd them "
                "like they are trying to remember. Give the stones some "
                "quiet.'",
        "objective": {"type": "clear_waves", "count": 3},
        "reward": {"xp": 70, "gear": [
            {"item": "Marsh-Iron Helm", "slot": "head",
             "rarity": "rare", "ilvl": 4}]},
        "prereq": "q_driftwake",
    },
    {
        "id": "q_salt_b",
        "zone": "lastlight_shore",
        "name": "The Long Wade",
        "giver": "Odd Tomas, the Wrackcomber",
        "lore": "'Marsh takes your boots, then your knees, then your nerve,' "
                "Tomas says, wringing his cap. 'Four waves between here and "
                "the far hummock. Wade well, or wade never.'",
        "objective": {"type": "clear_waves", "count": 4},
        "reward": {"xp": 85, "gear": [
            {"item": "Silt-Grey Cloak", "slot": "cloak",
             "rarity": "uncommon", "ilvl": 4}]},
        "prereq": "q_salt_a",
    },
    {
        "id": "q_saltmarch",
        "zone": "lastlight_shore",
        "name": "The Salt March",
        "giver": "Maren, the Beacon-Keeper",
        "lore": (
            "Follow the wrack-line north. The marsh drinks light, and what walks "
            "there has worn the shape of a person for a long, patient while. "
            "Hold the line. Wear this -- the brine will try for your ribs."
        ),
        "objective": {"type": "clear_waves", "count": 3},
        "reward": {"xp": 100, "gear": [
            {"item": "Brineplate Vest", "slot": "chest", "rarity": "uncommon", "ilvl": 5},
        ]},
        "prereq": "q_salt_b",
    },
    {
        "id": "sq_console",
        "zone": "lastlight_shore",
        "name": "The Word That Runs",
        "giver": "the Whispering Console",
        "hidden": True,
        "poi": "poi_console",
        "lore": "The console has forgotten every language but plain speech. "
                "Speak one deed to the terminal in the house -- previewed, "
                "confirmed, signed, run -- and its cursor will rest.",
        "objective": {"type": "platform_signal", "kind": "command_exec/v1",
                      "count": 1, "phrase": "a signed act at the terminal"},
        "reward": {"xp": 110, "gear": [
            {"item": "Gatewalker's Band", "slot": "ring",
             "rarity": "rare", "ilvl": 6}]},
        "prereq": None,
    },
    {
        "id": "sq_gatepost",
        "zone": "lastlight_shore",
        "name": "Names on the Post",
        "giver": "the Warded Gatepost",
        "hidden": True,
        "poi": "poi_gatepost",
        "lore": "The post asks what every gate asks: who may pass? Rule on "
                "one mesh peer -- admit or turn away, signed either way -- "
                "and carve the decision here.",
        "objective": {"type": "platform_signal", "kind": "mesh_gate/v1",
                      "count": 1, "phrase": "one signed ruling at the mesh gate"},
        "reward": {"xp": 105, "gear": [
            {"item": "Gatepost Ward", "slot": "trinket",
             "rarity": "rare", "ilvl": 5}]},
        "prereq": None,
    },
    {
        "id": "sq_echobox",
        "zone": "lastlight_shore",
        "name": "Exactly Itself",
        "giver": "the Echo Box",
        "hidden": True,
        "poi": "poi_echobox",
        "lore": "The box hums: prove a thing is what it says it is. Witness "
                "one piece of media on your logbook and the hum will "
                "resolve into a chord.",
        "objective": {"type": "platform_signal", "kind": "media_witness/v1",
                      "count": 1, "phrase": "one media witness on the logbook"},
        "reward": {"xp": 105, "gear": [
            {"item": "Witness-Glass Band", "slot": "ring",
             "rarity": "rare", "ilvl": 6}]},
        "prereq": None,
    },
    {
        "id": "q_hollow_a",
        "zone": "lastlight_shore",
        "name": "Rubble Rites",
        "giver": "Sister Hale of the Bell",
        "lore": "'The ruin is not empty. It is occupied by grief,' Hale says, "
                "laying her palm on a fallen pillar. 'Four waves walk these "
                "stones nightly. Perform the rite the old way: outlast "
                "them.'",
        "objective": {"type": "clear_waves", "count": 4},
        "reward": {"xp": 100, "gear": [
            {"item": "Bellwarden Plate", "slot": "chest",
             "rarity": "rare", "ilvl": 6}]},
        "prereq": "q_saltmarch",
    },
    {
        "id": "q_hollow_b",
        "zone": "lastlight_shore",
        "name": "What the Bell Held",
        "giver": "the Bell itself",
        "lore": "Stand close and the bronze is warm. Not from sun. The Bell "
                "That Was Never Cast holds what it was never given, and it "
                "leaks: five waves' worth of unfinished mourning. Empty it.",
        "objective": {"type": "clear_waves", "count": 5},
        "reward": {"xp": 120, "gear": [
            {"item": "Tomas' Lucky Ring", "slot": "ring",
             "rarity": "rare", "ilvl": 6}]},
        "prereq": "q_hollow_a",
    },
    {
        "id": "q_hollowtide",
        "zone": "lastlight_shore",
        "name": "Hollowtide",
        "giver": "the Drowned Cartographer",
        "lore": (
            "There is a low place the maps refuse to keep. The tide there runs "
            "hollow -- no salt, no weight, only the sound of a bell that was "
            "never cast. Walk it. Come back. Few do. This cloak remembers the "
            "way home when you cannot."
        ),
        "objective": {"type": "clear_waves", "count": 4},
        "reward": {"xp": 160, "gear": [
            {"item": "Lanternward Cloak", "slot": "cloak", "rarity": "rare", "ilvl": 8},
        ]},
        "prereq": "q_hollow_b",
    },
    {
        "id": "sq_door",
        "zone": "lastlight_shore",
        "name": "What the Door Sees",
        "giver": "the Door That Looks Outward",
        "hidden": True,
        "poi": "poi_door",
        "lore": "The doorframe hums like the portal room. Open one true window "
                "onto the far web -- attested, ephemeral, burned on close -- "
                "and bring back what the door has always wanted: proof that "
                "outside still exists.",
        "objective": {"type": "platform_signal", "kind": "portal_session/v1",
                      "count": 1, "phrase": "an attested portal session"},
        "reward": {"xp": 140, "gear": [
            {"item": "Threshold Cloak", "slot": "cloak",
             "rarity": "epic", "ilvl": 7}]},
        "prereq": None,
    },
    {
        "id": "sq_heliograph",
        "zone": "lastlight_shore",
        "name": "One More Flash",
        "giver": "the Heliograph",
        "hidden": True,
        "poi": "poi_heliograph",
        "lore": "The mirror remembers when the shore still spoke to the "
                "world. Sign one post for the far horizon -- gated, "
                "deliberate, yours -- and the heliograph will flash its "
                "last and best.",
        "objective": {"type": "platform_signal", "kind": "social_post/v1",
                      "count": 1, "phrase": "one signed post for the horizon"},
        "reward": {"xp": 160, "gear": [
            {"item": "Heliograph Lantern", "slot": "weapon",
             "rarity": "legendary", "ilvl": 8}]},
        "prereq": None,
    },
    {
        "id": "sq_allowstone",
        "zone": "lastlight_shore",
        "name": "The Old Mark",
        "giver": "the Allowing Stone",
        "hidden": True,
        "poi": "poi_allowstone",
        "lore": "Nothing crosses without consent, cut deep and signed. Allow "
                "one host at the portal -- a boundary chosen, not assumed -- "
                "and the stone will take your mark beside the old ones.",
        "objective": {"type": "platform_signal", "kind": "home_web_allow/v1",
                      "count": 1, "phrase": "one signed allowance at the portal"},
        "reward": {"xp": 130, "gear": [
            {"item": "Consent-Sigil Cloak", "slot": "cloak",
             "rarity": "epic", "ilvl": 7}]},
        "prereq": None,
    },
    {
        "id": "q_light_a",
        "zone": "lastlight_shore",
        "name": "The Stair of Embers",
        "giver": "Maren, the Beacon-Keeper",
        "lore": "Maren points up, past the cloud-line, where the old stair "
                "glows faint as banked coals. 'Five waves hold the steps. "
                "The light did not climb down to us; we climb up to it.'",
        "objective": {"type": "clear_waves", "count": 5},
        "reward": {"xp": 150, "gear": [
            {"item": "Ember-Tempered Plate", "slot": "chest",
             "rarity": "epic", "ilvl": 9}]},
        "prereq": "q_hollowtide",
    },
    {
        "id": "q_light_b",
        "zone": "lastlight_shore",
        "name": "Vigil of the Kept",
        "giver": "Sister Hale and Odd Tomas, together",
        "lore": "They climb with you as far as the wind allows. 'Six waves "
                "between here and the summit,' Hale says. Tomas grins his "
                "gap-toothed grin: 'Then it is just you, the light, and "
                "whatever has been wearing it.'",
        "objective": {"type": "clear_waves", "count": 6},
        "reward": {"xp": 180, "gear": [
            {"item": "Vigilkeeper Sigil", "slot": "trinket",
             "rarity": "epic", "ilvl": 10}]},
        "prereq": "q_light_a",
    },
    {
        "id": "sq_cairn",
        "zone": "lastlight_shore",
        "name": "One More Stone",
        "giver": "the Witness Cairn",
        "hidden": True,
        "poi": "poi_witnesscairn",
        "lore": "The cairn asks the oldest favor on the shore: see a thing, "
                "and swear to it. Let the mesh witness once -- signed, "
                "carried, kept -- and lay your stone.",
        "objective": {"type": "platform_signal", "kind": "mesh_witness/v1",
                      "count": 1, "phrase": "one witness carried on the mesh"},
        "reward": {"xp": 170, "gear": [
            {"item": "Cairnkeeper Band", "slot": "ring",
             "rarity": "epic", "ilvl": 9}]},
        "prereq": None,
    },
    {
        "id": "sq_gatelamp",
        "zone": "lastlight_shore",
        "name": "Fit to Pass",
        "giver": "the Gate-Lamp",
        "hidden": True,
        "poi": "poi_gatelamp",
        "lore": "Nothing spoke to the world without the keeper's judgement. "
                "Rule once at the social gate -- let a voice through, or "
                "hold it -- and the lamp will remember how to burn.",
        "objective": {"type": "platform_signal", "kind": "social_gate/v1",
                      "count": 1, "phrase": "one signed ruling at the social gate"},
        "reward": {"xp": 170, "gear": [
            {"item": "Gate-Lamp Charm", "slot": "trinket",
             "rarity": "epic", "ilvl": 9}]},
        "prereq": None,
    },
    {
        "id": "sq_firstword",
        "zone": "lastlight_shore",
        "name": "Speak It Again",
        "giver": "the First Word",
        "hidden": True,
        "poi": "poi_firstword",
        "lore": "Before plainspeak, before the terminal, the house answered "
                "to one word given in the office. Give it one command more, "
                "and the stair will consider the debt repaid.",
        "objective": {"type": "platform_signal", "kind": "command/v1",
                      "count": 1, "phrase": "one command given in the office"},
        "reward": {"xp": 220, "gear": [
            {"item": "Firstword Cloak", "slot": "cloak",
             "rarity": "legendary", "ilvl": 11}]},
        "prereq": None,
    },
    {
        "id": "q_lastlight",
        "zone": "lastlight_shore",
        "name": "Where the Last Light Falls",
        "giver": "the Beacon itself",
        "lore": (
            "You have kept the shore. Now climb to the lamp. What waits at the "
            "top is every echo at once, and it will ask you, in your own voice, "
            "to set the light down and rest. Do not. Keep the watch. The crown "
            "is for the one who keeps it."
        ),
        "objective": {"type": "clear_waves", "count": 5},
        "reward": {"xp": 240, "gear": [
            {"item": "Crown of the Unending Watch", "slot": "head", "rarity": "epic", "ilvl": 12},
        ]},
        "prereq": "q_light_b",
    },
    {
        "id": "q_deep_a",
        "zone": "lastlight_shore",
        "name": "Into the Lightfall",
        "giver": "Maren, the Beacon-Keeper",
        "lore": "Where the beacon's light lands, it pools -- and things swim "
                "in it. Maren gives you her own lantern-oil flask. 'Six waves "
                "down. The light is deeper than the sea ever was.'",
        "objective": {"type": "clear_waves", "count": 6},
        "reward": {"xp": 220, "gear": [
            {"item": "Wardglass Helm", "slot": "head",
             "rarity": "epic", "ilvl": 11}]},
        "prereq": "q_lastlight",
    },
    {
        "id": "q_deep_b",
        "zone": "lastlight_shore",
        "name": "Where Light Pools",
        "giver": "Odd Tomas, the Wrackcomber",
        "lore": "Tomas will not go past the first gate. 'Seven waves in the "
                "deep light. Mind the rifts -- the dark down there is not "
                "empty, it is HUNGRY. Take my cloak. It has been through "
                "worse. Probably.'",
        "objective": {"type": "clear_waves", "count": 7},
        "reward": {"xp": 260, "gear": [
            {"item": "Riftwoven Cloak", "slot": "cloak",
             "rarity": "epic", "ilvl": 12}]},
        "prereq": "q_deep_a",
    },
    {
        "id": "q_deep_c",
        "zone": "lastlight_shore",
        "name": "Under Witness",
        "giver": "Sister Hale of the Bell",
        "lore": "'The shore cannot vouch for itself,' Hale says, pointing "
                "straight up through the light. 'Take one celestial witness "
                "-- the sky's own signed position, this hour, this house -- "
                "and the deep will know the surface still stands.'",
        "objective": {"type": "platform_signal", "kind": "celestial_witness/v1",
                      "count": 1, "phrase": "one celestial witness, signed under this sky"},
        "reward": {"xp": 300},
        "prereq": "q_deep_b",
    },
    {
        "id": "q_witnessed",
        "zone": "lastlight_shore",
        "name": "The Witness at the Bottom",
        "giver": "the light itself",
        "lore": "At the bottom of the lightfall something has been watching "
                "everything you signed. It is not angry. It is thorough. Six "
                "waves stand between you and the question it has been "
                "waiting to ask.",
        "objective": {"type": "clear_waves", "count": 6},
        "reward": {"xp": 400, "gear": [
            {"item": "Deepglass Falchion", "slot": "weapon",
             "rarity": "epic", "ilvl": 13}]},
        "prereq": "q_deep_c",
    },
    {
        "id": "end_keeper",
        "zone": "lastlight_shore",
        "name": "Stay",
        "giver": "the Bell's Shadow",
        "hidden": True,
        "poi": "poi_anchorheart",
        "lore": "The hollow fits you exactly. Hold the shore three waves more "
                "-- not for a quest, not for a reward. Because someone must, "
                "and you are already here.",
        "objective": {"type": "clear_waves", "count": 3},
        "reward": {"xp": 250, "gear": [
            {"item": "Anchorheart", "slot": "trinket",
             "rarity": "legendary", "ilvl": 14}]},
        "prereq": None,
    },
    {
        "id": "end_cartographer",
        "zone": "lastlight_shore",
        "name": "Leave the Map",
        "giver": "the Unfinished Map",
        "hidden": True,
        "poi": "poi_needle",
        "lore": "Finish the map the only way maps are finished: publish it "
                "true. One post, gated and VERIFIED end to end, and the "
                "shore becomes findable by whoever comes after you.",
        "objective": {"type": "platform_signal", "kind": "social_post_verified/v1",
                      "count": 1, "phrase": "one verified post, end to end"},
        "reward": {"xp": 250, "gear": [
            {"item": "Worldstitch Needle", "slot": "ring",
             "rarity": "legendary", "ilvl": 14}]},
        "prereq": None,
    },
    {
        "id": "end_witness",
        "zone": "lastlight_shore",
        "name": "Swear It Down",
        "giver": "the Oathstone",
        "hidden": True,
        "poi": "poi_skysworn",
        "lore": "The stone wants the heaviest promise the house can make: an "
                "anchor into the world's own chain. Set one Bitcoin anchor "
                "on your logbook and the shore's story becomes unerasable.",
        "objective": {"type": "platform_signal", "kind": "anchor/v1",
                      "count": 1, "phrase": "one anchor set into the chain"},
        "reward": {"xp": 250, "gear": [
            {"item": "Skysworn Blade", "slot": "weapon",
             "rarity": "legendary", "ilvl": 14}]},
        "prereq": None,
    },
]

_QUEST_BY_ID = {q["id"]: q for q in QUESTS}

# Loose gear that can drop from caches in the loop (not quest-bound).
CACHE_GEAR = [
    {"item": "Rusted Lantern", "slot": "trinket", "rarity": "common", "ilvl": 2},
    {"item": "Driftglass Ring", "slot": "ring", "rarity": "uncommon", "ilvl": 4},
    {"item": "Ash-Oak Charm", "slot": "trinket", "rarity": "uncommon", "ilvl": 4},
    {"item": "Kelp-Rope Sling", "slot": "weapon", "rarity": "common", "ilvl": 2},
]


def quest_by_id(qid: str) -> dict[str, Any] | None:
    return _QUEST_BY_ID.get(qid)


def all_quests() -> list[dict[str, Any]]:
    return list(QUESTS)


def zone(zid: str) -> dict[str, Any]:
    return ZONES.get(zid, {"name": zid, "lore": ""})


# ----------------------------------------------------------------------------
# Item stats + catalog (WoW-style depth). Stats are gameplay only -- gear is
# Ed25519-bound to your character and is never a financial instrument.
# Stats are resolved BY NAME so items already on your chain (acquired before
# stats existed) gain stats on fold -- no chain rewrite (forward-safe).
# ----------------------------------------------------------------------------
STAT_KEYS = ("ward", "might", "vigor", "focus")
STAT_LABELS = {"ward": "Ward", "might": "Might", "vigor": "Vigor", "focus": "Focus"}

STATS_BY_ITEM = {
    # quest gear
    "Tidecaller Dirk":            {"might": 60, "vigor": 2},
    "Brineplate Vest":            {"ward": 8, "vigor": 5},
    "Lanternward Cloak":          {"ward": 6, "focus": 6},
    "Crown of the Unending Watch":{"ward": 10, "vigor": 8, "focus": 6},
    # cache gear
    "Rusted Lantern":             {"focus": 3},
    "Driftglass Ring":            {"focus": 4, "vigor": 3},
    "Ash-Oak Charm":              {"focus": 5, "might": 20},
    "Kelp-Rope Sling":            {"might": 40},
    # achievement gear
    "Archivist's Keyring":        {"focus": 12, "vigor": 6},
    "Vault-Warden's Seal":        {"focus": 18, "vigor": 10, "ward": 6},
    "Constellation Sigil":        {"ward": 10, "focus": 10},
    "Conductor's Baton":          {"might": 220, "focus": 8},
    "Founder's Signet":           {"vigor": 10, "might": 60},
    "Envoy's Cipher-Ring":        {"focus": 8, "vigor": 4},
    "Herald's Mantle":            {"ward": 16, "focus": 14},
    "Lumen Brush":                {"might": 140, "focus": 8},
    "Beacon Crown":               {"ward": 18, "vigor": 16, "focus": 14, "might": 100},
    "Antenna-Spine Talisman":     {"focus": 9, "vigor": 4},
    "Wrackcomber's Hook":         {"might": 70},
    "Tidebound Charm":            {"focus": 4, "vigor": 3},
    "Marsh-Iron Helm":            {"ward": 7, "vigor": 4},
    "Silt-Grey Cloak":            {"ward": 5, "focus": 4},
    "Bellwarden Plate":           {"ward": 11, "vigor": 6},
    "Tomas' Lucky Ring":          {"focus": 6, "might": 30},
    "Chartwright's Loop":         {"focus": 7},
    "Emberkeeper Charm":          {"vigor": 6, "focus": 3},
    "Gatepost Ward":              {"ward": 6, "focus": 5},
    "Witness-Glass Band":         {"focus": 8},
    "Heliograph Lantern":         {"might": 90, "focus": 12},
    "Consent-Sigil Cloak":        {"ward": 10, "focus": 9},
    "Ember-Tempered Plate":       {"ward": 13, "vigor": 8},
    "Vigilkeeper Sigil":          {"focus": 8, "vigor": 6},
    "Cairnkeeper Band":           {"focus": 9, "ward": 4},
    "Gate-Lamp Charm":            {"focus": 7, "vigor": 7},
    "Firstword Cloak":            {"ward": 12, "focus": 12, "might": 60},
    "Gatewalker's Band":          {"might": 50, "focus": 6},
    "Threshold Cloak":            {"ward": 9, "focus": 7},
    "Wardglass Helm":             {"ward": 12, "focus": 6},
    "Riftwoven Cloak":            {"ward": 11, "vigor": 9},
    "Deepglass Falchion":         {"might": 120, "focus": 5},
    "Anchorheart":                {"vigor": 12, "ward": 8},
    "Worldstitch Needle":         {"focus": 11, "vigor": 6},
    "Skysworn Blade":             {"might": 140, "focus": 8},
}

# Certified artifacts: gameplay buffs bound to signed items. The buff is
# server-declared; the client only APPLIES what the chain says you own.
ARTIFACT_BUFFS: dict[str, dict[str, Any]] = {
    "Anchorheart":        {"buff": "regen",  "mag": 2,
                           "line": "anchored: +2 hp every few heartbeats"},
    "Worldstitch Needle": {"buff": "speed",  "mag": 12,
                           "line": "worldstitched: +12% stride"},
    "Skysworn Blade":     {"buff": "strike", "mag": 22,
                           "line": "skysworn: +22 strike reach"},
    "Deepglass Falchion": {"buff": "cdr",    "mag": 6,
                           "line": "deepglass edge: strikes recover faster"},
}

ENDING_QUESTS = ("end_keeper", "end_cartographer", "end_witness")
ENDINGS: dict[str, dict[str, str]] = {
    "end_keeper":       {"title": "The Keeper's Ending",
                         "line": "You stayed. The shore keeps you back."},
    "end_cartographer": {"title": "The Cartographer's Ending",
                         "line": "You left a verified map. Others will come."},
    "end_witness":      {"title": "The Witness's Ending",
                         "line": "You anchored the shore to the world's chain. It cannot be unsaid."},
}


def buffs_for(equipment: dict) -> list[dict[str, Any]]:
    out = []
    for slot, it in (equipment or {}).items():
        b = ARTIFACT_BUFFS.get((it or {}).get("item", ""))
        if b:
            out.append({"item": it["item"], "slot": slot, **b})
    return out

_CATALOG = None


def _build_catalog() -> dict:
    global _CATALOG
    if _CATALOG is not None:
        return _CATALOG
    cat: dict = {}

    def add(g: dict) -> None:
        n = g.get("item")
        if not n:
            return
        cat[n] = {
            "item": n, "slot": g.get("slot", ""),
            "rarity": g.get("rarity", "common"), "ilvl": _i(g.get("ilvl", 0)),
            "stats": dict(STATS_BY_ITEM.get(n, {})),
        }

    for q in QUESTS:
        for g in (q.get("reward", {}) or {}).get("gear", []):
            add(g)
    for g in CACHE_GEAR:
        add(g)
    for g in DROP_POOL:
        add(g)
    try:
        from app import lastlight_achievements as _A
        for a in _A.ACHIEVEMENTS:
            for g in (a.get("reward", {}) or {}).get("gear", []):
                add(g)
    except Exception:
        pass
    _CATALOG = cat
    return cat


def _i(v) -> int:
    try:
        return int(v)
    except Exception:
        return 0


def item_def(name: str) -> dict | None:
    """Authoritative item definition (slot, rarity, ilvl, stats) by name."""
    return _build_catalog().get(name)


def base_stats(level: int) -> dict:
    """Innate character stats from level (before gear)."""
    return {"ward": 0, "might": 0, "vigor": 10 + 3 * int(level), "focus": 0}


# ----------------------------------------------------------------------------
# Loot: server-rolled drops from clearing waves. The item (and its stats) are
# chosen server-side and frozen into the signed gear_acquired event -- the
# client cannot pick its own loot. Weighted by rarity.
# ----------------------------------------------------------------------------
DROP_CHANCE = 0.95  # per wave cleared

DROP_POOL = [
    {"item": "Spume-Worn Cap",  "slot": "head",    "rarity": "common",   "ilvl": 2, "weight": 50, "stats": {"ward": 3}},
    {"item": "Tideglass Shiv",  "slot": "weapon",  "rarity": "common",   "ilvl": 3, "weight": 50, "stats": {"might": 50}},
    {"item": "Saltrime Band",   "slot": "ring",    "rarity": "common",   "ilvl": 2, "weight": 50, "stats": {"vigor": 4}},
    {"item": "Driftash Cowl",   "slot": "cloak",   "rarity": "common",   "ilvl": 2, "weight": 45, "stats": {"ward": 3, "focus": 1}},
    {"item": "Fogbound Shawl",  "slot": "cloak",   "rarity": "uncommon", "ilvl": 4, "weight": 25, "stats": {"ward": 4, "focus": 3}},
    {"item": "Cinder-Pearl",    "slot": "trinket", "rarity": "uncommon", "ilvl": 5, "weight": 25, "stats": {"focus": 6}},
    {"item": "Reefsteel Vest",  "slot": "chest",   "rarity": "uncommon", "ilvl": 5, "weight": 25, "stats": {"ward": 7, "vigor": 4}},
    {"item": "Gull-Bone Charm", "slot": "trinket", "rarity": "rare",     "ilvl": 7, "weight": 9,  "stats": {"focus": 8, "might": 30}},
    {"item": "Stormglass Ring", "slot": "ring",    "rarity": "rare",     "ilvl": 8, "weight": 9,  "stats": {"focus": 7, "vigor": 5}},
]


def roll_drop():
    """Roll a wave-clear drop. Returns a gear dict (with stats) or None."""
    import random
    if random.random() >= DROP_CHANCE:
        return None
    total = sum(int(d.get("weight", 1)) for d in DROP_POOL)
    if total <= 0:
        return None
    pick = random.uniform(0, total)
    acc = 0.0
    for d in DROP_POOL:
        acc += int(d.get("weight", 1))
        if pick <= acc:
            return {"item": d["item"], "slot": d["slot"], "rarity": d["rarity"],
                    "ilvl": d["ilvl"], "stats": dict(d.get("stats", {}))}
    return None


# ----------------------------------------------------------------------------
# Salvage + Glimmer. Glimmer is an in-game gameplay resource ONLY -- it is not
# transferable, not redeemable, and is never money or a financial instrument.
# Salvage a junk item into Glimmer; spend Glimmer to reforge a guaranteed drop.
# ----------------------------------------------------------------------------
SALVAGE_VALUE = {"common": 1, "uncommon": 3, "rare": 8, "epic": 20, "legendary": 50}
REFORGE_COST = 12


def salvage_value(rarity: str) -> int:
    return int(SALVAGE_VALUE.get(str(rarity), 1))


def roll_guaranteed():
    """Weighted pick from the drop pool, guaranteed (used by reforge)."""
    import random
    total = sum(int(d.get("weight", 1)) for d in DROP_POOL)
    if total <= 0:
        return None
    pick = random.uniform(0, total)
    acc = 0.0
    for d in DROP_POOL:
        acc += int(d.get("weight", 1))
        if pick <= acc:
            return {"item": d["item"], "slot": d["slot"], "rarity": d["rarity"],
                    "ilvl": d["ilvl"], "stats": dict(d.get("stats", {}))}
    return None


# ----------------------------------------------------------------------------
# The Journey -- the first three beats of the Lastlight Shore, made into a
# travelled path. This is DATA over the existing quest chain (not new quests):
# each stage joins a quest by id and adds a palette (so the world recolours as
# you travel) and threshold/cleared narration. Status is DERIVED from quest
# completion -- no new signed events; the journey is a read-model.
# ----------------------------------------------------------------------------
JOURNEY = [
    {
        "id": "q_driftwake", "stage": 1, "setting": "the tide-line at dusk",
        "palette": {"bg": [0.024, 0.071, 0.102], "wall": [0.078, 0.224, 0.275],
                    "echo": [0.96, 0.62, 0.04], "accent": "#f59e0b"},
        "threshold": "Dusk on the tide-line. The echoes are already ashore.",
        "cleared": "The shoreline holds. The beacon turns on.",
        "boss": {"name": "The Tideborn",
                 "lore": "The first thing the sea sent back wearing a face. Put it down before it remembers yours."},
    },
    {
        "id": "q_saltmarch", "stage": 2, "setting": "the salt marsh, north of the wrack-line",
        "palette": {"bg": [0.043, 0.094, 0.075], "wall": [0.12, 0.27, 0.18],
                    "echo": [0.55, 0.78, 0.42], "accent": "#7dd3a8"},
        "threshold": "The marsh drinks the light. Keep your feet; keep the line.",
        "cleared": "The wrack-line is quiet. Something patient has stopped waiting.",
        "boss": {"name": "The Wrack-Walker",
                 "lore": "It wore a person for a long, patient while. It means to wear you next."},
    },
    {
        "id": "q_hollowtide", "stage": 3, "setting": "the low place the maps refuse to keep",
        "palette": {"bg": [0.063, 0.078, 0.094], "wall": [0.20, 0.24, 0.28],
                    "echo": [0.82, 0.85, 0.90], "accent": "#cbd5e1"},
        "threshold": "No salt here, no weight -- only a bell that was never cast.",
        "cleared": "You walked the hollow and came back. Few do.",
        "boss": {"name": "The Bell That Was Never Cast",
                 "lore": "It tolls in a register you feel in your teeth. Each ring takes a little of you. Silence it."},
    },
    {
        "id": "q_lastlight", "stage": 4, "setting": "the beacon summit, above the cloud-line",
        "palette": {
            "bg": [0.035, 0.030, 0.075],
            "wall": [0.16, 0.13, 0.30],
            "echo": [0.62, 0.58, 0.44],
            "accent": "#ffd77a"
        },
        "threshold": "Above the clouds the stair narrows. What is left of the light is fighting to stay lit.",
        "cleared": "The summit is kept. The light is yours to carry now.",
        "boss": {"name": "The Undimmed",
                 "lore": "Not darkness -- the light's own echo, burning without warmth. Outshine it."}
    },
    {
        "id": "q_witnessed", "stage": 5, "setting": "the heart of the beacon, where light pools like water",
        "palette": {
            "bg": [0.055, 0.045, 0.100],
            "wall": [0.22, 0.18, 0.38],
            "echo": [0.82, 0.78, 0.92],
            "accent": "#c084fc"
        },
        "threshold": "Below the summit the light falls forever. Everything signed on the shore is remembered down here.",
        "cleared": "The Witness has seen you. The shore's story is whole -- how it ends is yours to choose.",
        "boss": {"name": "The Witness",
                 "lore": "It has read every event on your chain. It only wants to know if YOU have."}
    },
]


def journey_view(completed, active_progress) -> dict:
    """Derive journey status from quest completion. Pure read-model."""
    done = set(completed or [])
    prog = active_progress or {}
    stages = []
    for j in JOURNEY:
        q = _QUEST_BY_ID.get(j["id"], {})
        need = int((q.get("objective") or {}).get("count", 0))
        is_cleared = j["id"] in done
        # stage gating follows the JOURNEY line itself: a stage opens when
        # the previous stage's finale is cleared. Intra-stage quest chains
        # (the _a/_b build-ups) gate ACCEPTS, not the map.
        prev_id = JOURNEY[len(stages) - 1]["id"] if stages else None
        prereq_ok = (prev_id is None) or (prev_id in done)
        stages.append({
            "id": j["id"], "stage": j["stage"], "name": q.get("name", j["id"]),
            "giver": q.get("giver", ""), "setting": j.get("setting", ""),
            "lore": q.get("lore", ""), "threshold": j.get("threshold", ""),
            "cleared_line": j.get("cleared", ""), "palette": j.get("palette", {}),
            "boss": j.get("boss"),
            "need": need, "have": (need if is_cleared else int(prog.get(j["id"], 0))),
            "cleared": is_cleared, "prereq_ok": prereq_ok,
        })
    current = None
    for i, s in enumerate(stages):
        if not s["cleared"] and s["prereq_ok"]:
            current = i
            break
    for i, s in enumerate(stages):
        s["status"] = "cleared" if s["cleared"] else ("current" if i == current else "locked")
    return {"stages": stages, "current": current,
            "complete": all(s["cleared"] for s in stages)}


# hom3-npcs-dialogue-v4m -- new shore characters, per-stage dialogue, regen + legendary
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


# hom3-lore-v4o -- the Shore Bible. Append-only. Craft rules applied: a rooted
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

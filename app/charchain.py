"""
charchain: LastLight sovereign character identity + progression.

DROP 1 -- the smallest surface that proves the mechanic (per Overwatch
LastLight ruling). What this module is, and is NOT:

  * A character is created ONCE per member (v6c kin fix: the operator
    and each Legacy-forged kin hold one character each on this
    instance's chain; genesis carries an optional "member" field --
    absent means the operator, preserving every pre-v6c chain as-is). At genesis the core mints an
    Ed25519 "birth keypair", the birth key self-signs a birth certificate
    (birth_sig), and then the DEVICE SESSION SIGNER (your sovereign key,
    available only while the office is unlocked -- the confirm gate) signs
    a charchain/v1 GENESIS event onto the Logbook. The birth private key is
    used once and discarded: Drop 1 roots ownership in YOUR device chain.
    Per-character co-signing key custody is a deliberate later-drop
    hardening, not an omission.

  * Progression (level cleared, gear acquired, ...) is an append-only
    charchain/v1 event, device-signed under the same confirm gate, that
    references the character's PUBLIC identity. Character state is folded
    back out of the chain -- the chain IS the save.

  * Tamper-evidence (gate A3) reuses the Logbook's own signature/prev-hash
    chain verification, plus a birth_sig check. Tamper-EVIDENT and
    verifiable -- never "tamper-proof".

SAF3 / A7: this module exposes only PUBLIC identity + folded public state.
It never returns a private key (none is persisted) and the ONLY write path
is through ops_chain.emit under the confirm gate. The browser game never
signs and never touches the keystore.

A4: pure-local. No network. Ever.

Cadence: LastLight content advances on its OWN cadence, decoupled from the
OS version line. Nothing here sits on the OS critical path.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

KIND = "charchain/v1"

# Progression event types recognized by the Drop 1 fold. Unknown types are
# preserved on-chain (append-only, never rejected) but do not mutate derived
# state until a later drop teaches the fold to read them -- this is the
# forward-migration property (gate A2): new content cannot wipe old chain.
ALLOWED_EVENTS = ("level_cleared", "gear_acquired", "checkpoint",
                  "quest_started", "quest_completed", "achievement_unlocked",
                  "gear_equipped", "gear_unequipped",
                  "item_salvaged", "item_reforged", "poi_discovered")

# Events a CLIENT may request through the public /progress path. Reward-bearing
# events (gear_acquired, quest_*) are NEVER client-driven -- they are minted
# server-side from authoritative content (anti-forge). level_cleared XP is
# clamped to KILL_XP regardless of what the client sends.
PUBLIC_EVENTS = ("level_cleared", "checkpoint")
KILL_XP = 10


class CharchainError(Exception):
    pass


class CharchainLocked(CharchainError):
    """Office is locked; the confirm/unlock gate has not been passed."""


class CharchainExists(CharchainError):
    """A character genesis already exists for this instance (one per instance)."""


class CharchainNoCharacter(CharchainError):
    """No character has been created yet."""


class CharchainEmitFailed(CharchainError):
    """The signed Logbook emit did not persist."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _birth_canon(name: str, char_hex: str, device_hex: str, created: str) -> bytes:
    """Canonical bytes the birth key signs. JCS-canonical, same scheme the
    Logbook uses for its own envelope signatures."""
    from app import canonical
    return canonical.canonicalize({
        "t": "genesis_birth",
        "char": char_hex,
        "device": device_hex,
        "name": name,
        "created": created,
    })


# ----------------------------------------------------------------------------
# Derived state (PUBLIC ONLY)
# ----------------------------------------------------------------------------
@dataclass
class CharacterState:
    exists: bool = False
    char_pubkey: str = ""
    name: str = ""
    device: str = ""
    created: str = ""
    level: int = 1
    xp: int = 0
    gear: list[str] = field(default_factory=list)
    inventory: list[dict[str, Any]] = field(default_factory=list)  # every item you own
    equipment: dict[str, dict[str, Any]] = field(default_factory=dict)  # slot -> equipped item (from signed equip events)
    stats: dict[str, int] = field(default_factory=dict)  # derived: base(level) + equipped gear
    glimmer: int = 0         # salvage resource (gameplay only; never money/transferable)
    power: int = 0           # total equipped stat points
    active_quests: list[str] = field(default_factory=list)
    completed_quests: list[str] = field(default_factory=list)
    active_quest_progress: dict[str, int] = field(default_factory=dict)  # quest -> waves cleared since accept (on-chain)
    quest_accept_eid: dict[str, int] = field(default_factory=dict)  # quest -> logbook eid of its signed accept
    pois: list[str] = field(default_factory=list)  # anomalies the wanderer has found (signed)
    ending: str = ""  # first completed ending quest seals the story (signed, immutable)
    unlocked_achievements: list[str] = field(default_factory=list)
    events: int = 0          # total charchain events folded
    progress: int = 0        # progression (non-genesis) events
    genesis_eid: int | None = None

    def public(self) -> dict[str, Any]:
        from app import lastlight_content as content
        return {
            "exists": self.exists,
            "char_pubkey": self.char_pubkey,
            "char_short": (self.char_pubkey[:8] + ".." + self.char_pubkey[-8:]) if self.char_pubkey else "",
            "name": self.name,
            "pois": list(self.pois),
            "ending": self.ending,
            "ending_title": (content.ENDINGS.get(self.ending, {}).get("title", "")
                             if self.ending else ""),
            "ending_line": (content.ENDINGS.get(self.ending, {}).get("line", "")
                            if self.ending else ""),
            "buffs": content.buffs_for(self.equipment),
            "device_short": (self.device[:8] + ".." + self.device[-8:]) if self.device else "",
            "created": self.created,
            "level": self.level,
            "level_cap": content.LEVEL_CAP,
            "xp": self.xp,
            "level_progress": content.level_progress(self.xp),
            "gear": list(self.gear),
            "inventory": list(self.inventory),
            "equipment": dict(self.equipment),
            "stats": dict(self.stats),
            "glimmer": self.glimmer,
            "power": self.power,
            "stat_keys": list(content.STAT_KEYS),
            "stat_labels": dict(content.STAT_LABELS),
            "slots": list(content.SLOTS),
            "active_quests": list(self.active_quests),
            "completed_quests": list(self.completed_quests),
            "active_quest_progress": dict(self.active_quest_progress),
            "unlocked_achievements": list(self.unlocked_achievements),
            "events": self.events,
            "progress": self.progress,
        }


def _load_rows(conn) -> list[dict[str, Any]]:
    """All charchain events, oldest first."""
    from app import logbook
    rows = logbook.list_events(conn, kind=KIND, limit=100000)
    # list_events returns newest-first (ORDER BY id DESC); fold oldest-first.
    rows.sort(key=lambda r: r["id"])
    return rows


def _as_int(v: Any, default: int) -> int:
    try:
        return int(v)
    except Exception:
        return default


def _resolve_item(g: dict) -> dict | None:
    """Build a full item instance (slot/rarity/ilvl/stats) from an event's
    gear payload, filling stats/fields from the authoritative catalog by name
    so items acquired before stats existed still resolve."""
    from app import lastlight_content as content
    name = str(g.get("item", "")).strip()[:40]
    if not name or name == "?":
        return None
    d = content.item_def(name) or {}
    return {
        "item": name,
        "slot": str(g.get("slot") or d.get("slot", "")),
        "rarity": str(g.get("rarity") or d.get("rarity", "common")),
        "ilvl": _as_int(g.get("ilvl", d.get("ilvl", 0)), 0),
        "stats": dict(g.get("stats") or d.get("stats", {})),
    }


def _grant_gear(st: "CharacterState", g: dict, uid: str = "") -> None:
    """Add an item to the inventory (the bag). Equipping is a separate, signed
    player choice -- items are NOT auto-equipped (WoW-style). uid is a stable
    per-instance id (from the granting event) so a specific item can be
    equipped or salvaged even when names collide."""
    it = _resolve_item(g)
    if it is None:
        return
    it["uid"] = uid
    st.inventory.append(it)
    if it["item"] not in st.gear:
        st.gear.append(it["item"])


def _fold(rows: list[dict[str, Any]], member: str = "") -> CharacterState:
    st = CharacterState()
    member = str(member or "")
    genesis = None
    for r in rows:
        try:
            p = json.loads(r["payload_json"])
        except Exception:
            continue
        if p.get("t") == "genesis" and genesis is None \
                and str(p.get("member", "")) == member:
            genesis = (r, p)
            break
    if genesis is None:
        return st  # exists=False

    grow, gpay = genesis
    st.exists = True
    st.char_pubkey = str(gpay.get("char", ""))
    st.name = str(gpay.get("name", ""))
    st.device = str(gpay.get("device", grow.get("signer", "")))
    st.created = str(gpay.get("created", grow.get("ts", "")))
    st.genesis_eid = grow["id"]
    st.events = 1

    # On-chain objective tracking: signed wave-clears (level_cleared) that land
    # AFTER a quest's quest_started event count toward that quest's objective.
    kill_ids: list[int] = []
    accepted_ids: dict[str, int] = {}

    for r in rows:
        if r["id"] == grow["id"]:
            continue
        try:
            p = json.loads(r["payload_json"])
        except Exception:
            continue
        if p.get("t") != "progress":
            continue
        if p.get("char") != st.char_pubkey:
            continue  # belongs to a different character
        st.events += 1
        st.progress += 1
        ev = p.get("ev")
        data = p.get("data") or {}
        if ev == "level_cleared":
            st.xp += _as_int(data.get("xp", 10), 10)
            kill_ids.append(r["id"])
        elif ev == "gear_acquired":
            _grant_gear(st, data, str(r["id"]))
        elif ev == "quest_started":
            q = str(data.get("quest", ""))
            if q and q not in st.completed_quests and q not in st.active_quests:
                st.active_quests.append(q)
                accepted_ids[q] = r["id"]
        elif ev == "poi_discovered":
            pid = str(data.get("poi", ""))
            if pid and pid not in st.pois:
                st.pois.append(pid)
        elif ev == "quest_completed":
            q = str(data.get("quest", ""))
            if q and q not in st.completed_quests:
                st.completed_quests.append(q)
                try:
                    from app import lastlight_content as _c
                    if q in _c.ENDING_QUESTS and not st.ending:
                        st.ending = q
                except Exception:
                    pass
                if q in st.active_quests:
                    st.active_quests.remove(q)
                reward = data.get("reward") or {}
                st.xp += _as_int(reward.get("xp", 0), 0)
                for idx, g in enumerate(reward.get("gear") or []):
                    _grant_gear(st, g, str(r["id"]) + ":" + str(idx))
        elif ev == "achievement_unlocked":
            a = str(data.get("ach", ""))
            if a and a not in st.unlocked_achievements:
                st.unlocked_achievements.append(a)
                reward = data.get("reward") or {}
                st.xp += _as_int(reward.get("xp", 0), 0)
                for idx, g in enumerate(reward.get("gear") or []):
                    _grant_gear(st, g, str(r["id"]) + ":" + str(idx))
        elif ev == "item_reforged":
            from app import lastlight_content as _c
            st.glimmer -= _as_int(data.get("cost", _c.REFORGE_COST), _c.REFORGE_COST)
            _grant_gear(st, data.get("item") or {}, str(r["id"]) + ":rf")
        elif ev == "item_salvaged":
            from app import lastlight_content as _c
            uid = str(data.get("uid", ""))
            idx = next((i for i, it in enumerate(st.inventory) if it.get("uid") == uid), -1)
            if idx >= 0:
                removed = st.inventory.pop(idx)
                st.glimmer += _c.salvage_value(removed.get("rarity", "common"))
                # if it was equipped, take it off
                for slot, eq in list(st.equipment.items()):
                    if eq.get("uid") == uid:
                        del st.equipment[slot]
        elif ev == "gear_equipped":
            name = str(data.get("item", ""))
            slot = str(data.get("slot", ""))
            uid = str(data.get("uid", ""))
            # equip only an item you actually own whose slot matches
            inv_item = None
            for it in st.inventory:
                if uid and it.get("uid") == uid and it.get("slot") == slot:
                    inv_item = it
                    break
            if inv_item is None:
                for it in st.inventory:
                    if it["item"] == name and it.get("slot") == slot:
                        inv_item = it
                        break
            if inv_item is not None:
                st.equipment[slot] = dict(inv_item)
        elif ev == "gear_unequipped":
            slot = str(data.get("slot", ""))
            if slot in st.equipment:
                del st.equipment[slot]
        elif ev == "checkpoint":
            pass  # signed marker; no state change
        # unknown ev types: counted on-chain, no fold mutation (A2-safe)

    # Objective progress per active quest = signed wave-clears since accept.
    for q in st.active_quests:
        a_id = accepted_ids.get(q, 0)
        st.active_quest_progress[q] = sum(1 for k in kill_ids if k > a_id)
    st.quest_accept_eid = dict(accepted_ids)

    # Level derives from total XP. Re-folding old events under a new curve
    # never rewrites the chain -- that is the forward-migration property (A2).
    from app import lastlight_content as content
    st.level = content.xp_to_level(st.xp)

    # Derived stats = base(level) + sum of equipped gear stats.
    stats = content.base_stats(st.level)
    for slot, it in st.equipment.items():
        for k, v in (it.get("stats") or {}).items():
            stats[k] = stats.get(k, 0) + _as_int(v, 0)
    st.stats = stats
    # Power = total stat points from equipped gear (a single progression number).
    st.power = sum(
        _as_int(v, 0)
        for it in st.equipment.values()
        for v in (it.get("stats") or {}).values()
    )
    return st


def reconstruct(member: str | None = None) -> CharacterState:
    """Fold current character state out of the Logbook. Read-only; works
    whether the office is locked or unlocked (it is a DB read, no signing).
    member: "" = operator, a Legacy member pubkey = that kin's character,
    None = whoever kin_session says is playing (v6c)."""
    if member is None:
        from app import kin_session
        member = kin_session.active()
    from app import db
    with db.connect() as conn:
        rows = _load_rows(conn)
    return _fold(rows, member=str(member or ""))


# ----------------------------------------------------------------------------
# Mutations -- ALL require the confirm gate (unlocked session signer)
# ----------------------------------------------------------------------------
def _require_unlocked():
    from app import ops_chain
    if not ops_chain.is_unlocked():
        raise CharchainLocked("office is locked; unlock to sign character events")
    signer = ops_chain._get_session_signer()
    if signer is None:
        raise CharchainLocked("no session signer")
    return signer


def create_character(name: str, member: str | None = None) -> CharacterState:
    """Mint ONE Ed25519-bound character PER MEMBER (v6c) and write its
    signed genesis to the Logbook under the confirm gate."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from app import ops_chain

    signer = _require_unlocked()
    device_hex = signer.pubkey_hex

    name = (name or "").strip()[:32] or "Wanderer"

    from app import kin_session
    if member is None:
        member = kin_session.active()
    member = str(member or "")
    if not kin_session.is_valid(member):
        raise CharchainError("unknown member; forge kin in Legacy first")
    if reconstruct(member).exists:
        raise CharchainExists("a character already exists for "
                              + kin_session.display_name(member))

    birth_priv = Ed25519PrivateKey.generate()
    char_hex = birth_priv.public_key().public_bytes(
        encoding=Encoding.Raw, format=PublicFormat.Raw
    ).hex()
    created = _now_iso()
    birth_sig = birth_priv.sign(
        _birth_canon(name, char_hex, device_hex, created)
    ).hex()
    # Birth key has done its one job (self-certified genesis). Discard it.
    del birth_priv

    payload = {
        "t": "genesis",
        "char": char_hex,
        "name": name,
        "device": device_hex,
        "created": created,
        "birth_sig": birth_sig,
        "drop": 1,
    }
    if member:
        payload["member"] = member
    eid = ops_chain.emit(KIND, payload)
    if eid is None:
        raise CharchainEmitFailed("genesis did not persist (locked or db error)")
    return reconstruct(member)


def record_progress(ev: str, data: dict[str, Any] | None = None) -> CharacterState:
    """Append a signed progression event referencing the character's public
    identity. Requires the confirm gate."""
    from app import ops_chain

    _require_unlocked()
    if ev not in PUBLIC_EVENTS:
        # reward-bearing events go through authoritative endpoints, not here
        raise CharchainError(f"event not available on this path: {ev}")

    st = reconstruct()
    if not st.exists:
        raise CharchainNoCharacter("create a character before recording progress")

    # Clamp: kill-XP is server-fixed; the client cannot mint XP.
    out_data: dict[str, Any] = {}
    if ev == "level_cleared":
        out_data = {"xp": KILL_XP}

    payload = {
        "t": "progress",
        "char": st.char_pubkey,
        "ev": ev,
        "data": out_data,
        "seq": st.progress + 1,
    }
    eid = ops_chain.emit(KIND, payload)
    if eid is None:
        raise CharchainEmitFailed("progress did not persist (locked or db error)")
    return reconstruct()


def grant_cache() -> CharacterState:
    """Grant a random cache item (server-authoritative) -> signed
    gear_acquired event. The client cannot choose the item. Confirm-gated."""
    import random
    from app import ops_chain, lastlight_content as content
    _require_unlocked()
    st = reconstruct()
    if not st.exists:
        raise CharchainNoCharacter("create a character first")
    g = dict(random.choice(content.CACHE_GEAR))
    payload = {"t": "progress", "char": st.char_pubkey, "ev": "gear_acquired",
               "data": g, "seq": st.progress + 1}
    if ops_chain.emit(KIND, payload) is None:
        raise CharchainEmitFailed("cache grant did not persist")
    return reconstruct()


def clear_wave() -> tuple[CharacterState, dict | None]:
    """Clear a wave: emit a signed level_cleared (kill XP + objective progress),
    then server-roll a loot drop. If it hits, a signed gear_acquired is emitted
    with a server-CHOSEN item -- the client cannot pick its own loot.
    Returns (state, drop_or_None). Confirm-gated."""
    from app import ops_chain, lastlight_content as content
    _require_unlocked()
    st = reconstruct()
    if not st.exists:
        raise CharchainNoCharacter("create a character first")
    kill = {"t": "progress", "char": st.char_pubkey, "ev": "level_cleared",
            "data": {"xp": KILL_XP}, "seq": st.progress + 1}
    if ops_chain.emit(KIND, kill) is None:
        raise CharchainEmitFailed("wave clear did not persist")
    drop = content.roll_drop()
    if drop is not None:
        st = reconstruct()
        g = {"t": "progress", "char": st.char_pubkey, "ev": "gear_acquired",
             "data": drop, "seq": st.progress + 1}
        if ops_chain.emit(KIND, g) is None:
            drop = None
    return reconstruct(), drop


def equip_item(item_name: str, slot: str, uid: str = "") -> CharacterState:
    """Equip an owned item into its slot -> signed gear_equipped event.
    Targets a specific instance by uid when given. Confirm-gated."""
    from app import ops_chain, lastlight_content as content
    _require_unlocked()
    item_name = str(item_name or "").strip()
    slot = str(slot or "").strip()
    uid = str(uid or "").strip()
    if slot not in content.SLOTS:
        raise CharchainError(f"unknown slot: {slot}")
    st = reconstruct()
    if not st.exists:
        raise CharchainNoCharacter("create a character first")
    owned = None
    for it in st.inventory:
        if uid and it.get("uid") == uid and it.get("slot") == slot:
            owned = it
            break
    if owned is None and not uid:
        for it in st.inventory:
            if it["item"] == item_name and it.get("slot") == slot:
                owned = it
                break
    if owned is None:
        raise CharchainError("you do not own that item for that slot")
    payload = {"t": "progress", "char": st.char_pubkey, "ev": "gear_equipped",
               "data": {"item": owned["item"], "slot": slot, "uid": owned.get("uid", "")},
               "seq": st.progress + 1}
    if ops_chain.emit(KIND, payload) is None:
        raise CharchainEmitFailed("equip did not persist")
    return reconstruct()


def unequip_item(slot: str) -> CharacterState:
    """Unequip whatever is in a slot -> signed gear_unequipped event."""
    from app import ops_chain, lastlight_content as content
    _require_unlocked()
    slot = str(slot or "").strip()
    if slot not in content.SLOTS:
        raise CharchainError(f"unknown slot: {slot}")
    st = reconstruct()
    if not st.exists:
        raise CharchainNoCharacter("create a character first")
    if slot not in st.equipment:
        raise CharchainError("nothing equipped in that slot")
    payload = {"t": "progress", "char": st.char_pubkey, "ev": "gear_unequipped",
               "data": {"slot": slot}, "seq": st.progress + 1}
    if ops_chain.emit(KIND, payload) is None:
        raise CharchainEmitFailed("unequip did not persist")
    return reconstruct()


def salvage_item(uid: str) -> CharacterState:
    """Salvage an owned item into Glimmer -> signed item_salvaged event.
    Glimmer is a gameplay resource only (never money/transferable). Confirm-gated."""
    from app import ops_chain, lastlight_content as content
    _require_unlocked()
    uid = str(uid or "").strip()
    st = reconstruct()
    if not st.exists:
        raise CharchainNoCharacter("create a character first")
    target = next((it for it in st.inventory if it.get("uid") == uid), None)
    if target is None:
        raise CharchainError("no such item to salvage")
    payload = {"t": "progress", "char": st.char_pubkey, "ev": "item_salvaged",
               "data": {"uid": uid, "item": target["item"],
                        "rarity": target.get("rarity", "common"),
                        "value": content.salvage_value(target.get("rarity", "common"))},
               "seq": st.progress + 1}
    if ops_chain.emit(KIND, payload) is None:
        raise CharchainEmitFailed("salvage did not persist")
    return reconstruct()


def reforge() -> tuple[CharacterState, dict | None]:
    """Spend Glimmer to reforge a guaranteed drop -> signed item_reforged event.
    The item is server-rolled. Returns (state, item). Confirm-gated."""
    from app import ops_chain, lastlight_content as content
    _require_unlocked()
    st = reconstruct()
    if not st.exists:
        raise CharchainNoCharacter("create a character first")
    cost = content.REFORGE_COST
    if st.glimmer < cost:
        raise CharchainError(f"not enough Glimmer ({st.glimmer}/{cost})")
    item = content.roll_guaranteed()
    if item is None:
        raise CharchainError("reforge failed to roll")
    payload = {"t": "progress", "char": st.char_pubkey, "ev": "item_reforged",
               "data": {"cost": cost, "item": item}, "seq": st.progress + 1}
    if ops_chain.emit(KIND, payload) is None:
        raise CharchainEmitFailed("reforge did not persist")
    return reconstruct(), item


# ----------------------------------------------------------------------------
# Quests + chronicle (content rides the same signed, append-only chain)
# ----------------------------------------------------------------------------
def _signal_count(kind: str, since_eid: int) -> int:
    """Signed events of KIND newer than a chain point -- the proof a
    platform-linked quest asks for. Reads only; the logbook is the witness."""
    try:
        from app import db
        with db.connect() as conn:
            r = conn.execute(
                "SELECT COUNT(*) FROM logbook.logbook_events WHERE kind=? AND id>?",
                (kind, int(since_eid or 0))).fetchone()
        return int(r[0] or 0)
    except Exception:
        return 0


def quest_log() -> dict[str, Any]:
    """Read-only quest board for the current character: each quest tagged
    locked / available / active / completed, with lore + reward preview."""
    from app import lastlight_content as content
    st = reconstruct()
    completed = set(st.completed_quests)
    active = set(st.active_quests)
    out = []
    found = set(st.pois)
    for q in content.all_quests():
        if q.get("hidden") and q.get("poi") not in found \
                and q["id"] not in completed and q["id"] not in active:
            continue   # the shore has not shown this yet
        prereq = q.get("prereq")
        if q["id"] in completed:
            status = "completed"
        elif q["id"] in active:
            status = "active"
        elif prereq and prereq not in completed:
            status = "locked"
        else:
            status = "available"
        z = content.zone(q.get("zone", ""))
        obj = q.get("objective", {}) or {}
        need = int(obj.get("count", 0))
        if obj.get("type") == "platform_signal" and q["id"] in active:
            prog = min(need, _signal_count(str(obj.get("kind", "")),
                                           st.quest_accept_eid.get(q["id"], 0)))
        else:
            prog = int(st.active_quest_progress.get(q["id"], 0)) if q["id"] in active else (need if q["id"] in completed else 0)
        out.append({
            "id": q["id"], "name": q["name"], "giver": q.get("giver", ""),
            "zone": z["name"], "lore": q.get("lore", ""),
            "objective": q.get("objective", {}), "reward": q.get("reward", {}),
            "progress": prog, "need": need,
            "prereq": prereq, "status": status,
        })
    return {
        "exists": st.exists,
        "zone": content.zone("lastlight_shore"),
        "quests": out,
        "active": list(st.active_quests),
        "completed": list(st.completed_quests),
    }


def accept_quest(quest_id: str) -> CharacterState:
    """Accept a quest -> signed quest_started event. Confirm-gated."""
    from app import ops_chain, lastlight_content as content
    _require_unlocked()
    q = content.quest_by_id(quest_id)
    if q is None:
        raise CharchainError(f"unknown quest: {quest_id}")
    st = reconstruct()
    if not st.exists:
        raise CharchainNoCharacter("create a character first")
    if quest_id in st.completed_quests:
        raise CharchainError("quest already completed")
    if quest_id in st.active_quests:
        raise CharchainError("quest already active")
    if q.get("hidden") and q.get("poi") not in set(st.pois):
        raise CharchainError("the shore has not shown you this yet")
    if quest_id in getattr(content, "ENDING_QUESTS", ()) and st.ending:
        raise CharchainError("the shore has already answered -- your ending is sealed")
    prereq = q.get("prereq")
    if prereq and prereq not in st.completed_quests:
        raise CharchainError("prerequisite not met")
    payload = {"t": "progress", "char": st.char_pubkey, "ev": "quest_started",
               "data": {"quest": quest_id}, "seq": st.progress + 1}
    if ops_chain.emit(KIND, payload) is None:
        raise CharchainEmitFailed("quest_started did not persist")
    return reconstruct()


def complete_quest(quest_id: str) -> CharacterState:
    """Turn in a quest -> signed quest_completed event. The REWARD is read
    from server-authoritative content and stamped onto the chain here; the
    client never supplies it (no forged gear or XP). Confirm-gated."""
    from app import ops_chain, lastlight_content as content
    _require_unlocked()
    q = content.quest_by_id(quest_id)
    if q is None:
        raise CharchainError(f"unknown quest: {quest_id}")
    st = reconstruct()
    if not st.exists:
        raise CharchainNoCharacter("create a character first")
    if quest_id in st.completed_quests:
        raise CharchainError("quest already completed")
    if quest_id not in st.active_quests:
        raise CharchainError("quest not active")
    # Objective must be met by SIGNED proof: wave-clears for hunt quests,
    # or real platform signals (mesh, terminal, portal...) recorded on the
    # logbook after this quest was accepted. The client cannot turn in early
    # and cannot fake usage -- the witness is the chain itself.
    obj = q.get("objective", {}) or {}
    need = int(obj.get("count", 0))
    if obj.get("type") == "platform_signal":
        have = _signal_count(str(obj.get("kind", "")),
                             st.quest_accept_eid.get(quest_id, 0))
        if have < need:
            phrase = obj.get("phrase", "the signal")
            raise CharchainError(
                f"the shore has not heard it yet ({have}/{need} -- {phrase})")
    else:
        have = int(st.active_quest_progress.get(quest_id, 0))
        if have < need:
            raise CharchainError(f"objective not met ({have}/{need} waves cleared)")
    reward = q.get("reward", {})  # AUTHORITATIVE: from content, never the client
    payload = {"t": "progress", "char": st.char_pubkey, "ev": "quest_completed",
               "data": {"quest": quest_id, "reward": reward,
                        "objective": q.get("objective", {})},
               "seq": st.progress + 1}
    if ops_chain.emit(KIND, payload) is None:
        raise CharchainEmitFailed("quest_completed did not persist")
    return reconstruct()


def discover_poi(poi_id: str) -> CharacterState:
    """The wanderer stumbles on an anomaly -> signed poi_discovered event,
    which wakes its hidden quest. Idempotent; server-validated id.
    Confirm-gated like every consequence."""
    from app import ops_chain, lastlight_content as content
    _require_unlocked()
    p = content.poi_by_id(poi_id)
    if p is None:
        raise CharchainError(f"no such anomaly: {poi_id}")
    st = reconstruct()
    if not st.exists:
        raise CharchainNoCharacter("create a character first")
    if poi_id in st.pois:
        return st
    payload = {"t": "progress", "char": st.char_pubkey, "ev": "poi_discovered",
               "data": {"poi": poi_id}, "seq": st.progress + 1}
    if ops_chain.emit(KIND, payload) is None:
        raise CharchainEmitFailed("discovery did not persist")
    return reconstruct()


def achievements_log() -> dict[str, Any]:
    """Read-only achievement board: each achievement with live progress from
    its real signal, plus whether it is unlocked on this character's chain."""
    from app import lastlight_achievements as ach_mod
    st = reconstruct()
    unlocked = set(st.unlocked_achievements)
    out = []
    for a in ach_mod.all_achievements():
        ev = ach_mod.evaluate(a)
        if a["id"] in unlocked:
            status = "unlocked"
        elif ev["pending"]:
            status = "pending"
        elif ev["met"]:
            status = "ready"
        else:
            status = "in_progress"
        out.append({
            "id": a["id"], "name": a["name"], "lore": a.get("lore", ""),
            "how": a.get("how", ""), "reward": a.get("reward", {}),
            "current": ev["current"], "threshold": ev["threshold"],
            "met": ev["met"], "pending": ev["pending"], "status": status,
        })
    return {"exists": st.exists, "achievements": out,
            "unlocked": list(st.unlocked_achievements)}


def claim_achievement(ach_id: str) -> CharacterState:
    """Claim an earned achievement -> signed achievement_unlocked event. The
    reward is read from server-authoritative content, and the signal is
    re-evaluated against the live source HERE -- the client cannot claim an
    achievement it has not actually earned. Confirm-gated."""
    from app import ops_chain, lastlight_achievements as ach_mod
    _require_unlocked()
    a = ach_mod.by_id(ach_id)
    if a is None:
        raise CharchainError(f"unknown achievement: {ach_id}")
    st = reconstruct()
    if not st.exists:
        raise CharchainNoCharacter("create a character first")
    if ach_id in st.unlocked_achievements:
        raise CharchainError("achievement already unlocked")
    ev = ach_mod.evaluate(a)
    if ev["pending"]:
        raise CharchainError("achievement signal not yet available")
    if not ev["met"]:
        raise CharchainError(
            f"not yet earned ({ev['current']}/{ev['threshold']})")
    reward = a.get("reward", {})  # AUTHORITATIVE
    payload = {"t": "progress", "char": st.char_pubkey, "ev": "achievement_unlocked",
               "data": {"ach": ach_id, "reward": reward,
                        "proof": {"signal": a.get("signal"),
                                  "current": ev["current"],
                                  "threshold": ev["threshold"]}},
               "seq": st.progress + 1}
    if ops_chain.emit(KIND, payload) is None:
        raise CharchainEmitFailed("achievement_unlocked did not persist")
    return reconstruct()


def _summarize(p: dict) -> str:
    from app import lastlight_content as content
    from app import lastlight_achievements as ach_mod
    t = p.get("t")
    if t == "genesis":
        return "GENESIS -- character " + str(p.get("name", "?")) + " bound to this instance"
    if t == "progress":
        ev = p.get("ev"); data = p.get("data") or {}
        if ev == "level_cleared":
            return "cleared a level (+" + str(data.get("xp", 10)) + " xp)"
        if ev == "gear_acquired":
            return "acquired " + str(data.get("item", "gear"))
        if ev == "gear_equipped":
            return "equipped " + str(data.get("item", "gear")) + " (" + str(data.get("slot", "")) + ")"
        if ev == "gear_unequipped":
            return "unequipped " + str(data.get("slot", "")) + " slot"
        if ev == "item_salvaged":
            return "salvaged " + str(data.get("item", "an item")) + " (+" + str(data.get("value", 0)) + " glimmer)"
        if ev == "item_reforged":
            it = data.get("item") or {}
            return "reforged -> " + str(it.get("item", "an item")) + " (-" + str(data.get("cost", 0)) + " glimmer)"
        if ev == "quest_started":
            q = content.quest_by_id(data.get("quest", ""))
            return "accepted quest: " + (q["name"] if q else str(data.get("quest", "?")))
        if ev == "quest_completed":
            q = content.quest_by_id(data.get("quest", ""))
            r = data.get("reward", {})
            return ("completed quest: " + (q["name"] if q else str(data.get("quest", "?")))
                    + " (+" + str(r.get("xp", 0)) + " xp)")
        if ev == "checkpoint":
            return "checkpoint"
        if ev == "achievement_unlocked":
            a = ach_mod.by_id(data.get("ach", ""))
            return "ACHIEVEMENT: " + (a["name"] if a else str(data.get("ach", "?")))
        return "progress: " + str(ev)
    return "event: " + str(t)


def chronicle(limit: int = 200) -> dict[str, Any]:
    """The signed character history (the Logbook shelf for this character):
    every charchain event decoded into a readable line, with chain
    verification status. Read-only."""
    from app import db, logbook
    st = reconstruct()
    with db.connect() as conn:
        rows = _load_rows(conn)
        if st.exists:
            chain_ok, bad_id, reason = logbook.verify_chain(
                conn, signer_pubkey_hex=st.device, from_id=st.genesis_eid)
        else:
            chain_ok, bad_id, reason = (True, None, "")
    entries = []
    for r in rows:
        try:
            p = json.loads(r["payload_json"])
        except Exception:
            p = {}
        if st.exists and p.get("t") in ("progress", "genesis") \
                and p.get("char") != st.char_pubkey:
            continue
        entries.append({
            "id": r["id"], "ts": r["ts"], "summary": _summarize(p),
            "signer_short": (r["signer"][:8] + ".." + r["signer"][-6:]) if r.get("signer") else "",
            "verified": bool(chain_ok) and (bad_id is None or r["id"] < bad_id),
        })
    entries = entries[-int(limit):]
    return {
        "exists": st.exists, "chain_ok": bool(chain_ok),
        "first_bad_event_id": bad_id, "reason": reason, "entries": entries,
    }


# ----------------------------------------------------------------------------
# Verification -- gate A3 (tamper-evident, not tamper-proof)
# ----------------------------------------------------------------------------
def verify() -> dict[str, Any]:
    """Verify the character chain: the Logbook's own signature/prev-hash
    chain over the device signer, plus the genesis birth certificate.

    Returns a public report. ok == (chain intact) AND (birth cert valid)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.exceptions import InvalidSignature
    from app import db, logbook

    st = reconstruct()
    if not st.exists:
        return {"ok": False, "exists": False, "reason": "no character"}

    with db.connect() as conn:
        chain_ok, bad_id, reason = logbook.verify_chain(
            conn, signer_pubkey_hex=st.device, from_id=st.genesis_eid
        )
        # Pull genesis payload back for the birth_sig check.
        rows = _load_rows(conn)

    birth_ok = False
    birth_reason = "genesis not found"
    for r in rows:
        try:
            p = json.loads(r["payload_json"])
        except Exception:
            continue
        if p.get("t") == "genesis" and p.get("char") == st.char_pubkey:
            try:
                pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(p["char"]))
                pub.verify(
                    bytes.fromhex(p["birth_sig"]),
                    _birth_canon(p["name"], p["char"], p.get("device", st.device),
                                 p["created"]),
                )
                birth_ok = True
                birth_reason = ""
            except (InvalidSignature, KeyError, ValueError) as exc:
                birth_ok = False
                birth_reason = f"birth cert invalid: {exc}"
            break

    return {
        "ok": bool(chain_ok and birth_ok),
        "exists": True,
        "chain_ok": bool(chain_ok),
        "birth_ok": bool(birth_ok),
        "first_bad_event_id": bad_id,
        "reason": (reason or birth_reason) if not (chain_ok and birth_ok) else "",
    }


def status() -> dict[str, Any]:
    """Full public snapshot for the room: folded state + verification.
    PUBLIC ONLY (SAF3/A7)."""
    from app import ops_chain, kin_session
    st = reconstruct()
    out = st.public()
    out["unlocked"] = ops_chain.is_unlocked()
    _m = kin_session.active()
    out["member"] = _m
    out["member_name"] = kin_session.display_name(_m)
    if st.exists:
        out["verify"] = verify()
    else:
        out["verify"] = {"ok": False, "exists": False, "reason": "no character"}
    return out


def journey() -> dict[str, Any]:
    """Journey read-model: the first three beats of the shore with derived
    status (cleared / current / locked), objective progress, and per-stage
    palette. PUBLIC ONLY -- derived from quest completion, no new events."""
    from app import lastlight_content as content
    st = reconstruct()
    return content.journey_view(st.completed_quests, st.active_quest_progress)

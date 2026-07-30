#!/usr/bin/env python3
"""
HOME — key rotation CLI.

Triggers for rotation (per Overwatch patch 2026-05-21 §4):
  - Operator-initiated (suspected compromise, periodic discipline)
  - Failed PIN attempts exceed threshold (forced rotation in recovery)
  - Master mnemonic re-provisioning

Flow:
  1. Operator runs this script (paper master in hand)
  2. Script prompts for master mnemonic (typed from paper)
  3. Derives NEW device sub-key at incremented BIP32 index
  4. Prompts for new PIN (or keeps existing)
  5. New sub-key encrypted at rest with PIN-derived key
  6. OLD sub-key file moved to data/key-archive/ for forensic preservation
  7. `key-rotation/v1` event signed with the OLD key (last event by old identity)
  8. `device/v1` event signed with the NEW key (new identity declared)
  9. All future events use the new key

Usage:
  python scripts/rotate_keys.py [--new-device-index N]

If --new-device-index is omitted, the script picks the next free index.
"""
from __future__ import annotations

import argparse
import getpass
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


def _read_pin_with_confirm(prompt: str) -> str:
    while True:
        p1 = getpass.getpass(prompt)
        if len(p1) < 4:
            print("PIN must be at least 4 characters.")
            continue
        p2 = getpass.getpass("Confirm: ")
        if p1 != p2:
            print("PINs don't match.")
            continue
        return p1


def _read_mnemonic_interactive() -> str:
    """Read the master mnemonic. 24 words on separate lines; ENTER on blank
    line to finish."""
    print()
    print("Type your master mnemonic, one word per line. Press ENTER on a")
    print("blank line to finish. Input is hidden.")
    print()
    words: list[str] = []
    while True:
        w = getpass.getpass(f"  word {len(words) + 1}: ").strip().lower()
        if not w:
            break
        if " " in w:
            # Operator pasted the whole thing on one line
            words.extend(w.split())
            break
        words.append(w)
    return " ".join(words)


def _find_current_signer(conn) -> tuple[str, str] | None:
    """Find the most recently-registered (non-revoked) signer."""
    row = conn.execute(
        "SELECT pubkey_hex, derivation_path, name FROM logbook.logbook_signers "
        "WHERE revoked_ts IS NULL ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    return row[0], row[1] if not hasattr(row, "keys") else (
        row["pubkey_hex"], row["derivation_path"]
    )


def _archive_old_key(base_dir: Path, name: str) -> Path:
    """Move OLD .enc and .salt to data/key-archive/<timestamp>/.
    Returns the archive directory path so the operator knows where to find it."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    archive_dir = base_dir / "key-archive" / f"{stamp}-{name.replace('/', '-')}"
    archive_dir.mkdir(parents=True, exist_ok=True)
    safe_name = name.replace("/", "-")
    for suffix in (".enc", ".salt"):
        src = base_dir / f"{safe_name}{suffix}"
        if src.exists():
            shutil.move(str(src), str(archive_dir / f"{safe_name}{suffix}"))
    return archive_dir


def main() -> None:
    p = argparse.ArgumentParser(description="HOME device key rotation")
    p.add_argument("--new-device-index", type=int, default=None,
                   help="BIP32 device index for new key (default: auto-pick)")
    p.add_argument("--keep-pin", action="store_true",
                   help="Reuse existing PIN instead of prompting for a new one")
    args = p.parse_args()

    print("=" * 70)
    print("HOME — DEVICE KEY ROTATION")
    print("=" * 70)
    print()
    print("This rotates your device sub-key. The OLD key remains in the")
    print("Logbook chain history (its events stay verifiable forever), but")
    print("from this moment forward, only the NEW key signs.")
    print()
    print("You will need:")
    print("  - Your master BIP39 mnemonic (24 words on paper)")
    print("  - Your current Home PIN (to sign the rotation event with old key)")
    print("  - A new PIN (or --keep-pin to reuse current)")
    print()
    confirm = input("Type 'rotate' to continue, anything else to abort: ").strip().lower()
    if confirm != "rotate":
        print("Aborted.")
        sys.exit(1)

    from app import db, keys as keys_mod, logbook as logbook_mod
    from app import keystore as keystore_mod
    db.init_db()

    # === Step 1: Unlock OLD key with current PIN, find current signer ===
    print()
    print("Step 1: Unlock current device key")
    print("-" * 70)
    current_pin = getpass.getpass("Current Home PIN: ")
    try:
        old_priv_bytes = keys_mod.load_device_private_key(
            home_pin=current_pin, device_index=0,
        )
    except Exception as exc:
        # Try other device indices if 0 doesn't exist
        ks = keystore_mod.get_keystore()
        existing = ks.list_keys()
        print(f"  Could not load device/0/0/v1: {exc}")
        print(f"  Available encrypted keys: {existing}")
        sys.exit(2)

    with db.connect() as conn:
        sig_info = _find_current_signer(conn)
    if sig_info is None:
        print("ERROR: no registered signer in logbook.")
        sys.exit(2)
    old_pubkey, old_path = sig_info
    print(f"  Current signer: {old_pubkey[:16]}...")
    print(f"  Path: {old_path}")

    # === Step 2: Type master mnemonic ===
    print()
    print("Step 2: Master mnemonic (from paper)")
    print("-" * 70)
    mnemonic = _read_mnemonic_interactive()
    word_count = len(mnemonic.split())
    if word_count not in (12, 15, 18, 21, 24):
        print(f"ERROR: invalid word count ({word_count}); expected 12/15/18/21/24.")
        sys.exit(2)

    # === Step 3: Derive NEW key at next BIP32 index ===
    print()
    print("Step 3: Derive new sub-key")
    print("-" * 70)
    # Pick next index by inspecting existing keystore + signer history
    if args.new_device_index is not None:
        new_index = args.new_device_index
    else:
        ks = keystore_mod.get_keystore()
        names = ks.list_keys()
        used_indices = set()
        for n in names:
            try:
                parts = n.split("/")
                if parts[0] == "device":
                    used_indices.add(int(parts[1]))
            except (ValueError, IndexError):
                pass
        new_index = max(used_indices) + 1 if used_indices else 1
    print(f"  New device index: {new_index}")
    print(f"  New path: {keys_mod.derivation_path(new_index)}")

    seed = keys_mod._seed_from_mnemonic(mnemonic)
    new_priv_bytes, new_pub_bytes, new_path = keys_mod._derive_ed25519_from_seed(
        seed, new_index, keys_mod.PURPOSE_SIGNING,
    )

    # === Step 4: New PIN (or reuse) ===
    print()
    print("Step 4: PIN for new key")
    print("-" * 70)
    if args.keep_pin:
        new_pin = current_pin
        print("  Reusing current PIN.")
    else:
        new_pin = _read_pin_with_confirm("New Home PIN: ")

    # === Step 5: Store new key encrypted ===
    ks = keystore_mod.get_keystore()
    new_name = keys_mod.ks_name_for_device(new_index, keys_mod.PURPOSE_SIGNING)
    ks.store(new_name, new_priv_bytes, new_pin)
    print(f"  New key stored at: data/{new_name.replace('/', '-')}.enc")

    # === Step 6: Sign key-rotation/v1 with OLD key (the handoff event) ===
    print()
    print("Step 5: Emit handoff events")
    print("-" * 70)
    old_signer = logbook_mod.Signer.from_private_bytes(
        old_priv_bytes,
        name=f"H2/device-0 (rotating out)",
        derivation_path=old_path,
    )
    new_signer = logbook_mod.Signer.from_private_bytes(
        new_priv_bytes,
        name=f"H2/device-{new_index}",
        derivation_path=new_path,
    )

    with db.connect() as conn:
        # OLD signs the rotation event
        rotation_eid = logbook_mod.emit(
            conn, "key-rotation/v1",
            {
                "old_pubkey": old_pubkey,
                "old_path": old_path,
                "new_pubkey": new_pub_bytes.hex(),
                "new_path": new_path,
                "new_device_index": new_index,
                "reason": "operator-initiated",
            },
            old_signer,
        )
        # Mark the old signer as revoked
        conn.execute(
            "UPDATE logbook.logbook_signers SET revoked_ts = ? "
            "WHERE pubkey_hex = ?",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"),
             old_pubkey),
        )
        # NEW signer registers itself
        logbook_mod.register_signer(conn, new_signer)
        device_eid = logbook_mod.emit(
            conn, "device/v1",
            {"name": new_signer.name, "derivation_path": new_path,
             "pubkey": new_pub_bytes.hex(),
             "supersedes_pubkey": old_pubkey},
            new_signer,
        )
        conn.commit()

    print(f"  key-rotation/v1 (signed by OLD key): event {rotation_eid}")
    print(f"  device/v1       (signed by NEW key): event {device_eid}")

    # === Step 7: Archive OLD key files ===
    print()
    print("Step 6: Archive old key")
    print("-" * 70)
    base_dir = Path("data")
    old_name = keys_mod.ks_name_for_device(0, keys_mod.PURPOSE_SIGNING)
    archive_dir = _archive_old_key(base_dir, old_name)
    print(f"  Old key archived at: {archive_dir}")
    print(f"  After confirming the new chain works, run:")
    print(f"    python scripts/burn_old_keys.py --archive {archive_dir}")
    print(f"  to securely destroy the archived old key.")

    # Wipe memory bindings
    for name in ("seed", "mnemonic", "current_pin", "new_pin",
                 "old_priv_bytes", "new_priv_bytes"):
        if name in dir():
            try:
                exec(f"{name} = b'\\x00' * 32 if isinstance({name}, bytes) else 'X' * len({name})")
            except Exception:
                pass

    print()
    print("=" * 70)
    print("ROTATION COMPLETE")
    print("=" * 70)
    print()
    print("Verify the chain:")
    print("  python scripts/verify_chain.py")
    print()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
HOM3 — set, change or reset a PIN at a terminal.

HOM3 itself does this too: its first page sets the office PIN, and
Settings > OFFICE PIN changes it. This script is for a machine without a
browser, and for a forgotten PIN.

The office PIN (room:office) is the one HOM3 asks for at the door. It also
locks the vault key and a signing key made on HOM3's first page, so --change
locks both again under the new PIN. Each PIN has its own hash and its own
count of wrong tries.

Usage:
  python scripts/setup_pin.py                          # set room:office PIN
  python scripts/setup_pin.py --scope room:office
  python scripts/setup_pin.py --change                 # change existing PIN
  python scripts/setup_pin.py --status                 # show PIN status
  python scripts/setup_pin.py --reset-with-master      # forgot-PIN escape hatch
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


def _read_pin_with_confirm(prompt: str = "New PIN: ") -> str:
    while True:
        p1 = getpass.getpass(prompt)
        if len(p1) < 6:
            print("PIN must be at least 6 characters.")
            continue
        p2 = getpass.getpass("Confirm: ")
        if p1 != p2:
            print("PINs don't match. Try again.")
            continue
        return p1


def cmd_set(scope: str) -> None:
    from app import db, pin as pin_mod
    db.init_db()
    with db.connect() as conn:
        if pin_mod.is_set(conn, scope):
            print(f"PIN for scope '{scope}' is already set. "
                  f"Use --change to update it.")
            sys.exit(1)
        print(f"Setting PIN for scope: {scope}")
        print()
        new_pin = _read_pin_with_confirm()
        pin_mod.set_pin(conn, scope, new_pin)
        conn.commit()
    print(f"✓ PIN set for '{scope}'.")


def cmd_change(scope: str) -> None:
    from app import db, pin as pin_mod
    db.init_db()
    with db.connect() as conn:
        if not pin_mod.is_set(conn, scope):
            print(f"No PIN set for '{scope}'. Run this without --change to set one.")
            sys.exit(1)
    old_pin = getpass.getpass("Current PIN: ")
    new_pin = _read_pin_with_confirm("New PIN: ")
    if scope == "room:office":
        # The office PIN also locks the vault key and the signing key: this is
        # what Settings > OFFICE PIN runs, and it moves those locks with it
        from app import office_pin_change
        try:
            report = office_pin_change.change_office_pin(old_pin, new_pin)
        except office_pin_change.ChangeError as exc:
            print(f"× {exc.message}")
            sys.exit(2)
        except pin_mod.PinError as exc:
            print(f"× {exc}")
            sys.exit(2)
        for lock in report["locks"]:
            print(f"  {lock['what']}: {lock['result']}")
        if report.get("note"):
            print(f"  NOTE: {report['note']}")
        print(f"✓ PIN for '{scope}' changed.")
        return
    with db.connect() as conn:
        try:
            pin_mod.change_pin(conn, scope, old_pin, new_pin)
        except pin_mod.PinIncorrectError as exc:
            print(f"× {exc}")
            sys.exit(2)
        conn.commit()
    print(f"✓ PIN for '{scope}' changed.")


def cmd_status(scope: str | None) -> None:
    from app import db, pin as pin_mod
    db.init_db()
    scopes = [scope] if scope else ["home", "room:office"]
    with db.connect() as conn:
        for s in scopes:
            st = pin_mod.status(conn, s)
            print(f"Scope: {st['scope']}")
            print(f"  Set:                   {st['is_set']}")
            if st["is_set"]:
                print(f"  Created:               {st['created_ts']}")
                print(f"  Last used:             {st['last_used_ts'] or 'never'}")
                print(f"  Consecutive failures:  {st['consecutive_failures']}")
                print(f"  Locked out:            {st['locked_out']}")
                if st["locked_out"]:
                    print(f"  Unlock in:             {st['locked_for_seconds']:.0f}s")
                print(f"  Lockouts in last hour: {st['lockouts_in_window']}")
                if st["alert_required"]:
                    print(f"  ⚠  ALERT THRESHOLD CROSSED")
            print()


def cmd_reset(scope: str) -> None:
    """Forgot-PIN escape hatch. Requires master mnemonic to authorize."""
    from app import db, pin as pin_mod, keys as keys_mod
    db.init_db()
    print("=" * 70)
    print("PIN RESET — requires master mnemonic verification")
    print("=" * 70)
    print()
    print(f"This will reset the '{scope}' PIN without knowing the old one.")
    if scope == "room:office":
        print("What the old PIN locked stays locked by it: the vault's stored")
        print("secrets cannot be opened with a new PIN, and a signing key made on")
        print("HOM3's first page has to be made again from your 24 words with")
        print("setup_keys.py --recover --shamir-mode none.")
    print("You must enter your master BIP39 mnemonic (24 words on paper)")
    print("to authorize this. Type each word on its own line.")
    print()

    words: list[str] = []
    while True:
        w = getpass.getpass(f"  word {len(words) + 1}: ").strip().lower()
        if not w:
            break
        if " " in w:
            words.extend(w.split())
            break
        words.append(w)
    mnemonic = " ".join(words)
    word_count = len(mnemonic.split())
    if word_count not in (12, 15, 18, 21, 24):
        print(f"× Invalid word count ({word_count}); expected 12/15/18/21/24.")
        sys.exit(2)

    # Verify the mnemonic against the registered device pubkey
    try:
        seed = keys_mod._seed_from_mnemonic(mnemonic)
        # Derive device 0 from this mnemonic and compare to registered signer
        _, derived_pub, _ = keys_mod._derive_ed25519_from_seed(
            seed, 0, keys_mod.PURPOSE_SIGNING
        )
    except Exception as exc:
        print(f"× Could not derive key from mnemonic: {exc}")
        sys.exit(2)

    with db.connect() as conn:
        row = conn.execute(
            "SELECT pubkey_hex FROM logbook.logbook_signers "
            "WHERE revoked_ts IS NULL LIMIT 1"
        ).fetchone()
        if row is None or row[0] != derived_pub.hex():
            print("× Mnemonic does NOT match the registered device pubkey.")
            print("  Refusing to reset PIN.")
            sys.exit(2)

        print("✓ Mnemonic verified.")
        print()
        new_pin = _read_pin_with_confirm("New PIN: ")
        pin_mod.reset_pin_from_master(conn, scope, new_pin)
        conn.commit()
    print(f"✓ PIN for '{scope}' reset.")


def _ensure_preconditions() -> None:
    """Verify Python deps + initialize the DB before any operator interaction.

    Idempotent.  Safe to call repeatedly.  Same discipline as setup_keys.py.
    """
    missing: list[str] = []
    for pkg, why in (
        ("cryptography", "AES-GCM primitives"),
        ("argon2", "Argon2id PIN hashing (argon2-cffi)"),
    ):
        try:
            __import__(pkg)
        except ImportError:
            missing.append(f"  - {pkg}  ({why})")
    if missing:
        print()
        print("ERROR: missing Python dependencies.", file=sys.stderr)
        print("\n".join(missing), file=sys.stderr)
        print()
        print("Fix:", file=sys.stderr)
        print("  Windows:       .\\scripts\\bootstrap.ps1", file=sys.stderr)
        print("  macOS, Linux:  ./scripts/bootstrap.sh", file=sys.stderr)
        print("  and run this script with the Python in HOM3's .venv folder", file=sys.stderr)
        print()
        sys.exit(2)

    try:
        from app import db as db_mod
        db_mod.init_db()
    except Exception as exc:
        print(f"ERROR: db.init_db() failed: {exc}", file=sys.stderr)
        sys.exit(2)


def main() -> None:
    p = argparse.ArgumentParser(description="HOM3 PIN setup")
    p.add_argument("--scope", type=str, default="room:office",
                   help="Scope to operate on (default: room:office)")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--change", action="store_true",
                       help="Change an existing PIN")
    group.add_argument("--status", action="store_true",
                       help="Show PIN status (all scopes if --scope omitted)")
    group.add_argument("--reset-with-master", action="store_true",
                       help="Forgot-PIN escape: reset via master mnemonic")
    group.add_argument("--check-only", action="store_true",
                       help="Verify env + DB are ready without setting a PIN")
    args = p.parse_args()

    _ensure_preconditions()

    if args.check_only:
        print("OK  env + DB ready for PIN setup.")
        return

    if args.status:
        cmd_status(args.scope if args.scope != "room:office" or "--scope" in sys.argv else None)
    elif args.change:
        cmd_change(args.scope)
    elif args.reset_with_master:
        cmd_reset(args.scope)
    else:
        cmd_set(args.scope)


if __name__ == "__main__":
    main()

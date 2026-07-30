#!/usr/bin/env python3
"""
HOME — first-install key ceremony CLI.

Run this ONCE on each device being provisioned. Block out ~45 minutes
in a fresh terminal with paper and pen ready.

Per Overwatch patch (2026-05-21): PIN entry is now INSIDE the ceremony.
The device sub-key never exists unencrypted on disk — it goes straight
from in-memory derivation to PIN-encrypted AES-256-GCM blob at
`data/device-key.enc`. No OS vendor dependency.

Usage:
    python scripts/setup_keys.py [--device-index N] [--shamir-mode MODE]
                                 [--threshold T] [--shares N]
                                 [--word-count N]

Defaults:
    --device-index 0           (H2 is device 0)
    --shamir-mode slip39       (recommended; word-mnemonic shares)
    --threshold 3 --shares 5   (3-of-5 split, addendum §1)
    --word-count 24            (256-bit master entropy)

Recovery (provisioning new device from existing shares):
    python scripts/setup_keys.py --recover --device-index 1
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


def _print_passwords_doc_reminder() -> None:
    """Before the ceremony, point the operator at the printable doc."""
    print()
    print("=" * 70)
    print("BEFORE YOU BEGIN")
    print("=" * 70)
    print()
    print("Have you printed and filled out docs/PASSWORDS.md?")
    print("This document explains every password/share you're about to create.")
    print("It also has annotation fields for the custody locations of each share.")
    print()
    print("Location: docs/PASSWORDS.md (in this repo)")
    print()
    reply = input("Type 'printed' to continue, anything else to abort: ").strip().lower()
    if reply != "printed":
        print("Aborted. Print the doc, then run this script again.")
        sys.exit(1)


def _read_pin_with_confirmation(prompt: str) -> str:
    """Read a PIN twice for confirmation. Returns the PIN."""
    while True:
        pin1 = getpass.getpass(prompt)
        if len(pin1) < 4:
            print("PIN must be at least 4 characters. Try again.")
            continue
        pin2 = getpass.getpass("Confirm: ")
        if pin1 != pin2:
            print("PINs don't match. Try again.")
            continue
        return pin1


def _interactive_recover(args: argparse.Namespace) -> None:
    from app import keys as keys_mod

    print(f"Recovery mode: {args.shamir_mode}")
    print()

    # home0h hotfix: branch on shamir_mode
    # - 'none' means recover from the 24-word master mnemonic directly
    # - 'slip39' / 'bip39_entropy' means combine Shamir shares first
    if args.shamir_mode == "none":
        print("Enter your master mnemonic (the original word list, all on one line,")
        print(f"separated by spaces). Expected: {args.word_count} words.")
        print()
        mnemonic = getpass.getpass("Master mnemonic: ").strip()

        words = mnemonic.split()
        if len(words) != args.word_count:
            print(f"ERROR: expected {args.word_count} words, got {len(words)}",
                  file=sys.stderr)
            sys.exit(2)

        # PIN for the new device's at-rest encryption
        print()
        print("Set the Home PIN for this device. This PIN encrypts the device")
        print("sub-key at rest. You'll enter it each time you start Home.")
        print()
        pin = _read_pin_with_confirmation("New Home PIN: ")

        print("Recovering from master mnemonic...")
        try:
            result = keys_mod.recover_from_master_mnemonic(
                mnemonic=mnemonic,
                device_index=args.device_index,
                home_pin=pin,
            )
        except ValueError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            print("Check your mnemonic and try again. No state was written.",
                  file=sys.stderr)
            sys.exit(2)

        print()
        print("Recovery complete.")
        print(f"Device pubkey:   {result.device_pubkey_hex}")
        print(f"Derivation path: {result.derivation_path}")
        # Register with logbook
        if not args.no_register:
            _register_with_logbook(
                result.device_pubkey_hex, args.device_name,
                result.derivation_path, pin,
            )
        return

    # Shamir share recovery path (original behavior)
    print("Enter your Shamir shares one at a time. Press ENTER on a blank")
    print("line to finish.")
    print()

    shares: list[str] = []
    while True:
        line = getpass.getpass(f"Share #{len(shares) + 1} (blank to finish): ")
        line = line.strip()
        if not line:
            break
        shares.append(line)

    if len(shares) < 2:
        print("Need at least 2 shares to recover.", file=sys.stderr)
        sys.exit(2)

    # PIN for the new device's at-rest encryption
    print()
    print("Set the Home PIN for this device. This PIN encrypts the device")
    print("sub-key at rest. You'll enter it each time you start Home.")
    print()
    pin = _read_pin_with_confirmation("New Home PIN: ")

    print(f"Recovering with {len(shares)} shares...")
    try:
        result = keys_mod.recover_from_shamir_shares(
            shares=shares,
            shamir_mode=args.shamir_mode,
            device_index=args.device_index,
            home_pin=pin,
        )
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        print("Check your shares for typos and try again. No state was written.",
              file=sys.stderr)
        sys.exit(2)

    print()
    print("Recovery complete.")
    print(f"Device pubkey:   {result.device_pubkey_hex}")
    print(f"Derivation path: {result.derivation_path}")

    # Register with logbook
    if not args.no_register:
        _register_with_logbook(
            result.device_pubkey_hex, args.device_name,
            result.derivation_path, pin,
        )


def _register_with_logbook(
    pubkey_hex: str, device_name: str, derivation_path: str, pin: str
) -> None:
    """After the ceremony, emit a device/v1 event signed by the new sub-key.

    home1d: also rotates the office-session MAC key. Any pre-existing
    browser cookies (e.g. from a prior install at the same path) become
    invalid, forcing a fresh login. Necessary because ceremony recovery
    semantically means "fresh start" — stale sessions shouldn't carry over.
    """
    from app import db as db_mod
    from app import keys as keys_mod
    from app import logbook as logbook_mod

    db_mod.init_db()
    priv_bytes = keys_mod.load_device_private_key(home_pin=pin, device_index=0)
    signer = logbook_mod.Signer.from_private_bytes(
        priv_bytes,
        name=device_name,
        derivation_path=derivation_path,
    )
    with db_mod.connect() as conn:
        logbook_mod.register_signer(conn, signer)
        eid = logbook_mod.emit(
            conn, "device/v1",
            {"name": device_name, "derivation_path": derivation_path,
             "pubkey": pubkey_hex},
            signer,
        )
        conn.commit()
    print(f"Registered device with logbook (event id {eid}).")

    # Rotate office-session MAC key so any stale cookies are invalidated.
    # This forces a fresh login on next browser request — correct semantics
    # for ceremony recovery.
    try:
        from app import office_session
        mac_path = office_session._mac_key_path()
        if mac_path.exists():
            mac_path.unlink()
            print("Rotated office-session MAC key (any old browser sessions invalidated).")
    except Exception as e:
        print(f"Warning: could not rotate office-session MAC key: {e}")


def _ensure_preconditions() -> None:
    """Verify Python deps + initialize the DB before any operator interaction.

    Idempotent.  Safe to call repeatedly.  Replaces the failure mode where
    the script crashed mid-prompt with an opaque ModuleNotFoundError or
    sqlite3.OperationalError.  Now: clear error message + early exit if
    something is missing.
    """
    # Check critical Python deps with a clear message per missing package.
    missing: list[str] = []
    for pkg, why in (
        ("cryptography", "AES-GCM + Ed25519 primitives"),
        ("bip_utils", "BIP39/BIP32 derivation"),
        ("argon2", "Argon2id PIN hashing (argon2-cffi)"),
        ("shamir_mnemonic", "SLIP-39 shares"),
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
        print("  .\\scripts\\bootstrap.ps1", file=sys.stderr)
        print()
        sys.exit(2)

    # Initialize the DB (idempotent — creates logbook.pin_records etc. if absent).
    try:
        from app import db as db_mod
        db_mod.init_db()
    except Exception as exc:
        print(f"ERROR: db.init_db() failed: {exc}", file=sys.stderr)
        print(
            "Fix:  cd into the install dir and run "
            "'python -c \"from app import db; db.init_db()\"' to see the full error",
            file=sys.stderr,
        )
        sys.exit(2)


def main() -> None:
    p = argparse.ArgumentParser(description="HOME first-install key ceremony")
    p.add_argument("--device-index", type=int, default=0)
    p.add_argument("--device-name", type=str, default="H2/device-0")
    p.add_argument("--word-count", type=int, default=24,
                   choices=[12, 15, 18, 21, 24])
    p.add_argument("--shamir-mode", type=str, default="slip39",
                   choices=["slip39", "bip39_entropy", "none"])
    p.add_argument("--threshold", type=int, default=3)
    p.add_argument("--shares", type=int, default=5)
    p.add_argument("--recover", action="store_true")
    p.add_argument("--no-register", action="store_true",
                   help="Skip device/v1 emit (mostly for tests)")
    p.add_argument("--check-only", action="store_true",
                   help="Verify env + DB are ready without running the ceremony")
    args = p.parse_args()

    _ensure_preconditions()

    if args.check_only:
        print("OK  env + DB ready for ceremony.")
        return

    _print_passwords_doc_reminder()

    from app import keys as keys_mod

    if args.recover:
        _interactive_recover(args)
        return

    # Get the PIN BEFORE generating the mnemonic, so we can encrypt
    # the derived sub-key the moment we have it.
    print()
    print("=" * 70)
    print("SHAMIR SHARES (recovery splitting)")
    print("=" * 70)
    print()
    print(f"Current setting: --shamir-mode {args.shamir_mode}")
    if args.shamir_mode != "none":
        print(f"                 --threshold {args.threshold} --shares {args.shares}")
    print()
    print("Shamir Secret Sharing splits your master mnemonic into N shares,")
    print("any K of which can reconstruct it. Use this if you want to")
    print("distribute paper shares to trusted parties (Lily, Ty, etc.) so")
    print("recovery doesn't depend on a single piece of paper surviving.")
    print()
    print("If you're rehearsing or just want a single master mnemonic on")
    print("paper, you can skip Shamir entirely.")
    print()
    skip_reply = input("Skip Shamir and use master mnemonic only? [y/N]: ").strip().lower()
    if skip_reply in ("y", "yes"):
        args.shamir_mode = "none"
        print()
        print("OK — Shamir skipped. You'll write down the 24 master words only.")
    else:
        print()
        print(f"OK — proceeding with {args.shamir_mode}, "
              f"{args.threshold}-of-{args.shares}.")
        print("You'll write 24 master words + 5 shares of 20 words each = 124 words total.")
    print()

    print("=" * 70)
    print("HOME PIN SETUP")
    print("=" * 70)
    print()
    print("Set the Home PIN for this device. This PIN encrypts your device")
    print("sub-key at rest using Argon2id + AES-256-GCM. You'll type this")
    print("PIN each time you start Home.")
    print()
    print("Pick a long passphrase. Four random words beat 'P@ssw0rd!' every time.")
    print()
    pin = _read_pin_with_confirmation("New Home PIN: ")

    result = keys_mod.run_ceremony(
        device_index=args.device_index,
        word_count=args.word_count,
        shamir_mode=args.shamir_mode,
        shamir_threshold=args.threshold,
        shamir_share_count=args.shares,
        home_pin=pin,
    )

    if not args.no_register:
        print()
        print("Emitting device/v1 event to logbook...")
        _register_with_logbook(
            pubkey_hex=result.device_pubkey_hex,
            device_name=args.device_name,
            derivation_path=result.derivation_path,
            pin=pin,
        )


if __name__ == "__main__":
    main()

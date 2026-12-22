#!/usr/bin/env python3
"""
HOM3 — key ceremony at a terminal, with optional paper shares.

HOM3's first page makes the signing key too, and that is enough for most
people. Use this script instead if you want your 24 words split into Shamir
shares. Run it once, before a signing key exists, with paper and pen ready
and about 45 minutes.

The PIN is asked for inside the ceremony, so the key never exists
unencrypted on disk: it goes from memory straight into a PIN-encrypted file,
data/device-0-0-v1.enc.

Usage:
    python scripts/setup_keys.py [--shamir-mode MODE] [--threshold T]
                                 [--shares N] [--word-count N]

Defaults:
    --shamir-mode slip39       (word shares; "none" makes no shares)
    --threshold 3 --shares 5   (any 3 of 5 shares rebuild the 24 words)
    --word-count 24            (256-bit master entropy)

Recovery (the same key again, from your paper):
    python scripts/setup_keys.py --recover                      # from shares
    python scripts/setup_keys.py --recover --shamir-mode none   # from the 24 words

New shares from the same 24 words (the key stays as it is):
    python scripts/setup_keys.py --reshare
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
        if len(pin1) < 6:
            print("PIN must be at least 6 characters. Try again.")
            continue
        pin2 = getpass.getpass("Confirm: ")
        if pin1 != pin2:
            print("PINs don't match. Try again.")
            continue
        return pin1


def _check_key(pubkey_hex: str, source: str) -> None:
    """Stop unless the key the paper gives is the one this logbook signs with.
    A logbook with no signing key yet has nothing to compare it with."""
    from app import db as db_mod
    with db_mod.connect() as conn:
        rows = [(r[0], r[1]) for r in conn.execute(
            "SELECT pubkey_hex, revoked_ts FROM logbook.logbook_signers")]
    print()
    print(f"These {source} give the signing key {pubkey_hex}")
    active = [key for key, revoked in rows if not revoked]
    if pubkey_hex in active:
        print("This is the key this logbook signs with.")
        return
    if active:
        print("ERROR: this is not the key this logbook signs with. Nothing was written.",
              file=sys.stderr)
        if source == "shares":
            print("The 24 words rebuild the key too: --recover --shamir-mode none",
                  file=sys.stderr)
        print("To put a new key on this device, use Settings > SIGNING KEY in HOM3.",
              file=sys.stderr)
        sys.exit(2)
    print("This logbook has no signing key yet. If you know your old device pubkey,")
    print("compare it with the one above before you go on.")
    if source == "shares":
        print("If it is another key, stop here and use the 24 words:")
        print("--recover --shamir-mode none")


def _read_master_words(word_count: int) -> str:
    print("Enter your master mnemonic (the original word list, all on one line,")
    print(f"separated by spaces). Expected: {word_count} words.")
    print()
    mnemonic = " ".join(getpass.getpass("Master mnemonic: ").lower().split())
    words = mnemonic.split()
    if len(words) != word_count:
        print(f"ERROR: expected {word_count} words, got {len(words)}",
              file=sys.stderr)
        sys.exit(2)
    return mnemonic


def _words_per_share(word_count: int) -> int:
    """SLIP-39: ten bits a word, and seven words around them."""
    return (word_count * 32 // 3 + 9) // 10 + 7


def _interactive_reshare(args: argparse.Namespace) -> None:
    """New shares from the master words. The key and the words stay as they are."""
    from app import keys as keys_mod

    if args.shamir_mode == "none":
        print("ERROR: --reshare needs a share mode (slip39 or bip39_entropy).", file=sys.stderr)
        sys.exit(2)
    mnemonic = _read_master_words(args.word_count)
    try:
        _check_key(keys_mod.pubkey_from_mnemonic(mnemonic, args.device_index), "words")
        shares = keys_mod.make_shares(mnemonic, args.shamir_mode, args.threshold, args.shares)
    except (ValueError, RuntimeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)
    print()
    input("The new shares come next. Paper and pen ready? Press ENTER: ")
    keys_mod.show_shares(shares, args.shamir_mode, args.threshold)
    print("Done. Destroy any shares you made before: they are not part of this set.")


def _interactive_recover(args: argparse.Namespace) -> None:
    from app import keys as keys_mod

    print(f"Recovery mode: {args.shamir_mode}")
    print()

    # Branch on shamir_mode
    # - 'none' means recover from the 24-word master mnemonic directly
    # - 'slip39' / 'bip39_entropy' means combine Shamir shares first
    if args.shamir_mode == "none":
        mnemonic = _read_master_words(args.word_count)
        try:
            pubkey = keys_mod.pubkey_from_mnemonic(mnemonic, args.device_index)
        except ValueError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            print("Check your mnemonic and try again. No state was written.",
                  file=sys.stderr)
            sys.exit(2)
        _check_key(pubkey, "words")

        # PIN for the new device's at-rest encryption
        print()
        print("Set the PIN for this device's signing key. It encrypts the key at")
        print("rest. Use your office PIN and HOM3 opens both at the door.")
        print()
        pin = _read_pin_with_confirmation("New PIN: ")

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
    try:
        pubkey = keys_mod.pubkey_from_shares(shares, args.shamir_mode, args.device_index)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        print("Check your shares for typos and try again. No state was written.",
              file=sys.stderr)
        sys.exit(2)
    _check_key(pubkey, "shares")

    # PIN for the new device's at-rest encryption
    print()
    print("Set the PIN for this device's signing key. It encrypts the key at")
    print("rest. Use your office PIN and HOM3 opens both at the door.")
    print()
    pin = _read_pin_with_confirmation("New PIN: ")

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

    Also rotates the office-session MAC key. Any pre-existing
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

    Idempotent.  Safe to call repeatedly.  Clear error message + early exit
    if something is missing.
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
        print("  Windows:       .\\scripts\\bootstrap.ps1", file=sys.stderr)
        print("  macOS, Linux:  ./scripts/bootstrap.sh", file=sys.stderr)
        print("  and run this script with the Python in HOM3's .venv folder", file=sys.stderr)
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
    p = argparse.ArgumentParser(description="HOM3 first-install key ceremony")
    p.add_argument("--device-index", type=int, default=0)
    p.add_argument("--device-name", type=str, default="device-0")
    p.add_argument("--word-count", type=int, default=24,
                   choices=[12, 15, 18, 21, 24])
    p.add_argument("--shamir-mode", type=str, default="slip39",
                   choices=["slip39", "bip39_entropy", "none"])
    p.add_argument("--threshold", type=int, default=3)
    p.add_argument("--shares", type=int, default=5)
    p.add_argument("--recover", action="store_true",
                   help="Make the same key again from your shares, or from the "
                        "24 words with --shamir-mode none")
    p.add_argument("--reshare", action="store_true",
                   help="Make new shares from your 24 words; the key stays as it is")
    p.add_argument("--no-register", action="store_true",
                   help="Skip device/v1 emit (mostly for tests)")
    p.add_argument("--check-only", action="store_true",
                   help="Verify env + DB are ready without running the ceremony")
    args = p.parse_args()

    _ensure_preconditions()

    if args.check_only:
        print("OK  env + DB ready for ceremony.")
        return

    from app import keys as keys_mod

    if args.recover:
        _interactive_recover(args)
        return
    if args.reshare:
        _interactive_reshare(args)
        return

    _print_passwords_doc_reminder()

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
    print("distribute paper shares to people you trust, so")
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
        if args.shamir_mode == "slip39":
            each = _words_per_share(args.word_count)
            print(f"You'll write {args.word_count} master words + {args.shares} shares of {each} words each "
                  f"= {args.word_count + args.shares * each} words total.")
    print()

    print("=" * 70)
    print("SIGNING KEY PIN")
    print("=" * 70)
    print()
    print("Set the PIN for this device's signing key. It encrypts the key at")
    print("rest using Argon2id + AES-256-GCM. Use your office PIN and HOM3")
    print("opens both at the door.")
    print()
    print("Pick a long passphrase. Four random words beat 'P@ssw0rd!' every time.")
    print()
    pin = _read_pin_with_confirmation("New PIN: ")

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

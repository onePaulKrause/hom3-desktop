#!/usr/bin/env python3
"""
HOME — secure deletion of archived old device keys.

After successful key rotation, the old device-key.enc and device-key.salt
files are archived to data/key-archive/<timestamp>-<name>/ for forensic
preservation. Once the new chain is verified working, use THIS script
to securely destroy the old files.

Cross-platform:
  - Windows: uses `cipher /w:<dir>` to zero free space
  - Linux: uses `shred -uvz` per file
  - macOS / fallback: manual multi-pass overwrite with random + zeros

Usage:
  python scripts/burn_old_keys.py --archive data/key-archive/<dir>

Confirmation:
  You must type 'BURN' (uppercase) to proceed. Ctrl-C is safe.
"""
from __future__ import annotations

import argparse
import os
import platform
import secrets
import subprocess
import sys
from pathlib import Path


def _multi_pass_overwrite(path: Path, passes: int = 3) -> None:
    """Cross-platform best-effort secure overwrite.

    SSDs and modern filesystems make true secure deletion impossible at
    the userspace level — the underlying storage may write to a different
    physical block. This is best-effort; full-disk-encryption is the
    real protection against forensic recovery.
    """
    if not path.is_file():
        return
    size = path.stat().st_size
    if size == 0:
        path.unlink()
        return

    with open(path, "r+b", buffering=0) as f:
        for i in range(passes):
            f.seek(0)
            # Random first, zeros last
            if i == passes - 1:
                f.write(b"\x00" * size)
            else:
                f.write(secrets.token_bytes(size))
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass

    path.unlink()


def _shred(path: Path) -> bool:
    """Try platform-native shred. Returns True if shredded, False if we
    fell through to userspace overwrite."""
    system = platform.system().lower()

    if system == "linux":
        try:
            subprocess.run(
                ["shred", "-uvz", "-n", "3", str(path)],
                check=True, capture_output=True, timeout=60,
            )
            return True
        except (FileNotFoundError, subprocess.CalledProcessError,
                subprocess.TimeoutExpired):
            return False

    if system == "windows":
        # `cipher /w:<dir>` overwrites FREE space in a directory after
        # a file is deleted normally. So: delete normally, then cipher.
        try:
            path.unlink()
        except FileNotFoundError:
            return True
        try:
            subprocess.run(
                ["cipher", "/w:" + str(path.parent)],
                check=True, capture_output=True, timeout=300,
            )
            return True
        except (FileNotFoundError, subprocess.CalledProcessError,
                subprocess.TimeoutExpired):
            # File is already gone via unlink; cipher just couldn't run.
            # The unlink itself succeeded.
            return False

    if system == "darwin":
        # rm -P does multi-pass overwrite on macOS (BSD coreutils)
        try:
            subprocess.run(
                ["rm", "-P", str(path)],
                check=True, capture_output=True, timeout=60,
            )
            return True
        except (FileNotFoundError, subprocess.CalledProcessError,
                subprocess.TimeoutExpired):
            return False

    return False


def burn_directory(archive_dir: Path, dry_run: bool = False) -> None:
    files = sorted(p for p in archive_dir.rglob("*") if p.is_file())
    if not files:
        print(f"  No files to burn in {archive_dir}")
        return

    print(f"  Files to destroy ({len(files)}):")
    total_bytes = 0
    for f in files:
        sz = f.stat().st_size
        total_bytes += sz
        print(f"    {f.relative_to(archive_dir)}  ({sz} bytes)")
    print(f"  Total: {total_bytes} bytes")
    print()

    if dry_run:
        print("  [dry-run] no changes made")
        return

    for f in files:
        print(f"  Burning {f.relative_to(archive_dir)} ... ", end="", flush=True)
        if _shred(f):
            print("[platform shred]")
        else:
            if f.exists():
                _multi_pass_overwrite(f)
            print("[multi-pass overwrite]")

    # Remove the now-empty archive dir
    try:
        for sub in sorted(archive_dir.rglob("*"), reverse=True):
            if sub.is_dir():
                sub.rmdir()
        archive_dir.rmdir()
        print(f"  Removed archive directory: {archive_dir}")
    except OSError as exc:
        print(f"  Warning: could not remove archive dir: {exc}")


def main() -> None:
    p = argparse.ArgumentParser(
        description="Securely destroy archived old device keys"
    )
    p.add_argument("--archive", type=str, required=True,
                   help="Path to the archive dir to burn")
    p.add_argument("--dry-run", action="store_true",
                   help="Show what would be burned without doing it")
    args = p.parse_args()

    archive_dir = Path(args.archive).resolve()
    if not archive_dir.exists():
        print(f"ERROR: archive dir not found: {archive_dir}", file=sys.stderr)
        sys.exit(2)
    if not archive_dir.is_dir():
        print(f"ERROR: not a directory: {archive_dir}", file=sys.stderr)
        sys.exit(2)

    print("=" * 70)
    print("HOME — SECURE KEY DESTRUCTION")
    print("=" * 70)
    print()
    print(f"Target archive: {archive_dir}")
    print()
    print("This will permanently destroy the files in this directory.")
    print("The new chain MUST be operational and verified before you do this.")
    print("Once burned, the old device sub-key cannot be recovered unless")
    print("you can reconstruct it from the master mnemonic.")
    print()
    if args.dry_run:
        print("[dry-run mode — no destruction will happen]")
        print()
        burn_directory(archive_dir, dry_run=True)
        return

    confirm = input("Type 'BURN' (uppercase) to proceed: ").strip()
    if confirm != "BURN":
        print("Aborted.")
        sys.exit(1)

    burn_directory(archive_dir, dry_run=False)
    print()
    print("=" * 70)
    print("DESTRUCTION COMPLETE")
    print("=" * 70)


if __name__ == "__main__":
    main()

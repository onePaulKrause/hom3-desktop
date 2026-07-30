#!/usr/bin/env python3
"""Undefined-name gate (homev2q). Born from _base_ctx — a helper that never
existed, called by two routes, passing every AST/Jinja/JS gate because
undefined names are RUNTIME errors. pyflakes catches them statically.
Runs on every app module before every ship; any 'undefined name' fails."""
import subprocess, sys, glob

files = sorted(glob.glob("app/**/*.py", recursive=True))
r = subprocess.run([sys.executable, "-m", "pyflakes", *files],
                   capture_output=True, text=True)
bad = [l for l in (r.stdout + r.stderr).splitlines() if "undefined name" in l]
print(f"name gate: {len(files)} modules scanned")
if bad:
    print("FAIL:")
    [print("  ", b) for b in bad]
    sys.exit(1)
print("NO UNDEFINED NAMES")

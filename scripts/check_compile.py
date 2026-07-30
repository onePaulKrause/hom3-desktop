#!/usr/bin/env python3
"""Compile gate (homev2z). py_compile every app module exactly as Python's
importer would -- catches import-time SyntaxErrors that a bare ast.parse in a
glob can miss or that get skipped, e.g. a 'from __future__' import knocked out
of first position by an auto-inserted import. Born from ollama_client.py
failing at launch after the airgap migration placed an import above __future__.
Runs before every ship alongside ast/jinja/js/names."""
import py_compile, glob, sys
fails = []
for f in sorted(glob.glob("app/**/*.py", recursive=True)):
    try:
        py_compile.compile(f, doraise=True)
    except py_compile.PyCompileError as e:
        fails.append(f"{f}: {str(e).splitlines()[-1][:80]}")
print(f"compile gate: {len(glob.glob('app/**/*.py', recursive=True))} modules")
if fails:
    print("FAIL:"); [print("  ", x) for x in fails]; sys.exit(1)
print("ALL MODULES COMPILE")

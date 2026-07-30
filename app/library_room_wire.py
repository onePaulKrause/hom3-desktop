"""
library_room_wire: one-command integration of the library room.

Run once after extracting the overlay:

    python3 -m app.library_room_wire            # apply
    python3 -m app.library_room_wire --check    # dry run, report only

Wraps the library page's content block in the 3D room shell: the
opening include lands immediately AFTER `{% block content %}` and the
closing include immediately BEFORE that block's matching
`{% endblock %}` (nested blocks inside the content are tracked so the
close never lands early). The existing library content is untouched --
it simply flows into the room's center viewport.

Idempotent (skips if already wrapped), writes <file>.bak_v3x before
touching anything, prints exactly what changed. NEVER-CLOBBER: the
overlay zip only ADDS files; this surgical edit happens only when the
operator invokes it, with a backup.

ASCII-only. Stdlib only.
"""
from __future__ import annotations

import io
import os
import re
import sys

OPEN_INCLUDE = '{% include "_library_room_open.html" %}'
CLOSE_INCLUDE = '{% include "_library_room_close.html" %}'

BLOCK_CONTENT = re.compile(r"{%-?\s*block\s+(content|body|main)\b[^%]*%}")
ANY_BLOCK = re.compile(r"{%-?\s*block\s+\w+", re.I)
ENDBLOCK = re.compile(r"{%-?\s*endblock\b", re.I)


def find_library_template():
    for cand in (os.path.join("app", "templates", "library.html"),
                 os.path.join("templates", "library.html")):
        if os.path.isfile(cand):
            return cand
    for base in (os.path.join("app", "templates"), "templates"):
        if os.path.isdir(base):
            for fn in sorted(os.listdir(base)):
                if "librar" in fn.lower() and fn.endswith(".html") \
                        and not fn.startswith("_"):
                    return os.path.join(base, fn)
    return None


def _backup(path):
    bak = path + ".bak_v3x"
    if not os.path.exists(bak):
        with open(path, "rb") as src, open(bak, "wb") as dst:
            dst.write(src.read())


def patch_library(path, apply=True):
    """Wrap the content block in the room shell. Returns a report."""
    with io.open(path, "r", encoding="utf-8") as f:
        text = f.read()
    if "_library_room_open" in text:
        return os.path.basename(path) + \
            ": already wrapped (room shell present) -- no change"

    lines = text.splitlines(keepends=True)
    open_at = None
    for i, ln in enumerate(lines):
        if BLOCK_CONTENT.search(ln):
            open_at = i + 1
            break
    if open_at is None:
        return os.path.basename(path) + \
            ": NOT WRAPPED -- no content/body/main block found; add the " \
            "open/close includes by hand around the library content"

    # find the MATCHING endblock, tracking nested blocks inside content
    depth = 1
    close_at = None
    for j in range(open_at, len(lines)):
        depth += len(ANY_BLOCK.findall(lines[j]))
        depth -= len(ENDBLOCK.findall(lines[j]))
        if depth <= 0:
            close_at = j
            break
    if close_at is None:
        return os.path.basename(path) + \
            ": NOT WRAPPED -- unbalanced blocks; wrap by hand"

    if not apply:
        return os.path.basename(path) + \
            ": WOULD wrap content block (open after line %d, close " \
            "before line %d)" % (open_at, close_at + 1)

    _backup(path)
    lines.insert(close_at, CLOSE_INCLUDE + "\n")
    lines.insert(open_at, OPEN_INCLUDE + "\n")
    with io.open(path, "w", encoding="utf-8") as f:
        f.write("".join(lines))
    return os.path.basename(path) + \
        ": wrapped content block in the library room (open after line " \
        "%d, close before line %d; backup: %s.bak_v3x)" % (
            open_at, close_at + 2, os.path.basename(path))


def main(argv):
    apply = "--check" not in argv
    tpl = find_library_template()
    print("hom3 v3x wire -- " +
          ("CHECK (no changes written)" if not apply else "APPLY"))
    if tpl:
        print("  " + patch_library(tpl, apply=apply))
    else:
        print("  library template: NOT FOUND -- looked in app/templates/"
              " and templates/ for library.html or *librar*.html;"
              " wrap the content by hand with the two includes")
    print("done. verify: python3 -m unittest app.tests."
          "test_library_room")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

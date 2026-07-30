"""
helm_nav_wire: one-command integration of the nav station into the tree.

Run once after extracting the overlay:

    python3 -m app.helm_nav_wire            # apply
    python3 -m app.helm_nav_wire --check    # dry run, report only

What it does (idempotently -- safe to run again):

  1. app/templates/helm.html
     Inserts `{% include "_helm_nav.html" %}` immediately AFTER the
     voyage/sign box closes, so the nav station sits between that top
     box and the tool boxes below. The insertion point is found by
     locating the first line mentioning "voyage" (case-insensitive)
     and scanning forward to where that box's markup closes. If no
     such anchor exists, the include is placed at the end of the
     content block and the fallback is reported so it can be moved.

  2. app/main.py (or main.py at the tree root)
     Adds the router import + registration after the last existing
     `app.include_router(...)` line (or after the FastAPI app is
     created, or at end of file as a last resort).

Both edits write a one-time backup alongside the original
(<file>.bak_v3w) before touching anything, print exactly what changed,
and skip cleanly if the wiring is already present. NEVER-CLOBBER: the
overlay zip only ADDS files; these two surgical edits happen only when
the operator invokes this tool, with backups.

ASCII-only. Stdlib only.
"""
from __future__ import annotations

import io
import os
import re
import sys

INCLUDE_LINE = '{% include "_helm_nav.html" %}'
INCLUDE_BLOCK = (
    "\n{# v3w nav station -- movable cards; sits between the voyage box"
    " and the tools below #}\n" + INCLUDE_LINE + "\n"
)
IMPORT_LINE = "from app.helm_nav_routes import router as helm_nav_router"
REGISTER_LINE = "app.include_router(helm_nav_router)"

OPEN_TAGS = re.compile(r"<(?:section|div|article)\b(?![^>]*/>)", re.I)
CLOSE_TAGS = re.compile(r"</(?:section|div|article)>", re.I)


def _find_helm_template():
    for cand in (os.path.join("app", "templates", "helm.html"),
                 os.path.join("templates", "helm.html")):
        if os.path.isfile(cand):
            return cand
    return None


def _find_main():
    for cand in (os.path.join("app", "main.py"), "main.py"):
        if os.path.isfile(cand):
            return cand
    return None


def _backup(path):
    bak = path + ".bak_v3w"
    if not os.path.exists(bak):
        with open(path, "rb") as src, open(bak, "wb") as dst:
            dst.write(src.read())
        return bak
    return None


def patch_template(path, apply=True):
    """Insert the nav include after the voyage box. Returns a report
    string; mutates the file only when apply=True and a change is
    needed."""
    with io.open(path, "r", encoding="utf-8") as f:
        text = f.read()
    if "_helm_nav.html" in text:
        return "helm.html: already wired (include present) -- no change"

    lines = text.splitlines(keepends=True)

    anchor_idx = None
    for pat in (r"OPEN\s+VOYAGE", r"voyage\s+name", r"\bvoyage\b"):
        for i, ln in enumerate(lines):
            if re.search(pat, ln, re.I):
                anchor_idx = i
                break
        if anchor_idx is not None:
            break

    insert_at = None
    how = ""
    if anchor_idx is not None:
        depth = 0
        prev = 0
        for j in range(anchor_idx, len(lines)):
            prev = depth
            depth += len(OPEN_TAGS.findall(lines[j])) - \
                len(CLOSE_TAGS.findall(lines[j]))
            if depth < prev and depth <= 0 and (prev > 0 or depth < 0):
                insert_at = j + 1
                how = ("after the voyage box (anchor line %d, box closes "
                       "line %d)" % (anchor_idx + 1, j + 1))
                break

    if insert_at is None:
        # fallback: before the last endblock, else before </main>/</body>,
        # else append
        for pat, label in ((r"{%-?\s*endblock", "before endblock"),
                           (r"</main>", "before </main>"),
                           (r"</body>", "before </body>")):
            for j in range(len(lines) - 1, -1, -1):
                if re.search(pat, lines[j], re.I):
                    insert_at = j
                    how = ("FALLBACK " + label + " -- no voyage box found;"
                           " move the include where you want it")
                    break
            if insert_at is not None:
                break
    if insert_at is None:
        insert_at = len(lines)
        how = "FALLBACK appended at end of file -- move as desired"

    if not apply:
        return "helm.html: WOULD insert nav include " + how

    _backup(path)
    lines.insert(insert_at, INCLUDE_BLOCK)
    with io.open(path, "w", encoding="utf-8") as f:
        f.write("".join(lines))
    return "helm.html: inserted nav include " + how + \
        " (backup: helm.html.bak_v3w)"


def patch_main(path, apply=True):
    """Register the nav router in main.py. Returns a report string."""
    with io.open(path, "r", encoding="utf-8") as f:
        text = f.read()
    if "helm_nav_routes" in text:
        return "main.py: already wired (router referenced) -- no change"

    lines = text.splitlines(keepends=True)
    insert_at = None
    how = ""
    for j in range(len(lines) - 1, -1, -1):
        if "include_router(" in lines[j]:
            insert_at = j + 1
            how = "after the last include_router (line %d)" % (j + 1)
            break
    if insert_at is None:
        for j, ln in enumerate(lines):
            if re.search(r"=\s*FastAPI\s*\(", ln):
                insert_at = j + 1
                how = "after the FastAPI app creation (line %d)" % (j + 1)
                break
    if insert_at is None:
        insert_at = len(lines)
        how = "FALLBACK appended at end of file"

    addition = ("\n# v3w nav station\n" + IMPORT_LINE + "  # noqa: E402\n" +
                REGISTER_LINE + "\n")

    if not apply:
        return "main.py: WOULD register nav router " + how

    _backup(path)
    lines.insert(insert_at, addition)
    with io.open(path, "w", encoding="utf-8") as f:
        f.write("".join(lines))
    return "main.py: registered nav router " + how + \
        " (backup: main.py.bak_v3w)"


def main(argv):
    apply = "--check" not in argv
    reports = []

    tpl = _find_helm_template()
    if tpl:
        reports.append(patch_template(tpl, apply=apply))
    else:
        reports.append("helm.html: NOT FOUND -- looked in app/templates/ "
                       "and templates/; include _helm_nav.html by hand")

    mn = _find_main()
    if mn:
        reports.append(patch_main(mn, apply=apply))
    else:
        reports.append("main.py: NOT FOUND -- register helm_nav_routes."
                       "router by hand")

    mode = "CHECK (no changes written)" if not apply else "APPLY"
    print("hom3 v3w wire -- " + mode)
    for r in reports:
        print("  " + r)
    print("done. run tests: python3 -m unittest app.tests."
          "test_nav_station")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

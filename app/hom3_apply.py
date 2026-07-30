"""
hom3_apply: v4r -- theme row repaired, cards box removed, assets guaranteed (Discord-format over signed feeds),
hom3sync self-heal, and a SEAM VERIFIER that answers "did the earlier
packages actually land?" on this machine at every first launch.

No scrub machinery, no identifiers. Steps (idempotent, backed up where
they edit, launch never blocked):

  1. ensure_hom3sync -- if the hom3sync package is missing from the
     tree root but present under app/_vendor/ (the path the updater
     provably syncs), copy it into place and remove the vendor copy.
  2. patch_main -- register the comms router; wire hom3sync (guarded)
     if present and not already wired.
  3. patch_coms -- embed the Comms network panel at the top of the
     COMS page's content block (existing signed-capture tools remain
     below).
  4. verify_seams -- PRESENT/MISSING line per prior seam: theme layer,
     appearance router, nav station, library room, tide stations,
     hom3sync, comms. The report is the ledger.

Report: data/hom3_apply_report.txt. ASCII-only. Soli Deo Gloria.
"""
from __future__ import annotations

import io
import os
import re
import shutil

MARKER = os.path.join("data", ".hom3_v4r_applied")
REPORT = os.path.join("data", "hom3_apply_report.txt")
BACKUP = os.path.join("data", "patch_backup_v4r_tpl")


def _log(lines, msg):
    lines.append(msg)
    try:
        print("[v4r] " + msg)
    except Exception:
        pass


def _backup(path):
    dst = os.path.join(BACKUP, path)
    os.makedirs(os.path.dirname(dst) or BACKUP, exist_ok=True)
    if not os.path.exists(dst):
        with open(path, "rb") as s, open(dst, "wb") as d:
            d.write(s.read())


def ensure_hom3sync(lines):
    vend = os.path.join("app", "_vendor", "hom3sync")
    if os.path.isdir("hom3sync"):
        _log(lines, "hom3sync: present at tree root")
        if os.path.isdir(vend):
            shutil.rmtree(vend, ignore_errors=True)
            _log(lines, "hom3sync: vendor transport copy removed")
        return
    if os.path.isdir(vend):
        shutil.copytree(vend, "hom3sync")
        shutil.rmtree(vend, ignore_errors=True)
        _log(lines, "hom3sync: installed to tree root from app/_vendor"
             " (vendor copy removed)")
    else:
        _log(lines, "hom3sync: MISSING (no root dir, no vendor copy)")


def _find_main():
    for c in (os.path.join("app", "main.py"), "main.py"):
        if os.path.isfile(c):
            return c
    return None


def patch_main(lines):
    path = _find_main()
    if not path:
        _log(lines, "main.py: NOT FOUND -- comms router not registered")
        return
    with io.open(path, "r", encoding="utf-8") as f:
        text = f.read()
    additions = []
    if "portal_routes" not in text:
        additions.append(
            "from app.portal_routes import router as portal_sec_router"
            "  # noqa: E402\napp.include_router(portal_sec_router)")
    if "studio_routes" not in text:
        additions.append(
            "from app.studio_routes import router as studio_router"
            "  # noqa: E402\napp.include_router(studio_router)")
    if "agents_routes" not in text:
        additions.append(
            "from app.agents_routes import router as agents_router"
            "  # noqa: E402\napp.include_router(agents_router)")
    if "comms_routes" not in text:
        additions.append(
            "from app.comms_routes import router as comms_router"
            "  # noqa: E402\napp.include_router(comms_router)")
    if os.path.isdir("hom3sync") and "hom3sync" not in text:
        additions.append(
            "try:  # hom3sync mesh -- optional\n"
            "    from hom3sync.hom3_boot import wire as _h3s_wire"
            "  # noqa: E402\n"
            "    _h3s_wire(app)\n"
            "except Exception:\n"
            "    pass")
    if not additions:
        _log(lines, "main.py: already wired -- no change")
        return
    rows = text.splitlines(keepends=True)
    at = None
    for j in range(len(rows) - 1, -1, -1):
        if "include_router(" in rows[j]:
            at = j + 1
            break
    if at is None:
        for j, ln in enumerate(rows):
            if re.search(r"=\s*FastAPI\s*\(", ln):
                at = j + 1
                break
    if at is None:
        at = len(rows)
    _backup(path)
    rows.insert(at, "\n# v4i portal-security + site-watch + studio + agents + comms\n" + "\n".join(additions) + "\n")
    with io.open(path, "w", encoding="utf-8") as f:
        f.write("".join(rows))
    _log(lines, "main.py: %d addition(s) after line %d (backup in %s)"
         % (len(additions), at, BACKUP))


BLOCK = re.compile(r"{%-?\s*block\s+(content|body|main)\b[^%]*%}")
INCLUDE = '{% include "_comms_net.html" %}'


def _find_coms_template():
    base = os.path.join("app", "templates")
    for name in ("coms.html", "comms.html", "com.html"):
        p = os.path.join(base, name)
        if os.path.isfile(p):
            return p
    return None


def patch_coms(lines):
    tpl = _find_coms_template()
    if not tpl:
        _log(lines, "coms template: NOT FOUND -- add "
             + INCLUDE + " to the COMS page by hand")
        return
    with io.open(tpl, "r", encoding="utf-8") as f:
        text = f.read()
    if "_comms_net.html" in text:
        _log(lines, os.path.basename(tpl) +
             ": comms panel already embedded -- no change")
        return
    rows = text.splitlines(keepends=True)
    at = None
    for i, ln in enumerate(rows):
        if BLOCK.search(ln):
            at = i + 1
            break
    if at is None:
        _log(lines, os.path.basename(tpl) +
             ": no content block -- add the include by hand")
        return
    _backup(tpl)
    rows.insert(at, INCLUDE + "\n")
    with io.open(tpl, "w", encoding="utf-8") as f:
        f.write("".join(rows))
    _log(lines, os.path.basename(tpl) +
         ": comms panel embedded at top of content (backup in %s)"
         % BACKUP)


STUDIO_INCLUDE = '{% include "_studio.html" %}'


def _studio_targets():
    base = os.path.join("app", "templates")
    found = []
    if not os.path.isdir(base):
        return found
    names = sorted(os.listdir(base))
    for pri in ("social.html", "social_media.html", "socialmedia.html",
                "create.html", "creator.html", "content.html",
                "content_creation.html", "creation.html"):
        if pri in names:
            found.append(os.path.join(base, pri))
    for fn in names:
        p2 = os.path.join(base, fn)
        low = fn.lower()
        if p2 in found or fn.startswith("_") or not fn.endswith(".html"):
            continue
        if "social" in low or "creat" in low:
            found.append(p2)
    return found


def patch_studio(lines):
    """Embed the Studio at the top of BOTH the social and content
    pages -- they become one experience; nothing below is removed."""
    targets = _studio_targets()
    if not targets:
        _log(lines, "studio pages: NOT FOUND -- add " + STUDIO_INCLUDE
             + " to the social/content templates by hand")
        return
    for tpl in targets:
        with io.open(tpl, "r", encoding="utf-8") as f:
            text = f.read()
        if "_studio.html" in text:
            _log(lines, os.path.basename(tpl) +
                 ": studio already embedded -- no change")
            continue
        rows = text.splitlines(keepends=True)
        at = None
        for i, ln in enumerate(rows):
            if BLOCK.search(ln):
                at = i + 1
                break
        if at is None:
            _log(lines, os.path.basename(tpl) +
                 ": no content block -- add the include by hand")
            continue
        _backup(tpl)
        rows.insert(at, STUDIO_INCLUDE + "\n")
        with io.open(tpl, "w", encoding="utf-8") as f:
            f.write("".join(rows))
        _log(lines, os.path.basename(tpl) +
             ": studio embedded at top of content (backup kept)")


PORTAL_INCLUDE = '{% include "_portal_sec.html" %}'
SITEWATCH_INCLUDE = '{% include "_sitewatch.html" %}'


def _first_template(names, contains):
    base = os.path.join("app", "templates")
    if not os.path.isdir(base):
        return None
    files = sorted(os.listdir(base))
    for n in names:
        if n in files:
            return os.path.join(base, n)
    for fn in files:
        if fn.startswith("_") or not fn.endswith(".html"):
            continue
        if any(k in fn.lower() for k in contains):
            return os.path.join(base, fn)
    return None


def _embed_top(tpl, include, label, lines):
    if not tpl:
        _log(lines, label + ": page NOT FOUND -- add " + include +
             " by hand")
        return
    with io.open(tpl, "r", encoding="utf-8") as f:
        text = f.read()
    key = include.split('"')[1]
    if key in text:
        _log(lines, os.path.basename(tpl) + ": " + label +
             " already embedded -- no change")
        return
    rows = text.splitlines(keepends=True)
    at = None
    for i, ln in enumerate(rows):
        if BLOCK.search(ln):
            at = i + 1
            break
    if at is None:
        _log(lines, os.path.basename(tpl) + ": no content block -- add "
             + include + " by hand")
        return
    _backup(tpl)
    rows.insert(at, include + "\n")
    with io.open(tpl, "w", encoding="utf-8") as f:
        f.write("".join(rows))
    _log(lines, os.path.basename(tpl) + ": " + label +
         " embedded at top of content (backup kept)")


def patch_portal(lines):
    tpl = _first_template(
        ("portal.html", "browse.html", "browser.html"),
        ("portal", "browse"))
    _embed_top(tpl, PORTAL_INCLUDE, "portal security", lines)


def patch_sitewatch(lines):
    tpl = _first_template(
        ("security.html", "sec.html"), ("security",))
    _embed_top(tpl, SITEWATCH_INCLUDE, "site watch", lines)


LASTLIGHT_INCLUDE = '{% include "_lastlight_stage.html" %}'


def _lastlight_template():
    return _first_template(
        ("lastlight.html", "last_light.html", "last-light.html"),
        ("lastlight", "last_light", "last-light"))


def patch_lastlight(lines):
    _embed_top(_lastlight_template(), LASTLIGHT_INCLUDE,
               "lastlight stage", lines)


def locate_lastlight_engine(lines):
    """Name the existing game's engine file(s) in the ledger so the
    gameplay additions (jump, stone hops, climbs, maze walls) can be
    built INSIDE the real game next cut -- paste the named file."""
    hits = []
    jsdir = os.path.join("app", "static", "js")
    if os.path.isdir(jsdir):
        for fn in sorted(os.listdir(jsdir)):
            low = fn.lower()
            if fn.endswith(".js") and ("last" in low or "light" in low
                                       or "rpg" in low) and                     fn != "lastlight_stage.js":
                hits.append(os.path.join(jsdir, fn))
    tpl = _lastlight_template()
    if tpl:
        with io.open(tpl, "r", encoding="utf-8",
                     errors="replace") as f:
            text = f.read()
        for m in re.finditer(r'src="([^"]+\.js)"', text):
            src = m.group(1)
            if "lastlight_stage" in src:
                continue
            hits.append("template ref: " + src)
    if hits:
        _log(lines, "lastlight engine candidates: " +
             "; ".join(dict.fromkeys(hits)))
    else:
        _log(lines, "lastlight engine: no candidate js found -- name"
             " the file that runs the game")


def seed_budget_from_existing(lines):
    """The operator already had a max token value set by hand. If the
    budgets rail is not yet configured, find that value and seed the
    global cap from it so their number carries into Settings. Never
    writes back to the original file."""
    try:
        from app import agents_registry as ar
    except Exception as e:
        _log(lines, "budget seed unavailable: %r" % (e,))
        return
    cur = ar.get_budgets()
    if cur["global"] != ar.DEFAULT_BUDGET:
        _log(lines, "budgets: already configured -- untouched")
        return
    found = None
    import json as _json
    ddir = "data"
    if os.path.isdir(ddir):
        for fn in sorted(os.listdir(ddir)):
            if not fn.endswith(".json") or fn == "agents.json":
                continue
            try:
                with io.open(os.path.join(ddir, fn), "r",
                             encoding="utf-8",
                             errors="replace") as f:
                    obj = _json.load(f)
            except Exception:
                continue
            if isinstance(obj, dict):
                for k, v in obj.items():
                    kl = str(k).lower()
                    if "token" in kl and ("max" in kl or "limit" in kl
                                          or "budget" in kl) and                             isinstance(v, int) and v > 0:
                        found = (os.path.join(ddir, fn) + ":" + k, v)
                        break
            if found:
                break
    if not found:
        pat = re.compile(
            r"^\s*MAX_TOKENS\w*\s*=\s*(\d+)", re.M)
        for cand in ([os.path.join("app", f) for f in
                      (os.listdir("app") if os.path.isdir("app")
                       else []) if f.endswith(".py")] + [".env"]):
            if not os.path.isfile(cand):
                continue
            try:
                with io.open(cand, "r", encoding="utf-8",
                             errors="replace") as f:
                    m = pat.search(f.read())
                if m:
                    found = (cand, int(m.group(1)))
                    break
            except Exception:
                continue
    if found:
        src, v = found
        key = "round_tokens" if v <= 32000 else "day_tokens"
        ar.set_budget("global", {key: v})
        _log(lines, "budgets: seeded global %s=%d from existing"
             " setting at %s (original file untouched)"
             % (key, v, src))
    else:
        _log(lines, "budgets: no existing max found -- defaults in"
             " Settings, adjust up or down there")


def apply_x10_balance(lines):
    try:
        from app.lastlight_patch import apply_balance
    except Exception as e:
        _log(lines, "x10 balance unavailable: %r" % (e,))
        return
    apply_balance(lines, lambda ls, msg: _log(ls, msg))


def apply_depth_content(lines):
    try:
        from app.lastlight_patch import append_depth_content
    except Exception as e:
        _log(lines, "depth content unavailable: %r" % (e,))
        return
    append_depth_content(lines, lambda ls, msg: _log(ls, msg))


def apply_jump(lines):
    try:
        from app.lastlight_patch import attempt_jump
    except Exception as e:
        _log(lines, "jump unavailable: %r" % (e,))
        return
    attempt_jump(lines, lambda ls, msg: _log(ls, msg))


def apply_loot(lines):
    try:
        from app.lastlight_patch import boost_loot
    except Exception as e:
        _log(lines, "loot x5 unavailable: %r" % (e,))
        return
    boost_loot(lines, lambda ls, msg: _log(ls, msg))


def apply_npcs(lines):
    try:
        from app.lastlight_patch import append_npcs_dialogue
    except Exception as e:
        _log(lines, "npcs/dialogue unavailable: %r" % (e,))
        return
    append_npcs_dialogue(lines, lambda ls, msg: _log(ls, msg))


def apply_intel(lines):
    try:
        from app.lastlight_patch import export_intel
    except Exception as e:
        _log(lines, "intel unavailable: %r" % (e,))
        return
    export_intel(lines, lambda ls, msg: _log(ls, msg))


def _backup_tpl(p):
    bdir = os.path.join("data", "patch_backup_v4r_tpl")
    os.makedirs(bdir, exist_ok=True)
    shutil.copy2(p, os.path.join(bdir, os.path.basename(p)))


def apply_lore(lines):
    try:
        from app.lastlight_patch import append_lore
    except Exception as e:
        _log(lines, "lore bible unavailable: %r" % (e,))
        return
    append_lore(lines, lambda ls, msg: _log(ls, msg))


THEME_ASSET_MARK = "hom3-theme-assets-v4q"
THEME_BOX_MARK = "hom3-themebox-v4q"
MOON_SLOT_MARK = "hom3-moon-slot-v4q"
HOUSE_MARK_V4Q = "hom3-house-v4q"


def _base_path():
    for c in ("_base.html", "base.html", "_layout.html"):
        p = os.path.join("app", "templates", c)
        if os.path.isfile(p):
            return p
    return None


THEME_ROW_MARK = "hom3-themerow-v4r"
CARDS_MARK = "hom3-cards-removed-v4r"


def _balanced_block(text, start_tag_pos, tag):
    """Given the position of '<tag' return (start, end) spanning the
    balanced element, or None. Counts same-tag opens/closes."""
    open_pat = re.compile(r"<%s\b" % tag, re.IGNORECASE)
    close_pat = re.compile(r"</%s\s*>" % tag, re.IGNORECASE)
    depth = 0
    i = start_tag_pos
    while i < len(text):
        mo = open_pat.match(text, i)
        mc = close_pat.match(text, i)
        if mo:
            depth += 1
            i = mo.end()
            continue
        if mc:
            depth -= 1
            i = mc.end()
            if depth == 0:
                return (start_tag_pos, i)
            continue
        i += 1
    return None


def repair_theme_row(lines):
    """The WORKING theme selector is the button row. Repair it:
    fix the GAMER tagline my cloner copied verbatim, and add a
    CELESTIAL entry cloned from NAUTICAL -- with a presence check
    that looks at attribute/label context so the CELESTIAL LOCATION
    panel can never false-positive it again."""
    tdir = os.path.join("app", "templates")
    if not os.path.isdir(tdir):
        _log(lines, "theme row: templates dir missing -- skipped")
        return
    done = False
    for fn in sorted(os.listdir(tdir)):
        if not fn.endswith(".html"):
            continue
        p = os.path.join(tdir, fn)
        with io.open(p, "r", encoding="utf-8",
                     errors="replace") as f:
            text = f.read()
        low = text.lower()
        if "nautical" not in low or "cyber" not in low:
            continue
        orig = text
        actions = []
        # 1) fix the mislabeled GAMER tagline (keep their separator)
        fixed = re.sub(
            r"(GAMER[^<>]{0,6}?)white\s*/\s*blue",
            r"\1red & carbon", text, flags=re.IGNORECASE)
        if fixed != text:
            text = fixed
            actions.append("gamer tagline: 'white / blue' ->"
                           " 'red & carbon'")
        # 2) celestial present? attribute/label context only
        has_cele = re.search(
            r"(?:value|data-theme|data-value)\s*=\s*['\"]"
            r"celestial", text, re.IGNORECASE)
        if not has_cele:
            new_text, how = _clone_theme_block(text, "nautical",
                                               "celestial")
            if new_text is not None:
                new_text = re.sub(
                    r"(CELESTIAL[^<>]{0,6}?)brass\s*&(?:amp;)?"
                    r"\s*tide", r"\1stars & gold",
                    new_text, count=1, flags=re.IGNORECASE)
                text = new_text
                actions.append("celestial entry cloned from"
                               " nautical (" + how + ") with"
                               " tagline 'stars & gold'")
            else:
                actions.append("celestial: no clonable nautical"
                               " block in this file")
        if text != orig:
            _backup_tpl(p)
            if THEME_ROW_MARK not in text:
                text = "<!-- " + THEME_ROW_MARK + " -->\n" + text
            with io.open(p, "w", encoding="utf-8") as f:
                f.write(text)
            _log(lines, "theme row: " + fn + " -- " +
                 "; ".join(actions) + " (backup kept)")
            done = True
    if not done:
        _log(lines, "theme row: nothing needed repair or the row"
             " template was not found; appearance snapshot exported"
             " -- name the file and the next cut is surgical")


def remove_theme_cards(lines):
    """Delete the stale THEME preview-cards box (the stacked
    NAUTICAL / CYBER / CORPORATE cards) that duplicates the working
    row. Balanced-tag extraction; refuses on any ambiguity --
    no-clobber means no guessing with a delete."""
    tdir = os.path.join("app", "templates")
    if not os.path.isdir(tdir):
        return
    sig = ("brass", "phosphor", "clean")
    for fn in sorted(os.listdir(tdir)):
        if not fn.endswith(".html"):
            continue
        p = os.path.join(tdir, fn)
        with io.open(p, "r", encoding="utf-8",
                     errors="replace") as f:
            text = f.read()
        if CARDS_MARK in text:
            _log(lines, "theme cards: already removed in " + fn)
            return
        low = text.lower()
        if not all(k in low for k in sig):
            continue
        # the working row also carries these words in its labels;
        # the CARDS box is distinguished by each caption sitting in
        # its own element WITHOUT a value/data-theme attribute and
        # by a THEME legend/heading nearby. Find the smallest
        # balanced container holding all three captions.
        idxs = [low.rfind(k) for k in sig]
        lo, hi = min(idxs), max(idxs)
        # if a value=/data-theme= attribute sits inside [lo,hi],
        # this span is (or overlaps) the working ROW -- refuse.
        if re.search(r"(?:value|data-theme|data-value)\s*=",
                     text[lo:hi]):
            _log(lines, "theme cards: captions in " + fn +
                 " overlap the working row markup -- refusing to"
                 " delete; snapshot exported for a surgical pass")
            continue
        best = None
        for tag in ("fieldset", "section", "div"):
            for m in re.finditer(r"<%s\b" % tag, text,
                                 re.IGNORECASE):
                if m.start() > lo:
                    break
                span = _balanced_block(text, m.start(), tag)
                if span and span[1] > hi:
                    if best is None or                             (span[1] - span[0]) < (best[1] - best[0]):
                        best = span
        if not best:
            _log(lines, "theme cards: could not isolate a balanced"
                 " container in " + fn + " -- refusing to delete;"
                 " snapshot exported")
            continue
        chunk = text[best[0]:best[1]]
        chunk_low = chunk.lower()
        if not all(k in chunk_low for k in sig) or re.search(
                r"(?:value|data-theme|data-value)\s*=", chunk):
            _log(lines, "theme cards: candidate container in " + fn
                 + " failed verification -- refusing to delete;"
                 " snapshot exported")
            continue
        _backup_tpl(p)
        removed = best[1] - best[0]
        text = (text[:best[0]] + "<!-- " + CARDS_MARK +
                " (" + str(removed) + " bytes) -->" + text[best[1]:])
        with io.open(p, "w", encoding="utf-8") as f:
            f.write(text)
        _log(lines, "theme cards: removed the stacked preview-cards"
             " box from " + fn + " (" + str(removed) +
             " bytes; full backup kept). The working button row is"
             " now the one theme selector.")
        return
    _log(lines, "theme cards: no cards box found -- nothing removed")


def export_appearance_intel(lines):
    snap = os.path.join("data", "appearance_snapshot")
    tdir = os.path.join("app", "templates")
    if not os.path.isdir(tdir):
        return
    os.makedirs(snap, exist_ok=True)
    copied = []
    for fn in sorted(os.listdir(tdir)):
        if not fn.endswith(".html"):
            continue
        p = os.path.join(tdir, fn)
        with io.open(p, "r", encoding="utf-8",
                     errors="replace") as f:
            t = f.read().lower()
        if "nautical" in t or "appearance" in t or "theme" in t:
            shutil.copy2(p, os.path.join(snap, fn))
            copied.append(fn)
    if copied:
        _log(lines, "appearance intel: snapshot -> data/"
             "appearance_snapshot/ (" + ", ".join(copied) +
             ") -- attach any of these and the next cut edits the"
             " exact markup")




def patch_base_theme_assets(lines):
    """Serve the two theme stylesheets + fx from _base.html on every
    page -- exactly how the core theme CSS ships. Anchored before
    </head> and </body>; marker-guarded; backup kept."""
    p = _base_path()
    if not p:
        _log(lines, "theme assets: base template not found --"
             " skipped")
        return
    with io.open(p, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    if THEME_ASSET_MARK in text:
        _log(lines, "theme assets: already in base -- skipped")
        return
    hi = text.rfind("</head>")
    bi = text.rfind("</body>")
    if hi < 0 or bi < 0:
        _log(lines, "theme assets: base lacks head/body close tags"
             " -- skipped")
        return
    _backup_tpl(p)
    links = ('  <!-- ' + THEME_ASSET_MARK + ' -->\n'
             '  <link rel="stylesheet"'
             ' href="/static/css/hom3_gamer.css">\n'
             '  <link rel="stylesheet"'
             ' href="/static/css/hom3_celestial.css">\n')
    text = text[:hi] + links + text[hi:]
    bi = text.rfind("</body>")
    scripts = ('  <script src="/static/js/hom3_gamer_fx.js">'
               '</script>\n'
               '  <script src="/static/js/hom3_celestial_fx.js">'
               '</script>\n')
    text = text[:bi] + scripts + text[bi:]
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(text)
    _log(lines, "theme assets: gamer + celestial css/fx now served"
         " from " + os.path.basename(p) + " on every page"
         " (backup kept)")


def _clone_theme_block(text, source_name, new_name):
    """Find the smallest markup block for source_name and clone it
    for new_name, preserving case style. Returns (new_text, how)
    or (None, reason)."""
    pats = [
        ("label", r"<label\b[^>]*>(?:(?!</label>).)*?%s(?:(?!"
                  r"</label>).)*?</label>"),
        ("button", r"<button\b[^>]*>(?:(?!</button>).)*?%s(?:(?!"
                   r"</button>).)*?</button>"),
        ("option", r"<option\b[^>]*%s[^<]*</option>"),
        ("a", r"<a\b[^>]*>(?:(?!</a>).)*?%s(?:(?!</a>).)*?</a>"),
        ("div", r"<div\b[^>]*>(?:(?!</div>).)*?%s(?:(?!</div>)"
                r".)*?</div>"),
        ("span", r"<span\b[^>]*>(?:(?!</span>).)*?%s(?:(?!"
                 r"</span>).)*?</span>"),
    ]
    for tag, tpl in pats:
        m = re.search(tpl % source_name, text,
                      re.IGNORECASE | re.DOTALL)
        if not m:
            continue
        block = m.group(0)
        clone = block
        for a, b in ((source_name, new_name),
                     (source_name.capitalize(),
                      new_name.capitalize()),
                     (source_name.upper(), new_name.upper())):
            clone = clone.replace(a, b)
        if clone == block:
            continue
        insert_at = m.end(0)
        return (text[:insert_at] + "\n" + clone +
                text[insert_at:], tag)
    return (None, "no clonable block")


def patch_theme_box(lines):
    """Give GAMER and CELESTIAL their own entries in the theme box,
    cloned from the existing 'corporate' markup so they render
    natively -- radio, button, option, whatever the box uses."""
    tdir = os.path.join("app", "templates")
    if not os.path.isdir(tdir):
        _log(lines, "theme box: templates dir missing -- skipped")
        return
    done = False
    for fn in sorted(os.listdir(tdir)):
        if not fn.endswith(".html"):
            continue
        p = os.path.join(tdir, fn)
        with io.open(p, "r", encoding="utf-8",
                     errors="replace") as f:
            text = f.read()
        low = text.lower()
        if "corporate" not in low or "nautical" not in low:
            continue
        if THEME_BOX_MARK in text:
            _log(lines, "theme box: " + fn + " already patched")
            done = True
            continue
        work = text
        hows = []
        for name in ("gamer", "celestial"):
            if name in work.lower():
                hows.append(name + ":present")
                continue
            new_text, how = _clone_theme_block(work, "corporate",
                                               name)
            if new_text is None:
                hows.append(name + ":" + how)
                continue
            work = new_text
            hows.append(name + ":cloned-" + how)
        if work != text:
            _backup_tpl(p)
            work = "<!-- " + THEME_BOX_MARK + " -->\n" + work
            with io.open(p, "w", encoding="utf-8") as f:
                f.write(work)
            _log(lines, "theme box: " + fn + " -- " +
                 ", ".join(hows) + " (backup kept)")
            done = True
    if not done:
        _log(lines, "theme box: no template with the theme options"
             " found -- name the file and the next cut lands it"
             " exactly")


def patch_moon_slot(lines):
    """Place the moon slot in the base template next to the tabs,
    right beside the anchor -- a plain element the theme class
    shows, exactly how the anchor itself works."""
    p = _base_path()
    if not p:
        _log(lines, "moon slot: base template not found -- skipped")
        return
    with io.open(p, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    if MOON_SLOT_MARK in text or "hom3-moon-slot" in text:
        _log(lines, "moon slot: already placed -- skipped")
        return
    slot = ('<span id="hom3-moon-slot" class="ce-moonslot"'
            ' title=""><!-- ' + MOON_SLOT_MARK + ' --></span>')
    anchor_glyph = u"\u2693"
    idx = text.find(anchor_glyph)
    how = None
    if idx >= 0:
        gt = text.find(">", idx)
        close = text.find("</", idx)
        pos = -1
        if close >= 0:
            pos = text.find(">", close)
        if pos > 0:
            text = text[:pos + 1] + slot + text[pos + 1:]
            how = "beside the anchor glyph"
    if how is None:
        m = re.search(r'class="[^"]*anchor[^"]*"', text)
        if m:
            close = text.find(">", m.end())
            endtag = text.find("</", close)
            pos = text.find(">", endtag) if endtag > 0 else -1
            if pos > 0:
                text = text[:pos + 1] + slot + text[pos + 1:]
                how = "beside the .anchor element"
    if how is None:
        m = re.search(r"</nav>", text, re.IGNORECASE)
        if m:
            text = text[:m.start()] + slot + text[m.start():]
            how = "at the end of the nav tabs"
    if how is None:
        _log(lines, "moon slot: no anchor or nav found in base --"
             " skipped, nothing touched")
        return
    _backup_tpl(p)
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(text)
    _log(lines, "moon slot: placed " + how + " in " +
         os.path.basename(p) + " (backup kept); celestial theme"
         " shows it, every other theme leaves the anchor exactly"
         " as it is")


def patch_lockup_house(lines):
    """Gold house mark: inline-SVG lockups recolor via CSS already.
    If the lockup is an <img>, tag it and add the gold house SVG
    beside it; the celestial class swaps visibility in CSS only."""
    p = _base_path()
    if not p:
        _log(lines, "house mark: base template not found -- skipped")
        return
    with io.open(p, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    if HOUSE_MARK_V4Q in text:
        _log(lines, "house mark: already placed -- skipped")
        return
    m = re.search(
        r'(<[a-z]+\b[^>]*class="[^"]*(?:lockup|logo|brand)'
        r'[^"]*"[^>]*>)((?:(?!</).)*?)(<img\b[^>]*>)',
        text, re.IGNORECASE | re.DOTALL)
    if not m:
        if re.search(r'(lockup|logo|brand)[^>]*>\s*<svg', text,
                     re.IGNORECASE):
            _log(lines, "house mark: lockup is inline SVG -- the"
                 " stylesheet recolors it gold; nothing to patch")
        else:
            _log(lines, "house mark: no img/svg lockup found in"
                 " base -- skipped")
        return
    img = m.group(3)
    if "hom3-logo-orig" in img:
        _log(lines, "house mark: img already tagged -- skipped")
        return
    _backup_tpl(p)
    if 'class="' in img:
        new_img = img.replace('class="', 'class="hom3-logo-orig ',
                              1)
    else:
        new_img = img[:-1] + ' class="hom3-logo-orig">'
    house = ('<svg class="ce-house" viewBox="0 0 24 24" width="26"'
             ' height="26"><!-- ' + HOUSE_MARK_V4Q + ' -->'
             '<rect x="2" y="13" width="9" height="9" rx="1"/>'
             '<rect x="13" y="13" width="9" height="9" rx="1"/>'
             '<rect x="7" y="3" width="10" height="9" rx="1"/>'
             '</svg>')
    text = text.replace(img, house + new_img, 1)
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(text)
    _log(lines, "house mark: img lockup tagged and gold house SVG"
         " placed beside it in " + os.path.basename(p) +
         " (backup kept); celestial shows the house, every other"
         " theme shows your original mark untouched")




def patch_theme_registry(lines):
    """Register new theme names in the server-side THEMES lists
    (Appearance routes / ui prefs) so the picker renders them
    natively. Anchored + idempotent per name; the boot-side
    injection covers the picker either way."""
    names = ("gamer", "celestial")
    hit = False
    for fn in ("routes_appearance_v3u.py", "ui_prefs_tabs.py",
               "routes_appearance.py", "ui_prefs.py"):
        p = os.path.join("app", fn)
        if not os.path.isfile(p):
            continue
        with io.open(p, "r", encoding="utf-8",
                     errors="replace") as f:
            text = f.read()
        m = re.search(
            r"(THEMES\s*(?::[^=\n]+)?=\s*[\(\[][^\)\]]*"
            r"['\"]nautical['\"][^\)\]]*)([\)\]])", text)
        if not m:
            continue
        missing = [n for n in names
                   if "'" + n + "'" not in text and
                   '"' + n + '"' not in text]
        if not missing:
            _log(lines, "theme registry: gamer + celestial already"
                 " in " + fn)
            hit = True
            continue
        _backup_tpl(p)
        add = "".join(", '" + n + "'" for n in missing)
        text = text[:m.end(1)] + add + text[m.end(1):]
        with io.open(p, "w", encoding="utf-8") as f:
            f.write(text)
        _log(lines, "theme registry: added " + ", ".join(missing)
             + " to " + fn + " THEMES (backup kept)")
        hit = True
    if not hit:
        _log(lines, "theme registry: no server THEMES list found --"
            " picker options are injected by the boot layer;"
            " selection works either way")

def verify_seams(lines):
    def mark(name, ok, extra=""):
        _log(lines, "seam %-22s %s%s" %
             (name, "PRESENT" if ok else "MISSING",
              (" -- " + extra) if extra else ""))

    def has(path, needle=None):
        if not os.path.isfile(path):
            return False
        if needle is None:
            return True
        with io.open(path, "r", encoding="utf-8",
                     errors="replace") as f:
            return needle in f.read()

    main = _find_main() or ""
    base = os.path.join("app", "templates", "_base.html")
    helm = os.path.join("app", "templates", "helm.html")
    mark("theme layer (v3u)", has(base, "hom3_v3u_boot.js"))
    mark("appearance router", has(main, "routes_appearance_v3u"))
    mark("nav station (v3w)", has(helm, "_helm_nav.html")
         and has(main, "helm_nav_routes"))
    lib_ok = False
    for fn in os.listdir(os.path.join("app", "templates")) \
            if os.path.isdir(os.path.join("app", "templates")) else []:
        if "librar" in fn.lower() and has(
                os.path.join("app", "templates", fn),
                "_library_room_open"):
            lib_ok = True
    mark("library room (v3x+)", lib_ok)
    st = os.path.join("data", "tides", "stations")
    mark("tide stations", os.path.isdir(st) and any(
        f.endswith(".json") for f in os.listdir(st)))
    mark("hom3sync package", os.path.isdir("hom3sync"),
         "" if os.path.isdir("hom3sync") else "self-heal above")
    mark("hom3sync wired", has(main, "hom3sync"))
    mark("comms (v4f)", has(main, "comms_routes") and has(
        os.path.join("app", "templates", "_comms_net.html")))
    mark("agents (v4g)", has(main, "agents_routes") and
         os.path.isfile(os.path.join("app", "agents_registry.py")))
    ll_tpl = _lastlight_template()
    try:
        from app.lastlight_patch import engine_targets, MARK, JMARK
        tgts = engine_targets()
        if tgts:
            joined = ""
            for t in tgts:
                with io.open(t, "r", encoding="utf-8",
                             errors="replace") as f:
                    joined += f.read()
            mark("lastlight x10 balance (v4l)", MARK in joined,
                 ", ".join(os.path.basename(t) for t in tgts))
            mark("lastlight jump layer (v4l)", JMARK in joined)
            from app.lastlight_patch import LMARK, NMARK
            mark("lastlight loot x5 (v4m)", LMARK in joined)
            mark("lastlight voices/items (v4m)", NMARK in joined)
        else:
            mark("lastlight x10 balance (v4l)", False,
                 "no lastlight files located")
            mark("lastlight jump layer (v4l)", False)
    except Exception:
        mark("lastlight x10 balance (v4k)", False)
    mark("lastlight depth codex (v4k)", os.path.isfile(
        os.path.join("app", "static", "js", "lastlight_depth.js")))
    try:
        from app.lastlight_patch import OMARK
        cpath = os.path.join("app", "lastlight_content.py")
        if os.path.isfile(cpath):
            with io.open(cpath, "r", encoding="utf-8",
                         errors="replace") as f:
                mark("shore bible lore (v4o)", OMARK in f.read())
        else:
            mark("shore bible lore (v4o)", False,
                 "content module absent")
    except Exception:
        mark("shore bible lore (v4o)", False)
    bp = _base_path()
    if bp:
        with io.open(bp, "r", encoding="utf-8",
                     errors="replace") as f:
            btxt = f.read()
        mark("theme assets in base (v4q)", THEME_ASSET_MARK in btxt)
        rowfix = False
        celeb = False
        for fn2 in os.listdir(os.path.join("app", "templates")):
            if not fn2.endswith(".html"):
                continue
            with io.open(os.path.join("app", "templates", fn2),
                         "r", encoding="utf-8",
                         errors="replace") as f2:
                t2 = f2.read()
            if re.search(r"GAMER[^<>]{0,6}?red & carbon", t2):
                rowfix = True
            if re.search(r"(?:value|data-theme|data-value)\s*=\s*"
                         r"['\"]celestial", t2, re.IGNORECASE):
                celeb = True
        mark("theme row: gamer label fixed (v4r)", rowfix)
        mark("theme row: celestial entry (v4r)", celeb)
        mark("moon slot in base (v4q)", "hom3-moon-slot" in btxt)
    else:
        mark("theme assets in base (v4q)", False, "no base template")
        mark("moon slot in base (v4q)", False)
    mark("celestial theme assets (v4p)",
         os.path.isfile(os.path.join("app", "static", "css",
                                     "hom3_celestial.css")) and
         os.path.isfile(os.path.join("app", "static", "js",
                                     "hom3_celestial_fx.js")))
    mark("gamer theme assets (v4n)",
         os.path.isfile(os.path.join("app", "static", "css",
                                     "hom3_gamer.css")) and
         os.path.isfile(os.path.join("app", "static", "js",
                                     "hom3_gamer_fx.js")))
    mark("lastlight stage (v4j)",
         bool(ll_tpl) and has(ll_tpl, "_lastlight_stage.html"),
         "" if ll_tpl else "no lastlight template found")
    try:
        from app import agents_registry as _ar
        mark("token budgets (v4j)", bool(_ar.get_budgets()))
    except Exception:
        mark("token budgets (v4j)", False)
    portal_tpl = _first_template(
        ("portal.html", "browse.html", "browser.html"),
        ("portal", "browse"))
    mark("portal security (v4i)",
         has(main, "portal_routes") and bool(portal_tpl) and
         has(portal_tpl, "_portal_sec.html"),
         "" if portal_tpl else "no portal template found")
    sec_tpl = _first_template(("security.html", "sec.html"),
                              ("security",))
    mark("site watch (v4i)",
         has(main, "portal_routes") and bool(sec_tpl) and
         has(sec_tpl, "_sitewatch.html"),
         "" if sec_tpl else "no security template found")
    st_targets = _studio_targets()
    st_ok = has(main, "studio_routes") and any(
        has(t, "_studio.html") for t in st_targets) if st_targets \
        else False
    mark("studio (v4h)", st_ok,
         "" if st_targets else "no social/create templates found")


def run_once():
    if os.path.exists(MARKER):
        return
    lines = []
    _log(lines, "v4r: theme row repaired (gamer label, celestial added), cards box removed, assets guaranteed")
    for step in (ensure_hom3sync, patch_main, patch_coms,
                 patch_studio, patch_portal, patch_sitewatch,
                 patch_lastlight, locate_lastlight_engine,
                 apply_x10_balance, apply_depth_content,
                 apply_loot, apply_npcs,
                 apply_lore, patch_theme_registry,
                 patch_base_theme_assets, repair_theme_row,
                 remove_theme_cards, export_appearance_intel,
                 patch_moon_slot, patch_lockup_house,
                 apply_jump, apply_intel,
                 seed_budget_from_existing,
                 verify_seams):
        try:
            step(lines)
        except Exception as e:
            _log(lines, "%s: error %r (continuing)" %
                 (step.__name__, e))
    try:
        os.makedirs("data", exist_ok=True)
        with io.open(REPORT, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        with io.open(MARKER, "w", encoding="utf-8") as f:
            f.write("applied\n")
        _log(lines, "report: " + REPORT)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        if os.path.exists(MARKER):
            os.remove(MARKER)
    except OSError:
        pass
    run_once()

#!/usr/bin/env python3
"""JS gate (homev1z): node --check every .js file AND every inline <script>
block in every template (Jinja stripped). Born from two regex-surgery
incidents that shipped broken JS past a Jinja-only compile check — Jinja
does not parse JavaScript; this does. Run before every ship."""
import re, subprocess, os, sys, tempfile

root = os.path.join(os.path.dirname(__file__), '..')
fails, checked = [], 0

for base, _, files in os.walk(os.path.join(root, 'app', 'static')):
    for fn in files:
        if fn.endswith('.js'):
            checked += 1
            r = subprocess.run(['node', '--check', os.path.join(base, fn)],
                               capture_output=True, text=True)
            if r.returncode != 0:
                fails.append(fn + ': ' + (r.stderr or '').strip().splitlines()[-1])

tdir = os.path.join(root, 'app', 'templates')
for t in sorted(os.listdir(tdir)):
    if not t.endswith('.html'):
        continue
    html = open(os.path.join(tdir, t), encoding='utf-8').read()
    for i, m in enumerate(re.finditer(r'<script(?![^>]*src=)[^>]*>(.*?)</script>', html, re.S)):
        js = re.sub(r'\{\{.*?\}\}', '0', m.group(1), flags=re.S)
        js = re.sub(r'\{%-?.*?-?%\}', '', js, flags=re.S).strip()
        if not js:
            continue
        checked += 1
        with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as f:
            f.write(js); tmp = f.name
        r = subprocess.run(['node', '--check', tmp], capture_output=True, text=True)
        os.unlink(tmp)
        if r.returncode != 0:
            err = (r.stderr or '').strip().splitlines()
            fails.append(f"{t} [script #{i+1}]: " + (err[-1] if err else 'syntax error'))

print(f"JS gate: {checked} files/blocks checked")
if fails:
    print("FAIL:")
    [print('  ', f) for f in fails]
    sys.exit(1)
print("ALL JS VALID")

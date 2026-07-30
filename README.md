# HOM3 Desktop

Local-first Privacy and Provenance rooted AI workspace.
Runs on your machine. Nothing phones home.

**License: individuals only.** Personal, noncommercial use by natural
persons — no commercial, organizational, or governmental use. See
[LICENSE](LICENSE) (HOM3 Personal Source License 1.0.0). Customers are
licensed separately under the EULA that ships with the official build.

## Install

Windows:

    git clone https://github.com/onePaulKrause/hom3-desktop.git
    cd hom3-desktop
    powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1

Linux:

    git clone https://github.com/onePaulKrause/hom3-desktop.git
    cd hom3-desktop
    bash scripts/bootstrap.sh

This clone includes the vendored wheelhouse: bootstrap installs offline
by default on windows and linux- nothing downloaded, nothing trusted at install time.
MacOS has no vendored wheels yet and installs online from same pinned versions.
Auditing and prefer PyPI? Delete vendored-wheels/ and bootstrap falls
back to an exact-pinned online install (crcmod builds from the source).
The official build at hom3.org is the same tree signed, SHA-published,
EULA-licensed, and supported with updates.

## Verify

Per-file hashes ship with each tagged release. The sold artifact's SHA
lives at [hom3.org/sha](https://hom3.org/sha) and in the
[umbrella repo](https://github.com/onePaulKrause/Hom3) `/proofs`.


## Provenance

Spec, architecture, and rulings: human. Implementation: builder used an AI
agent constellation in construction, under a gated review process, audited, 
tested, and run-verified by scripts, AI and humans before every release/commit. 
Patent pending.

Part of the [HOM3 line](https://github.com/onePaulKrause/Hom3) · [hom3.org](https://hom3.org)
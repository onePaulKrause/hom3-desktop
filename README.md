# HOM3 Desktop

Local-first Privacy and Provenance rooted AI workspace.
Runs on your machine. Nothing phones home.

**License: individuals only.** Personal, noncommercial use by natural
persons — no commercial, organizational, or governmental use. See
[LICENSE](LICENSE.txt) (HOM3 Personal Source License 1.0.0). Customers are
licensed separately under the EULA that ships with the official build.

## Install

Windows and Linux need 64-bit
[Python 3.12](https://www.python.org/downloads/release/python-31210/).
Everything else is in this repository.

Windows 10 or 11:

    git clone https://github.com/onePaulKrause/hom3-desktop.git
    cd hom3-desktop
    .\HOM3.cmd

Linux (64-bit Intel or AMD, glibc 2.34 or later):

    git clone https://github.com/onePaulKrause/hom3-desktop.git
    cd hom3-desktop
    ./HOM3.sh

The first start sets HOM3 up from the packages in vendored-wheels/, with
nothing downloaded. After that the same command just starts it. Your browser
opens it at a local address, and the first page sets your PIN and your
signing key. [START_HERE.txt](START_HERE.txt) walks you through the rest.

On a Mac the first start needs a network connection: `./HOM3.command`
installs the same pinned versions from PyPI. The bundled packages are for
Windows and Linux.

Auditing, and prefer PyPI? Delete vendored-wheels/ before the first start and
setup installs the exact pins in requirements.lock.txt instead.

The official build at [hom3.org](https://hom3.org) is the same tree with the
EULA and First Mate's speech recognition model added, SHA-published, and
supported with updates.

## Verify

Each release here lists every file of the tree with its SHA-256 in
SHA256SUMS.txt. The official zip's SHA-256 is at
[hom3.org/sha](https://hom3.org/sha) and in the release notes.

## Security

[SECURITY.md](SECURITY.md) says how to report a problem privately and what
HOM3's security claims mean.

## Third-party parts and outside services

HOM3 includes software and data made by others, each under its own license.
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) lists them all, eSpeak NG
(GPL-3.0) among them; its source code is attached to every release. The same
file lists every outside service HOM3 can contact, and when. A new install
starts with AIRGAP on, so HOM3 contacts none of them until you turn it off in
the Security room.

## Good to know

- HOM3 and the HOM3 logo are trademarks of HOM3 Technologies LLC. The licenses
  here give no rights to them.
- HOM3 contains cryptography. Some countries restrict its import, export or
  use, so check the rules where you are.
- The market and trading rooms show public data and your own records. Nothing
  in HOM3 is financial advice.

## Provenance

Spec, architecture, and rulings: human. Implementation: the builder used an AI
agent constellation in construction, under a gated review process, audited,
tested, and run-verified by scripts, AI and humans before every release.
Patent pending.

Part of the [HOM3 line](https://github.com/onePaulKrause/Hom3) · [hom3.org](https://hom3.org)

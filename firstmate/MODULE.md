# First Mate — self-contained module (boundary declaration)

**Status:** bundled with HOME, one download / one install — but a CLEAN
MODULE BOUNDARY, deliberately not welded into the core.

## What this is

The First Mate cyber-head: a native Rust/wgpu avatar (the procedural
"Cybernet Head" shader) that renders a face with five conversation states
(idle / listening / thinking / speaking / error). It is a COSMETIC FACE —
no agent engine, no provenance core, no key handling of its own beyond what
the fm-crypto crate provides for the separate native room.

## The boundary (why it's a module, not core)

This module is bundled today as a cosmetic toggle, but the seam is kept
intentionally clean so it can later be:
- moved under IdentityTrusts,
- metered/licensed separately,
- swapped for an engine-powered version,
all WITHOUT surgery on HOME's agent/provenance core.

Rules that keep the boundary real:
1. **No entanglement with the core.** HOME's Python app launches this module
   as a SEPARATE PROCESS (the native binary). It does not import First Mate
   code into the agent/provenance/chain core, and First Mate does not write
   to HOME's chain or vault. One-way: HOME launches the head; the head is a
   display surface.
2. **Its own license header.** This module carries its own license/ownership
   (separately-licensable under one download). The core's license is
   unaffected by bundling it.
3. **Launch only the known bundled binary.** HOME's launcher
   (`app/firstmate_launch.py`) shells out ONLY to the cybernet-head launch
   path inside this folder — never an arbitrary path. The toggle controls
   whether it auto-launches on start; it defaults OFF (opt-in to the
   delight, never imposed).

## How HOME launches it

- Manual: the dashboard "First Mate" card → launches the head window.
- Auto-on-start: Settings → First Mate → "Launch on start" (default OFF).
- Under the hood: `cargo run -p fm-render --release --bin fm-cybernet-head`
  (via this module's scripts/cybernet.ps1), the native wgpu window.

## Honest constraint

The head is a native Rust/wgpu app — it builds + runs on the operator's box
(needs cargo + a GPU). HOME's launcher integration (the button, the toggle,
the known-path-only guardrail) is testable in HOME's Python suite; the
actual window render validates on the operator's machine.

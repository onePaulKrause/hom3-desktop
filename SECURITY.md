# Security

## Reporting a vulnerability

Please report it privately on GitHub: open this repository's Security tab (newer pages call it
"Security and quality") and choose "Report a vulnerability". Please do not open a public issue
for it.

## What HOM3's security claims mean

- The logbook is tamper-evident, not tamper-proof. Every entry is signed and chained, so a
  change to past entries shows up when the chain is checked. It does not make changes
  impossible.
- HOM3 uses standard, published algorithms: Ed25519, ML-DSA-87, ML-KEM-1024 with ECDH
  P-384, AES-256-GCM and Argon2id come from the Python cryptography and argon2-cffi
  packages; SLH-DSA, and a second ML-DSA check in plain Python, are HOM3's own code. HOM3
  is not a validated module: no part of it has FIPS 140 validation.
- Your PIN encrypts your key files on disk. Anyone who copies your data folder can try PINs
  against that copy at their own speed, so choose a long PIN and keep backups of the data
  folder as private as the keys themselves.
- AIRGAP, in the Security room, makes HOM3's server refuse every connection that is not to
  this machine. It also refuses Ollama's cloud models: HOM3 talks to Ollama on this machine,
  but Ollama passes those prompts on. It does not stop programs HOM3 starts, other apps, or
  your browser on other sites. A hard airgap is your firewall's or your hardware's job.
- A new install starts with AIRGAP on, so nothing goes out before you allow it.
- HOM3 sends no telemetry. The outside services it can contact, and when, are listed in
  THIRD_PARTY_NOTICES.md, section 5.

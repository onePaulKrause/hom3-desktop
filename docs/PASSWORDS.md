HOM3 -- Password & Key Reference v2
================================

CRITICAL DOCUMENT: Print this. Sign and date the bottom. Seal one copy
in each of your custody locations alongside the Shamir shares. Keep one
master copy in your primary safe with the BIP39 mnemonic paper.

This document does NOT contain any of your secrets. It explains what
each secret is, where it lives, and what it locks. The secrets
themselves go on separate paper at the ceremony.

NOTE ON QUICK PROVISION: if you set up with the default quick-provision
path, your device key was generated fresh and Layers 0 and 0b (master
mnemonic + Shamir shares) may not exist yet on your install. This
document describes the full architecture; you can graduate to the full
ceremony any time.

================================================================
LAYER 0 -- THE BIP39 MASTER MNEMONIC (24 words, paper-only)
================================================================

WHAT IT IS
  24 English words from the BIP39 wordlist. Represents 256 bits of
  entropy. The seed of everything in HOM3.

WHERE IT LIVES
  On paper only, in your primary safe. Never on any computer screen
  again after the ceremony. The ceremony script overwrites it in
  memory before exit and tells you to close the terminal to clear
  scrollback.

WHAT IT LOCKS / UNLOCKS
  - Every device sub-key for every HOM3 node you'll ever own
  - All future encryption keys derived from it
  - PIN reset (the master mnemonic is the escape hatch if you forget
    a PIN)

LOSS CONSEQUENCES
  If you lose this AND your Shamir shares: every encrypted asset in
  HOM3 becomes unrecoverable. Plan accordingly.

ROTATION
  This should never need rotation under normal use. If you suspect
  compromise, you generate a new mnemonic and migrate every encrypted
  asset to the new chain. A multi-day operation.

================================================================
LAYER 0b -- SLIP-39 SHAMIR SHARES (5 sets of 20 words, paper-only)
================================================================

WHAT THEY ARE
  Five share-mnemonics. Any 3 of the 5 mathematically reconstruct
  your master mnemonic. 2 or fewer reveal NOTHING (this is a
  cryptographic guarantee, not just "hard to crack").

WHERE THEY LIVE
  Separate physical locations. Suggested:
    - Share 1: primary safe at home
    - Share 2: bank safety deposit box
    - Share 3: trusted family member's safe (different city)
    - Share 4: attorney / inheritance planner
    - Share 5: secondary safe / second trusted location

WHAT THEY UNLOCK
  Same as the master mnemonic -- possession of 3 shares = possession
  of the master. This is the inheritance and disaster-recovery path.

LOSS CONSEQUENCES
  Losing 1 or 2 shares: no impact on security or recoverability.
  Losing 3+ shares AND the master: unrecoverable. Same as Layer 0.

ROTATION
  If a share is suspected compromised but the master is safe, you can
  generate a new 3-of-5 split from the master and burn the old shares.
  If 3 shares are stolen, your master is fully compromised -- you must
  generate a new master and migrate everything.

================================================================
LAYER 1 -- DEVICE SUB-KEY (PIN-encrypted, OS-vendor-independent)
================================================================

WHAT IT IS
  An Ed25519 keypair derived from your master mnemonic at the BIP32
  path: m / 0x484F4D45' / 0' / 0'  ('HOME' / device-0 / signing)

WHERE IT LIVES
  Encrypted at rest by HOM3 itself, using Argon2id key derivation from
  your PIN, with AES-256-GCM authenticated encryption. Stored as a
  single self-describing file at data/device-0-0-v1.enc (with the
  salt next to it at data/device-0-0-v1.salt).

  Cross-platform by design: identical bytes unlock on Windows, macOS,
  Linux, and future ARM targets. No OS vendor (Microsoft, Apple, any
  Linux distro) holds any part of the key material. The encrypted
  blob can be carried on a USB stick to any fresh install with this
  code and the same PIN -- proven by the portability ("boat
  scenario") verification during development, and rehearsable on
  your own hardware (see CEREMONY_REHEARSAL, step 6).

WHAT IT LOCKS
  Signing authority for this device's Logbook chain. Every
  consequential event (snapshot, kill switch, secret rotation, pick,
  trade, opportunity, peer, wallet) gets signed with this key. The
  signature proves "this event came from this device, in this order,
  with this prev-hash."

WHAT IT DOES NOT PROTECT
  - Read access to the Logbook chain (anyone with file access can
    read events; the chain is auditable by design)
  - Read access to your data/ directory
  - The app UI itself (that's Layer 2's job)

LOSS / COMPROMISE
  If the .enc file is stolen but the PIN is unknown: the attacker has
  encrypted bytes only. Argon2id makes brute-force on a strong PIN
  computationally infeasible. Choose a long passphrase (four random
  words beats most random short strings).

  If the device itself is compromised AND the PIN is captured: rotate
  immediately with scripts/rotate_keys.py. The old key signs a
  key-rotation/v1 event declaring handoff to the new key. All future
  events sign with the new key. Old events remain valid in chain
  history; the attacker cannot forge new history.

  If you lose access to the file but still have the master mnemonic:
  re-run scripts/setup_keys.py --recover with your Shamir shares
  (or just the mnemonic, depending on your custody choice). Same key
  regenerated, same PIN works, chain history unbroken.

ROTATION
  Run scripts/rotate_keys.py whenever you want a fresh device key.
  The script archives the old .enc + .salt files to data/key-archive/,
  emits the handoff events, and stores the new key. After verifying
  the new chain works, run scripts/burn_old_keys.py --archive <path>
  to securely destroy the archived old files.

================================================================
LAYER 2 -- PIN: home  (set with setup_pin.py)
================================================================

WHAT IT IS
  A passphrase you type (4-64 characters). Argon2id hashes it with
  64 MB of memory-hard work; the result gates session unlock.

WHERE IT LIVES
  Only in your head. The Argon2id hash + salt are stored in
  data/logbook.db under pin_records. The PIN itself is never stored.

WHAT IT LOCKS
  Top-level HOM3 access. Without entering this PIN, the Office room
  UI refuses to serve. This is your "someone walked up to my unlocked
  laptop" gate.

RATE LIMITING
  5 wrong attempts -> 30-second lockout.
  Continued failures -> exponential backoff (1 min, 2 min, ...).
  3 lockout cycles in an hour -> an alert event in your chain.

LOSS CONSEQUENCES
  Forgotten PIN: reset via the master mnemonic (Layer 0) or a 3-of-5
  Shamir reconstruction. No PIN-recovery email, no "forgot password"
  link. Sovereignty means the escape hatch is your cold paper.

ROTATION
  Run `python scripts/setup_pin.py --change home` any time. Old PIN
  required to change. After a successful change, the old PIN no
  longer works.

PIN SELECTION GUIDANCE
  - Long > complex. A four-word passphrase from your head is stronger
    than "P@ssw0rd!" with the same characters.
  - Don't reuse this PIN anywhere else.
  - Don't write it down unless you have a sealed-paper system you
    trust (the Shamir custody discipline can absorb a PIN paper too).

================================================================
LAYER 2b -- PIN: room:office  (set with setup_pin.py)
================================================================

WHAT IT IS
  A second PIN, independent of the `home` PIN, scoped to the Office
  room specifically. Different Argon2id hash, different rate limit
  counter.

WHERE IT LIVES
  Same as the `home` PIN -- Argon2id hash + salt in pin_records, the
  PIN itself only in your head.

WHAT IT LOCKS
  Destructive Office-room actions:
    - Kill switch (graceful + hard)
    - Settings changes
    - Secret rotation, deletion, reveal
    - Manual trade resolution

  Even if someone got past your `home` PIN (or you left it unlocked),
  they still need this one to do anything that mutates the system.

RATE LIMITING
  Same as the `home` PIN, but an independent counter. Lockout on
  `home` doesn't lock `room:office` and vice versa.

LOSS CONSEQUENCES
  Same recovery path as the `home` PIN: master mnemonic.

PIN SELECTION
  Should be DIFFERENT from your `home` PIN. The whole point of two
  scopes is that compromise of one doesn't compromise the other.

================================================================
LAYER 3 -- SECRETS VAULT MASTER KEY (.env file)
================================================================

WHAT IT IS
  The AES-256-GCM key used to encrypt the contents of data/secrets.db
  (the secrets vault).

WHERE IT LIVES
  In .env at the HOM3 folder root (a text file), generated on first
  run from strong local randomness.

WHAT IT LOCKS
  The plaintext of every secret you've stored in the vault (API keys,
  passwords, etc). Without .env, secrets.db is encrypted blobs.

LOSS CONSEQUENCES
  Lose .env -> all stored secrets become unrecoverable. HOM3
  continues to function, but you'll need to re-add each secret.

ROTATION
  Vault master-key rotation is not yet included. When added, it ships
  as a key-derivation upgrade path.

BACKUP DISCIPLINE
  Back up .env to sealed paper or encrypted offline storage. Treat
  it with the same care as the BIP39 mnemonic, scaled to what it
  unlocks (which is much less -- only your stored secrets, not the
  whole sovereignty chain).

================================================================
FUTURE LAYERS (reserved, not yet active)
================================================================

The architecture reserves further layers:

  - Vault hardware-wallet PIN (future) -- gate for connecting to
    hardware signing devices
  - Mesh radio key (future) -- separate key for LoRa peer auth
  - Inheritance key / dead-chain detection (future)

Each future layer follows the same discipline: rate-limited, scoped,
master-mnemonic recoverable, never stored in plaintext.

================================================================
SUMMARY TABLE
================================================================

  Layer  Name              Lives in             Locks
  -----  ----------------- -------------------- ----------------------
  0      Master mnemonic   Paper (your safe)    Everything
  0b     Shamir shares     Paper (custody)      Recovery of master
  1      Device sub-key    data/ (.enc + .salt) Chain signing, device 0
  2      PIN: home         Your head            Front-door UI access
  2b     PIN: room:office  Your head            Destructive actions
  3      Vault key (.env)  HOM3 folder root     Secrets vault

================================================================
ANNOTATIONS -- operator notes
================================================================

Date of ceremony:     ____________________________________

Master mnemonic location:
  ______________________________________________________

Shamir share 1 location:
  ______________________________________________________
Shamir share 2 location:
  ______________________________________________________
Shamir share 3 location:
  ______________________________________________________
Shamir share 4 location:
  ______________________________________________________
Shamir share 5 location:
  ______________________________________________________

PIN: home -- hint only (NOT the PIN):
  ______________________________________________________

PIN: room:office -- hint only (NOT the PIN):
  ______________________________________________________

Vault master key (.env) backup location:
  ______________________________________________________

Operator signature:    ____________________________________

================================================================
END OF DOCUMENT
================================================================

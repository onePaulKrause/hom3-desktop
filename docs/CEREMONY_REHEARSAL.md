# HOM3 -- Ceremony Rehearsal Procedure


**Lifecycle:** rehearse in isolation BEFORE production. Do not skip.

The ceremony is irreversible once paper is generated and custodied.
Rehearsing end-to-end in a separate test folder verifies the codepath
works on your actual hardware before producing real cryptographic
material. Quick-provision users: this applies when you graduate to the
full ceremony.

Command note: examples use `python`. On Windows that means
`.\\.venv\\Scripts\\python.exe`, on Mac/Linux `./.venv/bin/python`, run
from inside the test folder.

\---

## Pre-rehearsal checklist

* Your real HOM3 install is untouched and running normally as fallback
* Printed copy of PASSWORDS.md in hand
* Paper and pen ready (you'll write \~124 words: 24 master + 5 shares
of 20)
* 45 uninterrupted minutes blocked
* No video calls, no screen sharing, no recording software running
* If your zip includes vendored-wheels, no network is needed;
otherwise confirm you can reach pypi.org

If any of these are missing, stop. Rehearse later.

\---

## The 10-step rehearsal procedure

### Step 1 -- Create a fresh test folder

Separate from your real install, so rehearsal can never write to
production. Extract your HOM3 zip into a new folder (for example
`HOM3-test` on your Desktop). Verify `app/version.py` exists inside
it before continuing.

### Step 2 -- Bootstrap the test install

Run the launcher for your platform once inside the test folder and
let first-run setup finish, then stop it. Setup completing cleanly =
ready. Anything else = stop and resolve what it reported.

### Step 3 -- Pre-flight check

Verify each ceremony script's preconditions without running them:

```
python scripts/setup\_keys.py --check-only
python scripts/setup\_pin.py  --check-only
```

Both should print `OK  env + DB ready`. Anything else = stop.

### Step 4 -- Run the ceremony

The real ceremony, in the test folder. This produces a real master
mnemonic, real Shamir shares, a real device sub-key. You write the
words on paper. **In rehearsal, you burn these papers at the end** --
the rehearsal master is not your production master.

```
python scripts/setup\_keys.py
```

The script will:

1. Ask if PASSWORDS.md is printed (type `printed` to continue)
2. Prompt for your PIN (entered twice)
3. Generate the 24-word BIP39 master mnemonic -- write on paper
4. Generate 5 SLIP-39 Shamir shares -- write each on paper
5. Derive the device sub-key
6. Encrypt the sub-key with Argon2id(PIN, salt) -> AES-256-GCM
7. Write `data/device-0-0-v1.enc` + `data/device-0-0-v1.salt`
8. Emit a `device/v1` event signed by the new sub-key

### Step 5 -- Optional: room:office PIN

For the destructive-actions gate. Separate from the front-door PIN.

```
python scripts/setup\_pin.py --scope room:office
```

### Step 6 -- Portability check on your actual hardware

The "boat scenario": prove the encrypted key files are portable, on
your machine, not just in theory. Copy the two files somewhere else,
as if transferring by USB stick:

```
data/device-0-0-v1.enc   ->  a second test folder
data/device-0-0-v1.salt  ->  the same second folder
```

Then decrypt from the copied location with the SAME PIN:

```
python -c "
from pathlib import Path
from app.keystore import FileKeyStore
import getpass
ks = FileKeyStore(base\_dir=Path(r'<path-to-second-folder>'))
pin = getpass.getpass('PIN to verify boat scenario: ')
recovered = ks.retrieve('device/0/0/v1', pin)
print(f'OK  recovered {len(recovered)} bytes -- boat scenario verified')
"
```

Run it from inside the test install folder so `app` imports. `OK recovered 32 bytes` = the encrypted file is portable across locations
on your hardware.

### Step 7 -- Test event emission

Launch the test install with its launcher and confirm chain signing
works: unlock in the Logbook Shelf with your PIN -- the chip should
flip to CHAIN LIVE. Then take a test snapshot with the snapshot
script in `scripts/` and verify:

```
python scripts/verify\_chain.py
```

### Step 8 -- Rehearse key rotation

Don't ship the rotation, just verify the codepath works:

```
python scripts/rotate\_keys.py
```

Type `rotate` when prompted, enter your current PIN, type the master
mnemonic from your rehearsal paper, choose keep-PIN. It confirms:
`key-rotation/v1` (signed by the OLD key) + `device/v1` (signed by
the NEW key). Then verify the chain again:

```
python scripts/verify\_chain.py
```

It should still pass -- old events verify against the old pubkey, new
events against the new.

### Step 9 -- Rehearse secure burn (DRY RUN ONLY)

```
python scripts/burn\_old\_keys.py --archive data/key-archive/<newest> --dry-run
```

Do NOT run without `--dry-run` during rehearsal. The real burn
happens only in production, after production rotation is verified
live.

### Step 10 -- Tear down the rehearsal

1. Stop the running test install.
2. **Burn the rehearsal paper (literal fire).** The 24-word master +
5 shares you wrote down DURING THIS REHEARSAL are not your
production secrets. They must be destroyed.
3. Delete both test folders.

\---

## After successful rehearsal

You now have empirical confidence that:

* The install path works on your machine
* Bootstrap is clean
* The ceremony script runs end-to-end without crashes
* The encrypted key files are portable on your hardware
* The chain emits and verifies
* Rotation works
* Secure-delete works

Schedule a **separate dedicated session** for the production
ceremony. Use this same procedure, with three changes:

* Target: your real HOM3 install
* The paper you produce is real and goes to physical custody
(NOT burned)
* Every share goes to its designated custody location per your
custody plan in PASSWORDS.md -- and stays in your possession until
physically delivered

\---

## What to do if rehearsal fails

Stop. Do not attempt the production ceremony.

* **Bootstrap fails:** check Python version, disk space, and (if your
zip has no vendored-wheels) network reachability
* **Ceremony script crashes:** capture the full error before closing
the terminal
* **Boat scenario fails:** a portability regression -- record it; do
not proceed
* **Chain verify fails:** a chain-integrity issue -- record it; do
not proceed
* **Rotation fails:** the rotation flow needs work -- do not rehearse
production

The production ceremony only proceeds after a fully-green rehearsal.


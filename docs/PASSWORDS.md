HOM3 -- Password & Key Reference
================================

Print this. It says what each secret in HOM3 is, where it lives, what it
locks, and what to do when one is lost. It contains none of your secrets.
Those go on separate paper, and the last page has room to note where you
keep each one.

Commands below run in a terminal in the HOM3 folder. They use HOM3's own
Python: write  .\.venv\Scripts\python.exe  on Windows, or
./.venv/bin/python  on macOS and Linux, where a command says  python .

IN SHORT
  - Your 24 WORDS rebuild your signing key. Paper only.
  - Your OFFICE PIN opens HOM3 and unlocks the keys on this machine.
  - The two are not interchangeable. Lose the PIN and the words can reset
    it, but what the vault key locks stays closed: the secrets in the
    vault, and pictures, sound and video in the Library. Lose the words and
    HOM3 keeps working, but you cannot rebuild the key elsewhere: replace
    it in Settings > SIGNING KEY and write down the new words.

================================================================
1. THE 24 WORDS (paper only)
================================================================

WHAT THEY ARE
  24 English words from the BIP39 list, shown once when the signing key is
  made, on HOM3's first page or at a terminal. HOM3 asks for four of them
  back before it writes anything, and never stores them.

WHAT THEY REBUILD
  This device's signing key in full: both signatures (Ed25519 and
  ML-DSA-87), the message key other devices seal to, and the certificate
  that ties them together.

WHAT THEY DO NOT REBUILD
  Your data, and the secrets in your vault. Those need a backup and a PIN.

IF SOMEONE ELSE SEES THEM
  They can make your signing key. Replace it: Settings > SIGNING KEY >
  "replace signing key...". You get 24 new words.

IF YOU LOSE THEM
  Nothing stops working. Replace the key the same way while you still can,
  so that you have words again.

================================================================
2. SHAMIR SHARES (optional, paper only, made at a terminal)
================================================================

WHAT THEY ARE
  The 24 words split into five shares of 33 words each. Any three of the
  five give back your 24 words' key. Two or fewer reveal nothing.

HOW TO MAKE THEM
  With a new key:         python scripts/setup_keys.py
  From words you have:    python scripts/setup_keys.py --reshare
  HOM3 checks that the shares give back your key before it shows them.
  After --reshare, destroy the set it replaces.

WHERE TO KEEP THEM
  In separate places, for example: your safe, a bank deposit box, a
  relative in another city, an attorney, a second trusted place.

IF YOU LOSE SOME
  One or two: nothing is lost, and --reshare makes a fresh set.
  Three or more fall into the wrong hands: treat the 24 words as seen.

================================================================
3. THE SIGNING KEY (files on this machine, locked by a PIN)
================================================================

WHAT IT IS
  The key that signs every logbook entry. It is made from the 24 words at
  the path m / 0x484F4D45' / 0' / 0'  ('HOME' / device 0 / signing).

WHERE IT LIVES
  In the data folder, in files whose names start with  device-0- . They
  are encrypted with AES-256-GCM under a key made from your PIN with
  Argon2id. No operating system or account holds any part of them. Copied
  to another machine with this version of HOM3, they open with the same
  PIN.

WHAT IT DOES NOT PROTECT
  Reading. The logbook is meant to be checked, so anyone with your data
  folder can read it. Use disk encryption for that.

IF THE FILES ARE STOLEN
  Whoever has them can try PINs at their own speed. A long PIN is what
  stops them. Replace the key: Settings > SIGNING KEY.

TO REPLACE IT
  Settings > SIGNING KEY > "replace signing key...". The old key signs the
  handoff, then it is revoked in your logbook and its files are kept in
  data/key-archive/. Old entries stay valid. When the logbook checks out
  with the new key (python scripts/verify_chain.py), destroy the old files:
    python scripts/burn_old_keys.py --archive data/key-archive/<folder>

TO REBUILD IT (a lost file, a new machine with your data folder)
  From the words:   python scripts/setup_keys.py --recover --shamir-mode none
  From the shares:  python scripts/setup_keys.py --recover
  Both show the key first, and stop if it is not the one your logbook
  signs with.

================================================================
4. THE OFFICE PIN (in your head)
================================================================

WHAT IT IS
  Six to 64 characters. Four random words beat a short code with symbols.
  Don't use it anywhere else.

WHAT IT LOCKS
  - The door: no page opens without it.
  - The signing key's files.
  - The vault key (section 5).

HOW IT IS KEPT
  HOM3 stores only an Argon2id hash of it, in data/logbook.db.

WRONG TRIES
  After five wrong tries HOM3 waits 30 seconds, and twice as long after
  every further one, up to an hour.

TO CHANGE IT
  Settings > OFFICE PIN. The keys it locks move to the new PIN with it.
  At a terminal:  python scripts/setup_pin.py --change

IF YOU FORGET IT
  There is no reset e-mail. Your 24 words set a new one:
    python scripts/setup_pin.py --reset-with-master
    python scripts/setup_keys.py --recover --shamir-mode none
  The first gives the door a new PIN. The second makes the signing key's
  files again under it. The vault key stays locked under the forgotten
  PIN, and with it the secrets in the vault and the pictures, sound and
  video in the Library. To use the vault again:
    1. Stop HOM3 and copy the data folder to a safe place. If the old PIN
       comes back to you, that copy still opens with it.
    2. Start HOM3 and delete the old secrets in Settings > SECRETS VAULT.
    3. Stop HOM3 and move vault-0-v1.enc and vault-0-v1.salt out of the
       folder data/keys.
    4. Start HOM3 and sign in. It makes a new vault key. Add your secrets
       again.

OTHER PINS
  - A key made at a terminal has the PIN you gave it there. If it is not
    the office PIN, HOM3 asks for it when it needs to sign.
  - Rooms such as Library, Vault and Comms can have a PIN of their own:
    Settings > PER-ROOM PIN. They close a room. They encrypt nothing.

================================================================
5. THE VAULT KEY (file on this machine, locked by the office PIN)
================================================================

WHAT IT IS
  A random key that encrypts every secret you store in Settings > SECRETS
  VAULT, and the pictures, sound and video you put in the Library.

WHERE IT LIVES
  data/keys/vault-0-v1.enc and .salt, locked by your office PIN. The
  secrets are in data/secrets.db.

IF YOU LOSE IT
  What it locked cannot be opened again. A backup of the data folder
  has both the key and the secrets, and opens with the PIN you had then.

================================================================
6. AI PROVIDER KEYS (.env, plain text)
================================================================

  Keys you type on HOM3's first page are saved in the file .env in the
  HOM3 folder, in plain text, so that HOM3 can use them at start. Anyone
  who can read your files can read them. HOM3's own backups in
  data/backups hold copies of .env too. Leave the keys out if that does not
  suit you, and revoke them at the provider if the machine is lost.

================================================================
7. BACKUPS
================================================================

  THE DATA FOLDER
    Stop HOM3 and copy the data folder. That is everything HOM3 records.
    Add .env if you use it.

  THE RECOVERY BLOB
    Security room: one file with HOM3's records, settings and locked keys,
    encrypted with a passphrase you choose there. It is not your PIN: note
    a hint for both. Pictures, sound, video and .env are not in it.
    Restoring unpacks it in data/restore_staged/ and you move the files
    into place.

  Keep every copy as private as the machine itself.

================================================================
SUMMARY
================================================================

  Secret             Lives                      Opens or rebuilds
  -----------------  -------------------------  ----------------------
  24 words           paper                      the signing key
  Shamir shares      paper, five places         the 24 words' key
  Signing key        data/device-0-*            signs the logbook
  Office PIN         your head                  door, signing key, vault
  Vault key          data/keys/                 secrets, Library media
  AI provider keys   .env, plain text           those providers
  Blob passphrase    your head or paper         the recovery blob

================================================================
MY NOTES
================================================================

Date of ceremony:     ____________________________________

Device pubkey (first 16 characters):  ____________________

24 words are kept at:
  ______________________________________________________

Shamir share 1:  ______________________________________
Shamir share 2:  ______________________________________
Shamir share 3:  ______________________________________
Shamir share 4:  ______________________________________
Shamir share 5:  ______________________________________

Office PIN -- hint only (NOT the PIN):
  ______________________________________________________

Recovery blob is kept at:
  ______________________________________________________

Recovery blob passphrase -- hint only:
  ______________________________________________________

Signature:            ____________________________________

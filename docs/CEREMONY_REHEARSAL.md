# HOM3 -- Key Ceremony with Paper Shares

HOM3's first page makes your signing key and shows you 24 words. For most
people that is the whole ceremony, and this guide is not needed.

Use this guide if you want those 24 words split into five paper shares, so
that any three of them can rebuild the key. It is done at a terminal. You
practice it first in a test copy of HOM3, then do it once for real.

## Before you start

- PASSWORDS.md, printed
- Paper and pen: you will write 189 words (24 words, and five shares of 33)
- 45 quiet minutes, with no video call, screen sharing or recording running

Commands below are for a terminal opened in the test folder. Use HOM3's own
Python:

| System | Write this where it says `python` |
|---|---|
| Windows | `.\.venv\Scripts\python.exe` |
| macOS, Linux | `./.venv/bin/python` |

## Part 1 -- Practice in a test copy

### Step 1. Make a test copy

Unzip HOM3 into a new folder, for example `HOM3-test` on your Desktop. Your
real HOM3 is not touched by anything in this part.

Start the launcher in the test folder and let setup finish. Then close its
window. Do not set a PIN there yet.

### Step 2. Check that it is ready

```
python scripts/setup_keys.py --check-only
python scripts/setup_pin.py --check-only
```

Both print a line that starts with `OK`. If not, stop and fix what they say.

### Step 3. Run the ceremony

```
python scripts/setup_keys.py
```

It takes you through this, in order:

1. Asks whether PASSWORDS.md is printed. Type `printed`.
2. Asks whether to skip Shamir. Press Enter to keep the shares.
3. Asks for a PIN, twice. Use the one you will use as the office PIN.
4. Shows the 24 words. Write them down, then type `ready`.
5. Asks for four of them back.
6. Shows the five shares. Write each on its own paper.
7. Makes the signing key, locks its files with the PIN, and signs the first
   logbook entry.

At the end it shows the device pubkey. Write down its first 16 characters.

### Step 4. Set the office PIN and look

Start the launcher. On the first page accept the license and set the same
PIN. The page then says that this device has a signing key. Open the
Dashboard, unlock, and look for CHAIN LIVE on the Logbook Shelf.

Close the launcher's window again.

### Step 5. Prove that the shares work

Move the key's files out of the way and rebuild them from three shares. On
Windows:

```
mkdir hold
move data\device-0-* hold
```

On macOS and Linux:

```
mkdir hold
mv data/device-0-* hold/
```

Then:

```
python scripts/setup_keys.py --recover
```

Type any three of the five shares, each on one line, and press Enter on an
empty line. What you type stays hidden. It must say `This is the key this logbook signs with.` Give it
the same PIN as before.

### Step 6. Check the logbook

```
python scripts/verify_chain.py
```

It must say `chain verified`.

### Step 7. Clear up

1. Burn the practice paper. It belongs to the test copy only.
2. Delete the test folder.

## Part 2 -- For real

Do steps 2 to 4 and step 6 in your real HOM3 folder, before it has a signing
key. Put the paper where PASSWORDS.md says you will keep it.

If your real HOM3 already has a signing key from its first page, you do not
need a new one. Make shares from the 24 words you wrote down:

```
python scripts/setup_keys.py --reshare
```

## If something goes wrong

- **Setup does not finish:** the message says what is missing. Close the
  window, fix it, and start the launcher again.
- **`--recover` says the key is not the one this logbook signs with:** a share
  or a word is from another set. The 24 words rebuild the key too:
  `--recover --shamir-mode none`.
- **`verify_chain.py` says CHAIN BROKEN:** stop using that copy and keep it as
  it is. SECURITY.md says how to report it.

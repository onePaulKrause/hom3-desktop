# Connect Your Radio

HOM3 can announce its presence to other HOM3 nodes over a long-range LoRa
mesh -- no internet, no accounts, no cell service. You supply a small USB
radio running Meshtastic firmware. This guide gets you from "radio in a box"
to "presence flowing" in a few minutes.

## Two safety rules -- read these first

1. **Attach the antenna before you transmit.** The radio's transmit chip
   can be damaged if it transmits with no antenna attached. Always screw
   the antenna on first.
2. **Your region must match your country.** LoRa uses radio bands that
   differ by country (915 MHz in the US, 868 MHz in the EU, and so on).
   Transmitting on the wrong band is illegal. You set this once with the
   Meshtastic app or CLI (below). HOM3 refuses to broadcast until it's set.

## What you need

- Any Meshtastic-firmware radio with a USB serial port (the bench reference
  is a Heltec WiFi LoRa 32 V3, but any Meshtastic serial device works).
- The correct antenna for your country's band, attached.
- A USB cable that carries data (not a charge-only cable).

## Is your radio already running Meshtastic?

Boards often ship with the manufacturer's demo firmware, not Meshtastic. A
demo build usually shows a splash screen, scans for WiFi, then goes to sleep
-- and a sleeping board will NOT answer the flasher, which is the most common
reason flashing "doesn't work." If your radio is new, assume it needs
flashing.

## One-time radio setup (with Meshtastic's own tools)

HOM3 does not configure your radio -- that's the radio's own job, and keeping
it that way keeps HOM3 lean and vendor-neutral. Using the official
Meshtastic app (phone) or CLI (computer), once:

### Flashing Meshtastic firmware

1. Open flasher.meshtastic.org in Chrome or Edge, in a tab of its OWN. Close
   every other Meshtastic tab -- a browser tab holds the USB port
   exclusively until that tab is CLOSED.
2. **Put the board in download mode by hand.** This fixes almost every failed
   flash: hold **BOOT** (Heltec labels it **PRG**), tap **RESET** (**RST**),
   then release BOOT. The screen goes dark and stays dark -- correct. The
   chip is now in its ROM bootloader, which never sleeps and always answers.
3. Click Connect, choose the serial port, and pick your board model by hand
   rather than trusting auto-detect.
4. The firmware version list stays greyed out until the flasher has actually
   talked to the board. Can't select a version? The connection hasn't
   succeeded -- go back to step 2.
5. Choose a current stable 2.x release and erase flash + install. If it warns
   about backing up keys: that only matters for a radio already in use on
   someone's mesh. A new or demo-firmware board has nothing to save.
6. When it finishes, tap RST once. **Write down the firmware version.**

### Settings (Meshtastic app or web client)

1. **Set your region** to your country. The single most important step. Until
   it's set the radio's own firmware refuses to transmit, and so does HOM3.
2. **Turn MQTT off.** MQTT is an internet uplink. HOM3 is carrier-free and
   refuses to broadcast while MQTT is on.
3. **Turn WiFi off** (Config > Network). Same reason -- a network path off
   the mesh. HOM3 refuses to broadcast while it's on.
4. Press **Save**. Settings do nothing until written to the radio; wait for
   the "unsaved changes" indicator to clear.

## Plug in and connect

**Close every Meshtastic browser tab first.** The flasher and the web client
each hold the serial port until their TAB closes. HOM3 cannot open a port
another program owns.

### Windows
- Plug in the radio. Windows assigns it a COM port (e.g. `COM4`).
- If it isn't recognized, install the USB serial driver for your board's
  chip (CP210x for Heltec, or CH9102/CH340 for others) -- a quick search for
  your board plus "driver" finds it.
- In HOM3: **Comms -> Radio -> Connect.** HOM3 suggests the likely port;
  pick a different one if the suggestion is wrong.

### macOS
- Plug in the radio. It appears as `/dev/cu.usbserial-...` or `/dev/cu.SLAB...`.
- Recent macOS needs no driver for most boards. If yours isn't seen, install
  the CP210x/CH34x driver for your chip.
- In HOM3: **Comms -> Radio -> Connect.**

### Linux
- Plug in the radio. It appears as `/dev/ttyUSB0` or `/dev/ttyACM0`.
- Add yourself to the serial group so you can open the port without root:
  `sudo usermod -aG dialout $USER`, then log out and back in.
- In HOM3: **Comms -> Radio -> Connect.**

## Turn on presence

1. After Connect, the status card shows your node id, firmware, region, and
   an MQTT check. If region says "not set" or MQTT says "on", fix it with the
   Meshtastic tools above -- HOM3 tells you exactly which.
2. Flip **Broadcast Presence** on. The first time, HOM3 asks you to confirm
   the antenna is attached (rule 1). It remembers your answer per radio.
3. That's it. HOM3 announces its presence on a gentle cadence, and shows
   other HOM3 nodes it hears in the peers list, with a verified badge for
   ones in your trust ring.

## What you'll see

- **Status card:** port, node id, firmware, region, MQTT pass/fail, last
  signal strength, and the gate states.
- **Peers via mesh:** each HOM3 node in range, when it was last heard, and
  whether it's a verified trusted peer or an unknown stranger (shown as
  data only -- nothing an unknown node sends can act on your HOM3).

## Optional: messages over mesh (experimental)

If you enable it, HOM3 can carry sealed messages over the same mesh. It's off
by default and marked experimental. Mesh delivery is best-effort -- there's no
delivery confirmation, and while message *content* is sealed, the fact that
you sent something (timing and size) is visible to anyone listening, the same
as any radio. Turn it on only when you understand that.

## If something's wrong

- **"Region not set"** -> set your region in the Meshtastic app/CLI.
- **"MQTT is on"** -> turn MQTT off in the Meshtastic app/CLI.
- **"WiFi is on"** -> turn WiFi off under Config > Network.
- **"Port busy"** -> another program has the radio open. Usually a Meshtastic
  browser tab: closing the app isn't enough, the TAB must close.
- **"No device"** -> check the cable carries data (charge-only cables are
  common), and that the USB driver for your chip is installed.
- **The flasher can't see the board** -> it's asleep. Hold BOOT/PRG, tap RST,
  release BOOT, then Connect.
- **Firmware shows blank** in the status card -> harmless. Some firmware
  reports it differently; nothing depends on it.
- **Unplugged by accident?** Plug it back in and Connect again.

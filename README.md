# Beatwash

Live DMX light shows that build themselves from the music.

Beatwash listens to the DJ (sound input, and Pro DJ Link from Pioneer players such as the
XDJ-XZ) and drives DMX fixtures through a USB-DMX cable, Art-Net or sACN. It picks and
layers effects on its own, so a gig can run without a lighting operator. You can still take
over from the laptop, an iPad or a MIDI controller at any time.

![The 3D stage view running the simulator](docs/screenshot-stage.png)

Free and open source under GPL-3.0. Runs on Windows and on Apple Silicon Macs.

## What it does

- **Builds the show for you.** Beat tracking, sections (groove, build, drop, break) and
  phrases from the decks pick scenes, transitions, colour and strobe hits automatically.
- **Patch any fixture.** A built-in library of over 2,000 fixtures from the Open Fixture
  Library and QLC+, plus a setup wizard that walks you through output, fixtures and placement.
- **See it before the lights arrive.** A simulator and a 3D stage view decode the exact DMX
  that goes out, so you can build a show with no hardware.
- **Take control when you want.** Looks, energy, cues, group faders, an iPad console, MIDI
  controllers, venue profiles and an effect editor.

## Quick start

1. Install it (below), then open Beatwash. The setup wizard opens on the first run.
2. No cable yet? Start **Beatwash (simulator, no cable)** and watch the Stage tab.
3. With the cable: plug in the USB-DMX cable and the DMX chain, run the wizard's output and
   fixture steps, and use its test step to check each light answers.
4. Play music. Beatwash listens to the default sound input, or to the decks over Pro DJ Link
   when they're on the same network.
5. **Kill** (the bar along the bottom, or Esc) blacks everything out at once. It stays dark until you
   restore it.

## Safety

Beatwash drives real equipment in rooms full of people. Please read this before a show.

- **Strobe.** Flashes are capped at 10 per second, a held strobe lets go after 10 seconds,
  and strobing is limited to 40 seconds in any two minutes. Quiet tracks get no white hits.
  These limits reduce, but don't remove, the risk to people with photosensitive epilepsy.
  Tell your venue and audience when a show uses strobe.
- **Lasers.** Lasers stay dark until you arm them on screen and confirm they're mounted
  above head height. Arming is never saved, lapses after 6 hours, and lasers only run
  during drops. Follow your local laser rules (in the US, a laser light show may need an
  FDA variance). Never aim a laser at an audience.
- **Fog and haze.** Fog has to be armed on screen each session and runs in short bursts with
  a cooldown and an hourly cap. Check the venue's smoke detectors and fire rules first.
- **Kill always works** from the laptop, the iPad console and a MIDI Kill pad. If the engine
  hits a bug, the lights fall back to a calm warm wash with no strobe, fog or laser.
- **Remote control is paired.** Only devices you pair (by QR code or PIN) can control the
  show, and you can lock them to watch-and-kill only.

Beatwash comes with no warranty (see `LICENSE`). You are responsible for how your rig is
used.

## Install it (Windows)

Download **`Beatwash-Setup-<version>.exe`** from the
[latest release](https://github.com/devtmack/Beatwash/releases/latest) and run it. No
Python needed, and no administrator password: it installs for your Windows user and adds
Beatwash to the Start menu and (if you leave the box ticked) the desktop. Tick "Start
Beatwash when I sign in" for a gig laptop that should come up by itself.

- The Start menu also has **Beatwash (simulator, no cable)** and **Beatwash hardware check**.
  [HARDWARE_BRINGUP.md](HARDWARE_BRINGUP.md) is the one-page checklist the hardware check follows.
- The USB-DMX cable's driver (FTDI) comes from Windows Update the first time you plug it in.
- When Windows Firewall asks about Beatwash, allow **Private networks** so the XDJ-XZ and
  the iPad can reach it.
- Your show, venues and settings live in `%APPDATA%\beatwash` and survive updates and
  uninstalling. To update, run the newer installer over the old one.

## Install it (Mac)

Download **`Beatwash-<version>-mac.dmg`** from the
[latest release](https://github.com/devtmack/Beatwash/releases/latest), open it and drag
Beatwash to Applications. It needs a Mac with Apple Silicon (M1 or newer); Intel Macs aren't
supported.

- The app is unsigned, because Beatwash is free and signing needs a paid Apple account, so
  macOS warns the first time. Right-click Beatwash and choose **Open**, then **Open**
  again. If that doesn't offer it, open System Settings, then Privacy & Security, and
  click **Open Anyway**.
- Allow the microphone and local network prompts so Beatwash can hear the music and reach
  the XDJ-XZ and the iPad.
- The rekordbox desktop reader is Windows only and is hidden on a Mac.
- Your show, venues and settings live in `~/Library/Application Support/beatwash`.

## Run it from source

On Windows:


1. Install Python 3.12 from python.org and tick "Add Python to PATH".
2. Double-click **`run_sim.bat`** to try it with no hardware. The control page opens in
   your browser and the Stage view shows what the lights would do.
3. With the USB-DMX cable plugged in, double-click **`run_beatwash.bat`** instead. It
   finds the cable's COM port by itself (or pass `--port COM4`).

The first run sets up a private Python environment in `.venv`, which takes a minute.

On a Mac or Linux, with Python 3.11 or newer:

```
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
python -m beatwash --sim      # no hardware
python -m beatwash            # with the USB-DMX cable
```

For a segmented-bar demo on the Stage tab, run `run_sim.bat --pixel-demo`. It uses an
eight-segment Mega Bar RGBA profile from the catalog and a separate demo show. The
ordinary ENDYSHOW 4- and 8-channel modes use whole-bar RGBW.

By default the live engine starts right away and listens to the laptop's default sound
input. Pick a different input (a line-in or USB interface) on the Live page, or start with
`--audio-device "Line In"`. `--music-file mix.wav` plays a recorded mix through the beat
tracker, which is handy for testing at home.

Other options: `--artnet 127.0.0.1` mirrors all show universes to Art-Net for an
explicitly selected visualizer or node. `--host 127.0.0.1` keeps the control page to this laptop only.

### Routing DMX outputs

Open **DMX outputs** from Patch or visit `/outputs`. A route connects one Beatwash
show universe to the USB cable, an Art-Net node and Port-Address, or an sACN universe.
Add multiple routes for a mirror. Leave a show universe unrouted for no physical
output. Art-Net Port-Addresses start at 0. sACN universe numbers start at 1. An empty
sACN destination uses IPv4 multicast. Otherwise enter a unicast IPv4 address.
Discovery lists Art-Net nodes heard on the local network and their advertised
Port-Addresses.

Routes are saved in the show's `output_routing` object. Shows with no saved routing
retain automatic USB on universe 1. Simulator mode previews saved routes without
sending them to hardware. An explicit `--artnet` mirror still runs in simulation.
Kill and blackout zero the shared frame before it is sent. USB and network workers
also zero stale frames if the show stops publishing. On orderly shutdown, USB and
Art-Net send a final zero frame and sACN terminates the stream.

### Running it from an iPad

Put the laptop and the iPad on the same Wi-Fi (a travel router works well at gigs). On
the laptop's Live page, open **More settings** and press **Pair a device** under Tablets and
phones, then scan the QR code with the iPad's camera, or open `http://<laptop>:8765/pair`
on the iPad and type the 6-digit PIN. Each device pairs once and stays paired until you press **Revoke** next to it.
That opens the console: looks, colour override, group faders with flash, energy, speed,
flash/strobe/blackout, fog and laser arming, and kill. Held keys let go by themselves if the
iPad drops off the Wi-Fi, and the lights keep running on the laptop whatever the iPad does. In
Safari, Share > Add to Home Screen makes it a full-screen app. Devices that aren't paired
get only the pairing page. **Lock remote control** leaves paired devices able to watch and
hit Kill, nothing else. The page needs no internet: fonts are bundled.

### Using a MIDI controller

Plug in the controller, open `http://127.0.0.1:8765/midi`, select its MIDI input and
controller preset, then apply it. Use the MIDI interface on a Launchpad and the main
interface on an APC mini mk2. Launchpad levels use stepped pads. The generic preset
expects channel 1, notes 36–51 and faders on CCs 48–55.

The preset is remembered per MIDI input. MIDI Learn on Live takes priority except for
the preset's Kill control and the generic Shift pad. Use **Learned mappings only** to
remove a preset. A preset Kill button latches Kill. Restore output using the on-screen
Kill control. Fog and laser arming remain on-screen.

## How it fits together

```
music in ──> engine ──> light states per fixture ──> profiles ──> DMX frames ──> outputs
 (audio,      (picks      (intensity, color,          (what each   (512 ch per     (USB cable,
  XDJ-XZ)      effects)    strobe...)                  channel is)  universe)       Art-Net, simulator)
```

- **Profiles** (`beatwash/profiles/*.json`) use the Open Fixture Library format, so any
  fixture from open-fixture-library.org can be imported from the Patch page.
- **The patch** (`shows/*.json`, your copy lives in `%APPDATA%\beatwash\show.json`) says
  which fixtures are in the show, their universe, address and left-to-right position.
- **The Stage view** decodes the exact frames the cable gets, so if the simulator looks
  right, the output is right. The **Stage tab** draws the rig in 3D (three.js, bundled in
  `web/vendor` so it works offline): each fixture is a model of its kind, with beams, haze,
  mover pan and tilt, lasers and fog. Drag fixtures to where they really are; positions save
  with the show and chases run left to right in that order. Beams land as soft pools of
  light; there's no bloom, so it stays light on slower laptops and iPads.

## The live engine

- **Music sources**: the XDJ-XZ over Pro DJ Link (step 3), the sound input, a WAV file, or
  a simulated track. "Automatic" uses the best one that is playing.
- **Beat tracking** from audio is plain numpy: tempo from the onset envelope's
  autocorrelation, beat phase locked to the kick band, sections (groove, build, drop,
  break) from whether the kick is there and whether the highs are rising.
- **Scenes** stack effects from the library (`beatwash/engine/effects.py`): a color layer,
  level layers (chases, pulses, waves, ramps) and gates (strobes, blackout snaps). The
  engine picks a new scene on every section change and every 8 bars, never the same one
  twice in a row, with a white hit on the first beat of each drop.
- **Transitions**: drops, builds and breaks hard-cut in, because that's the moment. Other
  scene changes, and new scenes inside a drop, come in on the beat with a fade, a wipe
  across the rig (left to right, centre out, ...) or a dip, picked per change
  (`TRANSITIONS` in `engine/core.py`). Look, key and colour changes glide over 1.5 s.
- **Direction** from the control page: look (palette), energy (auto, chill, groove,
  peak), master, hold look, strobe while held, blackout, and kill.

## Develop

```
pip install -e .[dev]
python -m pytest
python -m beatwash --sim
```

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems as described in
[SECURITY.md](SECURITY.md). What changed in each release is in
[CHANGELOG.md](CHANGELOG.md).

## Licence

Beatwash is free software: you can use, study, share and change it under the GNU General
Public License, version 3 or (at your option) any later version. See `LICENSE`. It is not
for sale and will always be open source. Third-party code, data and fonts keep their own
licences; see `THIRD_PARTY.md`.

Beatwash is not affiliated with or endorsed by AlphaTheta (Pioneer DJ) or rekordbox.

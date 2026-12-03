# Changelog

## Unreleased

- **New look.** Every page now looks like QLC+, the open-source lighting console: its
  greys, Roboto Condensed type, its icons, Virtual Console buttons that show their state
  on the ring, frames, faders and dialogs. Every page shares one app bar with the views
  and Kill (QLC+'s Stop All), so Kill is in the same place everywhere. `DESIGN.md`
  documents the new design system.

## 0.3.0

The first public release. Beatwash is now free and open source under GPL-3.0-or-later.

**Install.** Windows: download `Beatwash-Setup-0.3.0.exe` and run it (no Python, no
administrator password). Mac (Apple Silicon): download `Beatwash-0.3.0-mac.dmg` and drag
Beatwash to Applications; the app is unsigned, so the first time right-click it and choose
**Open**. See the README for details and the safety notes.

New since 0.2.0:

- **macOS app** for Apple Silicon, with Quit in the menu bar, Dock and ⌘Q (Windows tray too).
- **Setup wizard** on first run: music source, output, fixtures, placement, a light test
  and saving the rig as a venue.
- **Art-Net and sACN output**, with routing of each show universe to the USB cable or the
  network, and Art-Net node discovery.
- **Manual cue mode** at `/cues`, with a per-track cue timeline on the beat grid.
- **Effect editor** for your own effects, held to the same strobe limits as the built-ins.
- **Five new effects:** ripple, meteor, twinkle, fire and aurora (ideas from QLC+).
- **In-app updates:** Beatwash checks GitHub for a newer release on launch (you can turn
  this off). On Windows it installs the update after you close Beatwash, never in the
  middle of a show.
- **3D stage view** with real-looking fixture models, including every Chauvet GigBAR, and
  pixel mapping for segmented bars.
- **Pro DJ Link** with 2 to 6 players and DJM mixers, fader start, and reconnecting after
  a player reboots.
- **rekordbox desktop** as a music source on Windows (off by default; turn it on in
  Settings). It reads rekordbox read-only and learns new rekordbox versions by itself.
- **LAN pairing** for tablets and phones by QR code or PIN, with revoke and a lock that
  leaves paired devices only able to watch and hit Kill.
- **Preview only** mode, per-fixture brightness curves, tap tempo, hazers handled apart
  from foggers, and smarter section detection from audio alone.
- **Hardware check** that finds the USB-DMX cable, times the DMX, tests each light and
  writes a report; and a fixture library check.
- Faster engine (about 3x per frame) and a lighter 3D view; a slimmer Kill bar; rarely
  used settings moved behind More and Advanced.
- Security fixes: safer file names from the API, junk requests refused, WebSocket message
  limits.

## 0.2.0

The first one-click Windows installer, published as a GitHub Release. Fixture library of
over 2,000 fixtures, live engine with scenes, transitions and fills, XDJ-XZ link with
phrases, fog and laser arming, the iPad console, MIDI controllers and presets, and venue
profiles.

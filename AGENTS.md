# Working on Beatwash

The contributor guide: architecture, how to run and test, the safety rules and the design
system. It's written to be read by people and by coding agents alike. Read it before
changing anything, and update it in the same PR when a change makes it wrong.

## What Beatwash is

Beatwash is a Windows and macOS app that builds DMX light shows live from the music, so a DJ gig
can run with no lighting operator. It was built around a Pioneer XDJ-XZ. Beatwash
listens to the XDJ-XZ over Pro DJ Link (track, beat grid, phrases, waveform) and to an
audio input. It picks and layers effects itself and drives the fixtures through a USB-DMX
cable. A web control page (laptop, iPad on a travel router's Wi-Fi, or a phone) gives
direction: look, energy, speed, master, overrides and Kill.

The goal is QLC+-level power, but the show builds itself. It should have a distinctive,
professional UI that looks like real DJ and lighting hardware.

Most work happens against the simulator (`--sim`), so you don't need any hardware to
contribute. The safety invariants below hold for every change.

## Reference rig (real facts, keep them right)

The bundled starter show and the hardware tests are built around this rig.

- **DMX interface:** DSD Tech SHRS09B USB-DMX cable. It is an FTDI-style serial "Open
  DMX" interface: 250 kbaud, 8N2, break plus mark-after-break, then 513 bytes. Driven by
  `beatwash/outputs/opendmx.py`. The COM port is found automatically, or set with `--port COM4`.
- **Fixtures** (show file `shows/tmack-rig.json`):
  - 4 SHEHDS flat PARs, 7x18W RGBWA+UV, 10-channel mode, at addresses 1, 11, 21 and 31.
  - 2 ENDYSHOW LED wash bars, 9x4W RGBW (PL-32M family), 8-channel mode, at 41 and 49.
  - Universe 1.
  - **Owned, not yet patched:** a Chauvet DJ GigBAR Move+ ILS (profile
    `beatwash:chauvet-dj/gigbar-move-plus-ils`). Chauvet's manuals give three layouts:
    51/29ch (US manual Rev. 12, 2024), 52/30ch (EU Rev. 10) and 50/28ch (early units); check
    the unit's DMX menu. `tests/test_gigbar.py` checks every part in every layout.
- **DJ gear:** Pioneer XDJ-XZ over Pro DJ Link, with the laptop on ethernet. The code
  for this is in `beatwash/xdj/` and is based on devtmack/foursight by the same author.
  It also takes 2 to 6 players (CDJ-2000NXS2, CDJ-3000, XDJ-1000MK2) on a DJM mixer.
- **Laptop:** Windows or an Apple Silicon Mac. Python 3.12.
- **Foggers and hazers are different.** A fogger (hazard `fog`) makes thick bursts: armed each session, short rationed bursts, cooldown and an hourly cap (`FogGuard`). A hazer (hazard `haze`, category Hazer) makes a thin steady haze: its own on/off and level on Live (`Settings.haze`, `haze_level`), no bursts, off at every launch, zeroed by Kill and blackout. A fixture filed as both is a fogger.

**AI agents driving a running Beatwash** (a hardware test, a demo): use
`docs/agent-control.md` (`python -m beatwash.agentctl`), never a script that opens the
COM port or pauses the app. Read the readback before and after every command.

## Run, test, CI

```
pip install -e .[dev]
python -m pytest -q                      # all tests; must pass before any merge
pip install -e .[lint]
ruff check . && mypy                     # lint and type check; CI's lint job runs the same
python -m beatwash --sim                 # no cable: simulated XDJ-XZ + simulated output
python -m beatwash --sim --no-browser --no-audio --http-port 8791   # headless, for screenshots
```

- On Windows, `run_sim.bat` and `run_beatwash.bat` set up `.venv` and run the app.
- **Windows installer:** `.github/workflows/release.yml` builds `Beatwash.exe` with
  PyInstaller (`installer/beatwash.spec`, entry `beatwash/launcher.py`, which restarts the
  app after a crash and runs the hardware check with `--check`), smoke-tests the exe, then
  wraps it with Inno Setup (`installer/beatwash.iss`: per-user install, Start menu and
  desktop shortcuts, optional start at sign-in). Every push to main builds it; when
  `__version__` in `beatwash/__init__.py` has no release yet, it tags `v<version>` and
  publishes a GitHub Release with the installer. **Bump `__version__` to ship a new
  installer,** and add a `## <version>` section to `CHANGELOG.md`: it becomes the release
  notes. PRs that touch `installer/` get the installer as a workflow artifact.
- **In-app updates** (`beatwash/updater.py`): on launch, unless "Check for updates when
  Beatwash starts" is off (`<data dir>/updates.json`) or the app runs with `--sim` or
  `--no-update-check`, Beatwash makes one GET to GitHub's latest-release API with a bare
  `User-Agent: Beatwash` and nothing else: no version, ids or telemetry, and a failure is
  silent. A newer release shows "Beatwash X.Y available" on Live (`#update`). The Windows
  build downloads `Beatwash-Setup-<ver>.exe` (only from this repo's release downloads,
  checked against the SHA-256 GitHub publishes for the asset), then closes and a hidden
  PowerShell waits for the app and its launcher (`BEATWASH_LAUNCHER_PID`) to exit before
  opening the installer. **It never closes a show unasked:** while a cable or network
  output is sending and the show isn't killed, idle or in Preview only,
  `/api/updates/install` answers `needs_confirm` and Live asks first. Only the laptop can
  install or change the setting. The macOS app and source runs get a Download link. The
  asset names must match `release.yml`. Tests and screenshots point the check at a saved
  release with `BEATWASH_UPDATE_FEED=<file.json>`.
- **macOS app:** the same workflow's `mac-app` job (main and manual runs only, not PRs) builds `Beatwash.app` from the same spec
  (a `BUNDLE` on macOS, with microphone and local-network prompts in its Info.plist),
  smoke-tests it and wraps it in `Beatwash-<version>-mac.dmg`; `publish-mac` attaches the
  .dmg to the version's release. Apple Silicon only (`macos-latest`), and unsigned, so the
  first launch needs right-click, Open. Signing and notarizing need an Apple Developer
  account.
- **Quitting the packaged app:** it has no window, so `beatwash/tray.py` adds a menu-bar (macOS) or system-tray (Windows) icon with "Open Beatwash" and "Quit Beatwash" (pystray; none on Linux or with `--no-tray`, which CI smoke tests pass). Quit sets uvicorn's `should_exit`; `__main__`'s `finally` then runs `show.stop()` (rig blacked out first) and the rest. On macOS the Dock's Quit and Cmd-Q are routed to the same path through an `NSApp` delegate, and the Mac app runs as one process (no crash-restart supervisor) so those belong to it. Untested on real macOS hardware until someone installs the .dmg.
- macOS specifics: settings in `~/Library/Application Support/beatwash`; `caffeinate`
  keeps the Mac awake; FTDI USB-DMX cables are `/dev/cu.usbserial-*` through Apple's
  driver (pyserial, `/dev/tty.*` twins skipped); MIDI through python-rtmidi; Pro DJ Link
  listens on all addresses (macOS and Linux don't deliver broadcasts to a socket bound to
  one address) and finds the players' card by subnet. The rekordbox reader is Windows-only,
  so on macOS its music source and its switch on Live are left out.
- Frozen-build gotcha: code finds `web/` and `shows/` at `Path(__file__).parent.parent`,
  which is the PyInstaller bundle root; the spec copies both there. Any new data folder
  must be added to the spec's `datas`, and any new page to the smoke test.
- The control page is at `http://127.0.0.1:8765` by default.
- CI (`.github/workflows/tests.yml`) runs on every PR (Windows and Ubuntu) and every push to
  main (Windows, Ubuntu and macOS). It runs pytest, then starts the app in sim mode and checks `/api/state` and
  the `/ws` frame stream. Its `lint` job runs `ruff check .` and `mypy` (settings in
  `pyproject.toml`; both skip `beatwash/rekordbox` and `beatwash/xdj/vendor`).
- `python tools/soak.py --hours 3` runs the real engine and show loop for hours of
  simulated time (with link drops) and checks every frame against the strobe and safety
  limits. Its last pass also runs manual cue playbacks (a strobe cue, a moving fader).
  Run it after any engine or safety change.
- `python tools/bench.py` measures how hard the app works: `Show.compute` time per frame on a
  48-fixture rig, then the real app (sim, throwaway data folder) with three Live pages and an
  iPad console open, sampling its CPU, memory, frame-loop rate and DMX rate once a second.
  Targets: DMX steady at 39 fps or more, under 15% of a 4-core machine, no memory growth.
  `--check` fails on a miss; CI's `perf` job runs it for two minutes, and
  `--seconds 7200` is the two-hour soak. Run it before and after any engine, render or
  `/ws` change and put both numbers in the PR. `health()` carries the loop's own
  `fps`, `frame_ms` and `worst_ms`.
- Performance conventions: anything derived only from a loaded profile (a mode's render
  plan, `Profile.hazard`, `Profile.laser_part`, `Channel.level_range`) is worked out once and
  cached on the object, because profiles never change after `parse_profile`; build a new
  profile rather than editing one. `/ws` builds one frame message per tick and shares it
  between pages. The 3D stage draws at most 60 times a second, stops when hidden, and
  reuses scratch objects in its frame loop instead of allocating per fixture per frame.
- `python tools/section_eval.py` measures audio-only section detection (intro, groove,
  build, drop, break, outro) on synthetic tracks with labelled sections, including the
  section maps of the show recordings, and prints per-section accuracy and the tracker's
  CPU cost. Run it before and after any change to `BeatTracker`'s section rules and put
  both numbers in the PR. `tests/test_sections.py` holds the floor.
- For screenshots, use Playwright against the sim server. It is an optional extra, not
  part of `[dev]`: `pip install -e ".[screenshots]"` then `python -m playwright install
  chromium` (skip the install where a Chromium is already provided). `python tools/screenshots.py
  --out <dir>` starts a sim on a fresh data folder and shoots every page at the four sizes
  below; `--docs` regenerates `docs/screenshots/` at desktop, iPad landscape and phone.
  `--preview ripple,fire` also shoots the effects page with an effect of each named base open
  and previewing on the 3D stage.
  Check desktop at 1440x900,
  iPad landscape at 1180x820, iPad portrait at 820x1180, and phone at 390x844.

## Architecture map

```
music in ──> engine ──> light states per fixture ──> profiles ──> DMX frames ──> outputs
```

| Path | What it is |
| --- | --- |
| `beatwash/__main__.py` | CLI entry; wires show, engine, music sources, outputs, server, remote access, MIDI |
| `beatwash/show.py` | `Show`: the patch, master, kill, rendering light states to DMX frames, hazard (fog/laser) channels |
| `beatwash/patch.py`, `fixtures.py`, `profiles/` | Patch model; fixture profiles in Open Fixture Library format |
| `beatwash/catalog/` | 2,267 fixtures (OFL + QLC+), searchable from the Patch page; `build.py` refreshes it. `extra/<maker>/<model>.json` are Beatwash's own profiles, written from the maker's manual (every Chauvet DJ GigBAR), listed as `beatwash:<maker>/<model>`; `source.replaces` hides a library entry they fix. They load with the catalog, so a library refresh keeps them. `python -m beatwash.catalog --check` (`check.py`) checks profiles for a mode name that disagrees with its channel count, over 512 channels, two channels doing one job in one part ("Par 1 Red" and "Par 2 Red" are two parts), a fine channel without its coarse one, a colour mix missing a colour, overlapping DMX ranges, duplicate mode names and pan/tilt channels without `physical.focus` `panMax`/`tiltMax`. It fails on Beatwash's own profiles (built-ins and extras) and summarises the imported library (`--all` lists it). `tests/test_fixture_check.py` keeps the own profiles clean apart from its `KNOWN` list. The QLC+ import keeps `Focus` pan/tilt and renames a repeated mode name, and the OFL import keeps `physical.focus` `panMax`/`tiltMax` (what aiming moving heads uses), taking them from the Pan and Tilt channels' `angleStart`/`angleEnd` where focus doesn't say (most OFL heads). The bundled catalog was rebuilt with these: 670 of 684 moving heads know their range; the rest fall back to 540/270 |
| `beatwash/aim.py` | Moving heads that point at things. A target is a built-in place (`dj`, `floor`, `crowd`, `ceiling`) or `[x, y, h]` in patch units (y below 0 is out in the room, h metres up); a position is a name and one target, or two (`a`, `b`) for a slow sweep over 32 beats. `pan_tilt()` turns a head's place (`pivot()`: truss heads hang upside down, the body turned by `aim_pan`) and a target into pan/tilt 0..1, the exact inverse of `web/stage3d.js` (pan along the yoke, tilt toward the room, nearest of the two or three ways a 540° head can reach a spot); ranges come from the profile's `physical.focus` (`panMax`/`tiltMax`, default 540/270 like the 3D view). Saved positions live in `Patch.positions` (so in the show JSON and every venue file) and each head's choice in `PatchedFixture.point_at` ("" follows the music, a position's name, or an inline `{"a", "b"}`); built-in names can't be reused. Only fixtures of kind `moving_head` are aimed (scanners and GigBAR heads keep following the music) |
| `beatwash/engine/core.py` | `LiveEngine`: scenes, recipe choice, intensity, strobe gating, fills, fog and laser timing, hazer level (`_haze`), `Settings` |
| `beatwash/engine/moves.py` | Movement shapes for heads that pan: Lissajous (3:2, quarter-cycle phase), diamond, square and leaf (a four-leaf rose), Beatwash's own maths. Head `i` of `n` runs `SPREAD` (half) of a cycle times `i/n` ahead, so a row fans one shape out and a lone head runs it unshifted. `SECTION_SHAPES` in `core.py` gives each section an older shape (circle, figure 8, sweep, fan, offset by stage place) and a newer one, picked per scene by its seed; `_move` scales by the section's size and keeps `TILT_MIN`. An effect's `movers` of `shape:<name>` runs that shape (the editor's "Moving heads" field lists them when a patched mode has a pan channel); position names can't start with `shape:`. `tests/test_moves.py`; `python tools/screenshots.py --pages effects --shapes lissajous` shoots four heads running one |
| `beatwash/engine/effects.py`, `pixels.py` | Color, level and gate layers, plus spatial pixel effects. `Ctx.xs` is each fixture's place across the stage and `Ctx.ys` its depth (front 0, back 1). `pixels.py` also holds five effects ported from QLC+'s RGB scripts (ripple, meteor, twinkle, fire with `fire_color`, aurora with `aurora_color`, and a `pixel_*` look for each), written as pure functions of beat, seed and position and capped at a quarter of `MAX_FLASH_HZ` (`SOFT_HZ`) so none of them strobes; each keeps its script's Apache-2.0 header and a modified note (THIRD_PARTY.md). The built-in recipes run fire in breaks and meteors in builds. Pixel gain uses the same fixture-level gates and master. A layer's `group` param limits it to one fixture group |
| `beatwash/engine/user_effects.py`, `beatwash/effects_api.py` | Effects you make: a stack of base types (fill, colour cycle, chase, comet, wave, bounce, pulse, breathe, sparkle, strobe, plus the QLC+ ports ripple, meteor, twinkle, fire and aurora; fire and aurora make their own colours, from the look or from the effect's list as coolest to hottest) with speed in beats, direction, colours, group, width, fade, curve, level and floor, plus section and intensity tags. `UserEffectStore` keeps them in `<data dir>/effects.json` (global) and in venue files (venue scope); `LiveEngine._choose` picks tagged ones alongside its recipes; `compile_layers` turns one into ordinary engine layers; `LiveEngine.set_preview` runs one for `PREVIEW_S`. Routes `/api/my-effects*`; editor is "Your effects" on the Effects tab (`web/editor.*`), with the 3D stage borrowed for preview |
| `beatwash/engine/music.py`, `audio.py` | Music model (`TrackInfo`, sections) and the numpy beat tracker for audio input. With no phrase data, `BeatTracker` guesses sections once a bar from loudness, bass, highs and kick density (a kick roll or bright risers is a build, the kick and bass coming back is a drop), changes only on the 4-bar grid or after two bars, and sets `section_confidence`. Below `UNSURE_SECTION`, `LiveEngine._choose` caps the look at `UNSURE_LEVEL` (no Auto strobes), so a wrong guess stays soft |
| `beatwash/engine/recorder.py` | Show recorder and replay. `ShowRecorder` (off by default; "Record this set" on Live > More settings > Music and output, `POST /api/recordings {"record": true}`) writes `<data dir>/recordings/set-*.jsonl`: the music state once a beat and on changes, the track text and phrases on track changes, and every scene the engine picks. Never audio or file paths (`safe_text` cuts paths off titles). `RecordingMusic` is music source `"recording"` ("Music from: Recording", `{"play": name}` picks the file) and replays in real time, looping; it is never saved as the music choice, so the next start hears real music. Golden tests: `tests/data/recordings/` (made by `tests/recording_synth.py`), `golden.json` updated with `BEATWASH_UPDATE_GOLDEN=1` |
| `beatwash/engine/intensity.py` | Per-track intensity score (mood, BPM, genre, PWV3 waveform), from 0 (soft) to 1 (hard) |
| `beatwash/engine/keys.py` | Musical key to color ("From the key" look) |
| `beatwash/xdj/` | Pro DJ Link: `link.py` (real), `sim.py` (simulator), `anlz.py` (ANLZ: PSSI phrases, PWV3 waveform, PQTZ beat grid, PPTH song path), `decks.py`. `DeckFollower` decides which deck is live: playing and on air (any playing deck when no mixer is on the link), sticky through a mix until the outgoing deck stops (fader start), leaves the air for over `ON_AIR_GRACE`, or the tempo master sits on another live deck for `MASTER_HANDOVER`. A vanished player (reboot) is left at once and its beat state cleared; a whole-link drop coasts for `LINK_GRACE`. The link joins as player 5, or 7+ when a sixth-player rig already uses 5. `XdjSim(players=2..4, mixer, fader_start, preview, master_late, reboot, blips)` plays these out in `tests/test_prodjlink.py`. Only the simulator and fakes are tested here; real multi-player rigs need a hardware check |
| `beatwash/rekordbox/` | rekordbox desktop on the same laptop: read-only memory reader that learns offsets for new rekordbox builds (`discover.py`), `reader.py`, the "rekordbox" music source (`source.py`), OSC and Ableton Link outputs, a synthetic rekordbox for tests (`sim.py`). See "rekordbox desktop" below |
| `beatwash/render.py` (curves) | Each fixture has a brightness curve (`PatchedFixture.curve`: linear, soft, medium, deep; `render.CURVES`, gamma 1/1.5/2.2/3). `Show.compute` applies it to intensity and pixel levels after master, so Kill, blackout and master still win and 0 and full are unchanged. Picked per fixture in the Patch table |
| `beatwash/render.py` (gobo, prism, focus) | `fixtures._role_and_ranges` gives spots the roles `gobo`, `gobo_rotation`, `prism` and `focus`. `render._beam_plan` reads each channel's ranges once: `LightState.gobo` (0 open, n the nth Gobo slot, wrapping; only the rotating wheel when there are two), `gobo_spin` (0..1 into the clockwise or forward range, slow to fast), `prism` (in or out) and `focus` (None keeps the default). Nothing asked means the channel default: open, still, no prism. `engine.core.beam_look` is the built-in look (open in idle, intro and outro; a new gobo every 8 bars; prism in drops; slow spin in breaks), and an effect's `gobo`, `gobo_spin` and `prism` ("" follows the music) override it. The editor shows those fields only when a patched fixture has the role. Prism rotation stays at its default |
| `beatwash/safety.py` | `StrobeGuard`, `FogGuard`, `LaserGuard` and their limits |
| `beatwash/laser.py` | Laser mode channel only (off vs. sound-active); never drives laser patterns directly |
| tap tempo | `Settings.tap_bpm` (60 to 200, never saved, 0 = follow the music): Tap on Live and `/console` averages the last taps client-side, and the engine scales the effects' beat clock by tapped/music tempo (on top of Half/Double). Strobe rates use the scaled tempo, so `MAX_FLASH_HZ` still holds |
| swap model | Patch page: a row's Swap button puts the library in swap mode for that fixture (`LIB.swap` in `web/app.js`, the bar over Add fixtures); picking a model and mode and pressing "Swap ... to this" calls `POST /api/fixtures/{id}/swap` (`profile` or `catalog`, `mode`). Only `profile` and `mode` change: id, name, universe, address, groups, stage spot, mount, curve and Point at stay, so cues (stored as looks per fixture id, not channels) keep playing. A footprint that runs into another fixture or past 512 is refused with a warning naming it, and the patch stays as it was. `tests/test_swap.py`; `python tools/screenshots.py --pages patch --swap` |
| XY pad | `/console` shows a Moving heads pad when any patched mode has a pan channel (`movers` in the console state). While a finger is on it, `{"t": "xy", "x", "y"}` sets `Settings.xy` (never saved) through `ConsoleHub.xy`, a hold like Flash: lifting it (`"on": false`, allowed even when locked), the tablet dropping or going quiet for `HOLD_TIMEOUT_S`, or Kill (`ConsoleHub.release_xy`, and no XY while killed) hands the heads back to the music; with two tablets the last touched wins. `xy_pan_tilt()` maps up from `TILT_MIN` to straight out, so it never aims lower than the music's shapes; `_move` glides every head (pointed ones too) there and it wins over cues. `tests/test_xy_pad.py`; `python tools/screenshots.py --pages console --xy` |
| `beatwash/agent.py`, `agentctl.py` | Agent control: `GET/POST /api/agent` and `python -m beatwash.agentctl`. Readback of every fixture's channel values and meaning, what drives the lights and every note that changes them; an agent hold (`Show.agent`, checked in `Show.compute` before the source) that replaces the music show with exactly what the agent set, under Kill, blackout and master, lapsing after 30 min without a command. Commands only from the laptop; any device may release. Never fog, haze, lasers, strobe or program channels. Live shows `#agent` while it holds. Guide: `docs/agent-control.md` |
| `beatwash/controls.py` | `change_engine()`: the single place settings change; shared by the web API and MIDI |
| `beatwash/midi.py` | MIDI controllers: hot-plug, learn mode, mappings in `midi.json` |
| `beatwash/midi_presets.py` | Built-in controller presets (`beatwash/presets/midi/*.json`), picked per port on `/midi`; each must map exactly the required action set (plus optional `pb:N:*` playback actions) and never arming |
| `beatwash/cues.py` | Manual cues: `CueEngine` records cues (a snapshot of fixtures, never fog or lasers), runs 8 playbacks (GO/BACK/pause, fade and delay, HTP/LTP, a fader each), Auto/Manual/Blend per group, and per-track timelines that fire playback actions on rekordbox beats as the followed deck plays (filed by `TrackInfo.track_id`, found again by title and artist); saved in `<data dir>/cues.json` and in venue files. Merged into `LiveEngine.states()` after movement and before flash, strobe, group levels, fog and lasers; page `/cues` (`web/cues.*`), linked from Live |
| `beatwash/venues.py` | Venue profiles: a whole rig per gig (patch, stage, group levels, look/energy/speed/fills, MIDI presets, cues and playbacks) in `<data dir>/venues/*.json`; page `/venues` (`web/venues.*`), linked from the Patch view |
| `beatwash/setup.py`, `setup_api.py` | First-run setup wizard: `SetupFlow` (steps welcome, output, fixtures, place, test, save; saved in `<data dir>/setup.json`; runs on first launch, every step skippable), music and output detection, `plan()` auto-addressing with overlap warnings, `build_patch()`, and the `SetupTest` source (colour sweep and stage-order chase, never fog or lasers). Routes `/api/setup/*`; UI is the `#setup` view in `web/setup.*`, re-run from Live > More settings > Music and output |
| `beatwash/remote.py` | Tablet and phone access: pairing (QR one-time code or PIN), device tokens, lock, `beatwash.local` mDNS |
| `beatwash/updater.py` | Update check on launch against GitHub Releases, the Live notice's API (`/api/updates`), and installing the Windows build once Beatwash has closed |
| `beatwash/server.py` | FastAPI app: REST `/api/*`, WebSocket `/ws` (state and frames), static `web/` |
| `beatwash/system.py` | Log file, keep awake, single instance, and `save_json()`: every settings file is saved through it (write beside, then swap) |
| `beatwash/outputs/` | Dedicated USB, Art-Net and sACN workers, ArtPoll discovery, and the simulator. `routing.py` applies the show's `output_routing` dict. |
| `beatwash/check.py` | Hardware check (`check_hardware.bat`), in the order of `HARDWARE_BRINGUP.md`. Finds the cable by FTDI USB id (`opendmx.list_serial_ports`, `ftdi_on_usb`); when it won't open, `opendmx.diagnose` names one cause (no cable, no driver, port held by QLC+ or Beatwash, wrong `--port`) and one next step. Holds `OpenDmxOutput.timing` (`FrameTiming`: rate, jitter, late frames, break and MAB as the laptop timed them) against DMX512's limits, then a replug and a 10-minute soak (`--soak-minutes`) that fail on any late frame or lost cable. Each result is tagged with a `STEPS` key and the pass/fail table prints at the end; a test keeps `STEPS` and the md table in step. Tested on fake serial ports only (`tests/test_check.py`) |
| `web/` | Control page: `index.html`, `app.js`, `style.css`, fonts, PWA manifest and icons |
| `web/stage3d.js`, `stage.css` | Stage tab: the rig in 3D (three.js r170, vendored in `web/vendor/three`), decoded from live frames; drag-and-drop placement. `window.BeatwashStage.mount(el)` lends the same stage to another view (the setup wizard) and `unmount()` gives it back |
| `web/fixture-icons.js` | Drawn fixture icons per kind (PAR, bar, mover, laser, fog...), used on Live, Patch and Stage |
| `tests/` | pytest; `audio_synth.py` makes synthetic audio for beat-tracker tests |

**Preview only** (`Show.preview_only`, `POST /api/preview`, the switch in Live > Inputs and
mode): the engine keeps running from the real music source and the Live deck and Stage view
show it, while USB, Art-Net and sACN routes get zeros (only `kind == "simulated"` outputs get
the real frames). It is never saved, so the lights always come back at the next start. The
Live deck's source line adds the music source's own `describe()["status"]` text, so a new
source (rekordbox) shows its state there with no extra UI.

**rekordbox desktop** (`beatwash/rekordbox/`, music source key `"rekordbox"`): follows
rekordbox running on this laptop, like rkbx_link does: per deck the tempo, playhead, track
info text, ANLZ path (so beat grid, phrases and file name), and the master deck. It drives
the real lights like Pro DJ Link (and Preview only, like any source).
- **Opt-in:** off by default, turned on in Settings
  (`POST /api/rekordbox {"enabled": true}`, saved in `rekordbox.json`) or with
  `--rekordbox`. Show `describe()["notice"]` next to the switch.
- **Read-only, always.** The process handle has VM_READ and QUERY_INFORMATION only. Never
  write to rekordbox's memory, files or `master.db`; a test greps the package for write
  APIs. Titles come from the track info text in memory or the ANLZ song path, not from
  the encrypted library.
- **Offsets:** never ship or load rkbx_link's licensed offsets. The reader picks: the table
  cached for this exact build (`offsets/<version>-<exe hash>.json`), else the published
  7.2.2/7.2.14 offsets (`data/rkbx_wave_offsets`) if they check out live, else it learns a
  new table while the DJ plays (value scans, a pointer scan back to rekordbox.exe's
  statics, per-deck arrays from neighbouring slots, all cross-checked against the beat
  grid: tempo = grid tempo x playhead speed). Lasting disagreement or broken chains drop
  the table and it learns again. The master deck index is learned from play (one deck
  playing = master) when no known chain works. The table keeps every chain that tracked
  the master (`master`, then `master_alts`). If the master chain reads nothing or names an
  empty deck for 5 s while a deck plays, an alternate takes over; when none reads, it is
  learned again (saved chains come back after 10 agreeing looks). A chain naming a stopped
  deck while one deck has played alone for 15 s is dropped. Without a chain the last known
  master stays master while it plays, so a manual switch between two playing decks needs
  a working chain.
- `python -m beatwash.rekordbox` (or `check_rekordbox.bat`) runs it standalone, prints
  the decks and saves `rekordbox-check.json`; `--osc HOST:PORT` sends rkbx_link-layout OSC,
  `--link` leads Ableton Link (needs `pip install .[link]`), `--sim` uses the simulator.
- `--record FILE.jsonl` appends anonymous poll samples with raw deck readings, beat-grid
  summaries and phrases. The default records every CLI poll. Use `--record-hz` to sample
  less often. Real Windows captures under `tests/fixtures/rekordbox/` are replayed in CI.
- Windows testing with rekordbox 7.2.20.0 on December 2, 2026 covered four-deck numbering, separate
  playheads, play/pause and seeking, Beat Sync and Master Tempo, track changes, saved-table
  reuse across restart, and following a locally learned master in Live and Stage Preview.

User data is stored in `%APPDATA%\beatwash\` (`~/Library/Application Support/beatwash` on
macOS, `~/.config/beatwash` elsewhere; `system.app_data_base()`):
`show.json`, `settings.json`, `remote.json`, `midi.json`, `cues.json`, `rekordbox.json`,
`setup.json`, `offsets/` (learned rekordbox offsets), `recordings/` (show recordings) and `xdj_sim/`.

## Safety invariants (never break these)

These protect people at a real event. A change that weakens any of them needs the
maintainer's explicit approval in writing.

1. **Kill always works.** Kill (the button, Esc on the control, `/midi`, `/venues`,
   `/outputs` and `/cues` pages, MIDI "Kill all", and a preset's Kill pad)
   zeroes every channel at once, whatever the engine is doing, and stays killed until
   restored. Nothing may bypass `Show.killed`. USB and network routes use the same final
   frames. Blackout also zeros every route. USB and network workers fail dark on stale frames.
   If the live engine raises, the show falls back to `SAFE_LOOK` (a calm warm wash, no
   strobe, fog or laser) so an unattended room never goes dark from a bug; Kill and
   Blackout still win over it.
2. **Strobe limits** (`safety.py`): flashes are capped at `MAX_FLASH_HZ` = 10 Hz, with
   subdivisions kept on the beat grid. A manual strobe hold is capped at `MANUAL_MAX_S` =
   10 s. Strobing may use at most `BUDGET_S` = 40 s in any `WINDOW_S` = 120 s window.
   Soft tracks (intensity below 0.4) get no white hits. Effects made in the effect editor
   compile to ordinary engine layers: their strobe is the engine's own `strobe` gate (same
   cap, budget and soft-track rule), every other step is slowed to stay under
   `MAX_FLASH_HZ`, and they have no way to describe or arm fog or lasers.
3. **Fog:** arming is never saved, so the app always starts disarmed. Bursts are
   `FOG_BURST_S` = 4 s (`FOG_MAX_BURST_S` = 10 s maximum), with a `FOG_COOLDOWN_S` = 90 s
   cooldown and an hourly cap of `FOG_HOUR_CAP_S` = 120 s, at `FOG_LEVEL` = 0.8.
4. **Lasers:** arming needs an explicit "mounted above head height" confirmation
   (`confirm_above_heads` in the API). Arming is never saved and lapses after
   `LASER_ARM_MAX_S` = 6 h. Lasers only switch into their own sound-active mode during
   drops, and only while the master is at or above 0.05.
4b. **Lasers built into multi-part fixtures follow the laser arm rule.** A GigBAR-style bar
   (PARs, derbies, strobes and a laser on one fixture, `Profile.laser_part`) is driven like
   a light only in a mode where its lights have their own colour channels and nothing can
   start a built-in show (`Profile.part_mode_safe`); any other mode is held dark in
   `Show.compute`. Its laser channels sit at their off value except while lasers are armed
   (rule 4), the engine has them on (drops) and the master is at or above 0.05: then
   `Show.compute` sets `render.LASER_ON` and the laser shows a steady colour with its own
   slow movement, never its strobe, sound or auto shows. A
   mode whose laser strobe channel has no "no strobe" range keeps the laser off. Any
   other fixture with a laser channel is a `laser` hazard.
   A strobe panel on such a bar never runs its built-in strobe programs (they would strobe
   outside these limits): it lights steady with the white in the look only where its
   pattern channel has an "all on" range, else only while the look strobes, through the
   manual strobe range (`render._pattern_value`). A "dimmer 0-54, strobe 55-255" panel
   channel never lets a bright look spill into its strobe range.
5. **Venue files never carry arming or momentary state.** `venues.clean_engine` keeps only
   look, energy, speed, fills and group levels; cues keep cue and playback setup but never
   what's running; loading a venue never clears Kill.
6. **Arming fog or lasers is never mappable to MIDI**; it takes the screen. Presets may
   not include arming either (`midi_presets.load_presets` rejects any action outside the
   required set and the optional `pb:N:*` playback actions). A preset's Kill only
   engages; restoring output takes the screen.
7. **Remote access:** the laptop (loopback) is always trusted. Every other device must
   pair once (QR one-time code or 6-digit PIN, five minutes, single use, five wrong PINs
   void it) and then sends a long-lived token in the `bw_device` cookie (HttpOnly,
   SameSite=Strict; only its SHA-256 is saved in `remote.json`). Unpaired devices get only
   `/pair` (HTTP 401 on the API, redirect to `/pair` for pages, WebSocket close 4401).
   Every HTTP change and every `/ws/console` command checks the token; open sockets
   re-check it every frame, so Revoke cuts them at once. With "Lock remote control" on,
   paired devices can watch and engage Kill, nothing else; releasing Kill, pairing,
   revoking and the lock itself are laptop-only. State-changing requests and WebSockets
   whose `Origin` doesn't match `Host` are refused (stops other websites driving it).
8. **Cue output goes through the same limits.** Cues never store fog or laser state;
   cue strobe is capped at `MAX_FLASH_HZ`, counts toward the strobe budget and lets go
   after `MANUAL_MAX_S`; Kill, blackout and master sit above cues. Playback state
   (what's running, faders) is never saved.
9. **Nothing that runs during a show** should raise out of the frame loop. Catch errors,
   log them, and keep sending frames.
10. **Setup wizard tests go through the same limits.** The wizard's identify, colour sweep
   and chase never drive fog or lasers, sit under Kill, blackout and master like any
   source, and hand back to the previous source after `SetupTest.LIMIT_S` = 120 s or when
   the wizard leaves the test step.
11. **Agent control goes through the same limits.** An agent hold sits under Kill,
   blackout and master, never drives fog, haze or lasers, never arms anything, and raw
   channel writes can't reach strobe, program or unknown channels (`agent.RAW_ROLES`). It
   is shown on Live while it holds, any device can end it, and it lapses after
   `HOLD_MINUTES` without a command.

## Design system (mandatory for UI work)

The UI looks like QLC+ 5, the open-source lighting console (Apache-2.0). Use the values
read from its QML (`UISettings.qml` and its widgets) and its unchanged icons
(`web/icons/qlc/`), but **never copy its code**. Keep Beatwash's own name, logo and
branding.

- `DESIGN.md` and `web/tokens.css` define every color, font, size, spacing, border,
  radius and component state. Every page uses **only** those tokens and components
  (`web/style.css` maps the main page's markup onto them). Changing the design system
  itself needs the maintainer's approval.
- **Do not invent styles.** No new colors, gradients, glows, shadows, radii, or one-off
  button styles. If an element is missing from DESIGN.md, add it there first, matched to
  the QLC+ widget that does the same job, then use it.
- Check every UI change with screenshots at desktop and iPad sizes before merging.
- Simpler is better. Each page shows what a DJ uses at a gig; settings they rarely touch
  (inputs, tablets, controllers, the channel map, custom fixture types, built-in effects,
  playback merge, the cue timeline, sACN priority) sit closed behind a `.bw-more`
  disclosure. Kill, blackout, master, and fog and laser arming always stay in view.
  Open a disclosure by itself when it hides a problem (the channel map on an overlap,
  Live's "More settings" names an Off or Test pattern output in its summary).
- Pages should read as a QLC+ console, not as a web dashboard: show controls are Virtual
  Console buttons that show state on their inner ring (lime on, orange armed, red
  danger), grouped in VC frames; admin actions are flat GenericButtons; editors use
  section headers. Text is Roboto Condensed in sentence case, never capitals.
- Every page shares the app bar (`.bw-appbar`): brand, views, status and Kill as QLC+'s
  Stop All. Load `web/widgets.js` on every page so faders show their fill.

## Licence (GPL-3.0-or-later)

Beatwash is free and always open source, never sold. It is licensed
GPL-3.0-or-later (`LICENSE`).

- New first-party source files start with `SPDX-License-Identifier: GPL-3.0-or-later`
  (`#` comment in Python, `/* */` in JS and CSS). Leave vendored files' headers alone.
- GPL-3.0-compatible dependencies and code are allowed, GPL-3.0 included (rkbx_link's
  code, for example). Keep each one's licence text with it and add it to
  `THIRD_PARTY.md`. Apache-2.0 code needs its changes listed, as in
  `beatwash/xdj/vendor/MODIFICATIONS.md`. GPL-2.0-only code is not compatible; don't copy it.
- **Licensed rkbx_link offsets are never allowed**, in the repo, the installer or a
  release, whatever the code licence. Their licence forbids redistribution. Ship only the
  free offsets (7.2.2, 7.2.14) and load anything else from the user's data folder.

## Coding conventions

- Python 3.12, standard library first, type hints, small modules. Plain HTML, CSS and JS
  in `web/`: no frameworks, no build step, no CDN. The page must work offline at a venue,
  so bundle fonts and assets.
- All settings changes go through `controls.change_engine()`. Don't set engine settings
  directly from the server or MIDI.
- UI copy: plain words for a DJ, sentence case in prose, and short labels on controls.
- Every behavior change gets a test. Keep tests fast (the whole suite runs in about 15 s).
- `ruff check .` and `mypy` must pass. Fix the cause rather than adding `# noqa` or
  `# type: ignore`; mypy warns about ignores that are no longer needed.
- Save JSON with `system.save_json()`, never a bare `write_text`, so a crash mid-save
  can't leave half a file.

## Untrusted input (security rules)

Anything from the network is untrusted: the web API, the WebSockets, imported venue,
effect and fixture files, and Pro DJ Link packets.

- A name that becomes a file name goes through `fixtures.make_key()` (or `venues.slug()`)
  and is checked with `PROFILE_KEY` before it touches the disk, so `..` and slashes never
  reach a path. `ProfileLibrary.add` refuses any other key.
- A bad body is a 4xx with a plain reason, never a 500: catch `KeyError`, `TypeError` and
  `ValueError` around parsing. `tests/test_security.py` sends junk to every write route and
  fails on a 500, so a new route is covered by default.
- WebSockets: uvicorn drops frames over `WS_MAX_BYTES` (64 KiB). A socket that reads
  messages parses them itself, skips bad JSON and binary frames, and closes with 1009 over
  its own cap (`CONSOLE_MAX_MESSAGE` for `/ws/console`).
- Never log tokens, PINs, pairing codes or file paths from a DJ's library. Log what
  happened, not the secret.
- The HTTP middleware refuses changes from other websites (`_same_origin`) and anything
  from an unpaired device, and changes from a locked one (`remote.permits()`,
  `may_change()`). New routes get that for free; a new WebSocket must check both itself,
  as `/ws` and `/ws/console` do.

## Branches, PRs, merging

- Work on a branch and open a PR against `main`. Never push to main directly.
- Contributors open PRs and leave them for review; a maintainer merges once CI is green on
  the current head. UI restyles and anything that touches the safety invariants need the
  maintainer's explicit approval.
- Use merge commits (the repo's history uses "Merge pull request #N").
- Rebase on the latest `main` before opening a PR. If GitHub shows "dirty" and CI doesn't
  run, the branch conflicts with main: refetch main and rebase.
- Several people and agents may work in parallel. Keep PRs focused and say in the PR which
  files you touched.
- Never commit secrets, API keys or personal data.

## Notes and open work (keep this current)

What has shipped is in `CHANGELOG.md`. Notes on features whose details don't fit the
architecture map:

- **3D stage view**: the Stage tab (`web/stage3d.js`). Each fixture is a model of its
  kind (`fixture_kind()` in `fixtures.py`). Placement lives in the show JSON: `x`, `y`,
  `mount` (floor, stand, truss, or empty for automatic), `z` (stand height in metres),
  `aim_pan`, `aim_tilt`, `point_at` (moving heads), a `stage` block with the room size and
  `positions` (saved mover positions, `beatwash/aim.py`). Chases follow `x`.
  A moving head's inspector has a Point at panel: Follow the music, DJ, Dance floor,
  Crowd, Ceiling, saved positions or a spot clicked on the floor, an optional "Sweep to"
  second place, and Save position (or Delete position). The engine's `_move` aims a
  pointed head instead of its music shape (the Stage view's choice wins over an effect's),
  through the same 0.25 s glide, and writes pan/tilt as 16-bit where the profile has fine
  channels. An effect's `movers` (a position's name or `shape:<name>`, the editor's "Moving heads" field,
  shown when the show has a moving head) points every head that isn't pointed on the Stage
  view while that effect runs or previews. A head whose profile has a laser never aims at
  a target past the stage's front edge unless lasers are armed (it follows the music
  instead, above the tilt floor); Kill, blackout and master still win over all of it.
  `python tools/screenshots.py --pages stage --aim` shoots two heads pointed (DJ and a
  saved floor sweep).
  The view only reads frames; it never changes output except Flash and saving positions.
  For segmented fixtures it reads profile channel slots and colors each lens from DMX.
  Multi-part fixtures (every GigBAR, or anything with two or more numbered PAR, derby or
  head parts) are drawn as a T-bar on its own stand (`partsOf()` groups channels by
  "Par 1", "Derby 2", "Spot 1"..., group channels like "Pars Red" drive every part of a
  type), each part lit and moved from its own channels; the built-in laser shows only when
  the frame has it on. Ease of use: the picked fixture gets a blue ring and drop line, a
  tap or click near a small fixture still picks it, on touch the first tap only picks
  (drag once picked), arrow keys nudge 10 cm (Shift 50 cm) and R turns 45 degrees, drags
  snap to 10 cm on a 1 m floor grid, picking from the rig list turns the camera to it, and
  an empty rig shows "No fixtures yet" with a link to Patch.
  Models are low-poly archetypes built in code (no meshes or textures to download), sized
  from the profile's `physical.dimensions` and LED count in the name ("7x18W"): flat LED
  PAR, PAR can, LED wash, LED bar, strobe panel, blinder, derby (a fan of beams, a pair per
  LED colour, each lit by its own channel), laser (a fan of lines with dots where they land),
  fog, hazer, and spot, wash or beam moving heads (`moverStyle()`: name or beam angle).
  LEDs are instanced meshes. Tight beams read brighter (`beamBoost`), and a running hazer
  fills the room's haze over seconds. The GigBAR model follows Chauvet's data (1.1 m bar,
  heads 17°, PARs 22°, derbies 131°, strobe 30°, laser 93°). `BeatwashStage.stats()` gives
  the last frame's draw calls and triangles.
  `run_sim.bat --pixel-demo` adds a catalog Mega Bar RGBA to a separate simulated show.
- **MIDI presets**: six presets (APC mini, APC mini mk2, APC40 mkII, Launchpad Mini MK3,
  Launchpad X, a generic 8-fader/16-pad layout). Choice per port is saved in `midi.json`
  under `presets`. Learned mappings take priority except preset Kill and Shift. Live's
  Controllers panel links to `/midi`.

Still to verify on real hardware:

- SHEHDS PAR channel 9 (Program): the printed chart has no "off" value (0-250 Auto, 251-255
  Sound), so 0 may run a built-in program and cause flicker. The hardware check's
  program-channel step finds a steady value; put it in the profile as `defaultValue`.

- With the cable: run the hardware check (`HARDWARE_BRINGUP.md`) and verify DMX timing on the real
  SHRS09B (the laptop-side timing it prints, ideally against a DMX tester), fixture channel maps, and the XDJ-XZ link (hello packets, PSSI phrase mask,
  PWV3 waveform calibration). Fix whatever that turns up.
- With phrase-analyzed tracks in Windows rekordbox, verify hot cues and phrase-triggered
  fills and drops in Preview and on the rig. The bundled demo tracks used for desktop
  validation have beat grids and no phrase markers.
- Not yet verified on a real Mac with hardware: USB-DMX timing, Pro DJ Link, MIDI, sound
  input permission, and the .dmg's first launch.
- Not yet verified on hardware: MIDI on a real controller (including preset LED
  feedback and setup sysex), mDNS `beatwash.local` on
  Windows.

The setup wizard: picking rekordbox there shows the source's own notice, and accepting it
is the opt-in (same as the Live switch).

GigBARs (all 11 models, past and current) are covered by `tests/test_gigbar.py`: original
GigBAR, IRC, 2, LT, Flex, Move, Move ILS, Move+ ILS, 3 ILS, Bridge ILS and Bridge Beam ILS.
Derbies with a colour macro channel show the nearest preset and turn slowly while lit
(`render._render_parts`). No DMX chart was found for the first GigBAR (it uses the IRC
chart). A "GigBAR Go ILS" named in one retailer guide has no Chauvet page, manual or listing,
so it is treated as not a real product.

Later: phrase-color overview, more fixture types (movers are supported),
and laser pattern control.

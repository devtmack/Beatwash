# Beatwash

Live DMX light shows that build themselves from the music.

Beatwash listens to the DJ (audio in, and Pro DJ Link from an XDJ-XZ) and drives DMX
fixtures through a USB-DMX cable. It picks and layers effects on its own, so a gig can
run without a lighting operator.

## Run it (Windows)

1. Install Python 3.12 from python.org and tick "Add Python to PATH".
2. Double-click **`run_sim.bat`** to try it with no hardware. The control page opens in
   your browser and the Stage view shows what the lights would do.
3. With the USB-DMX cable plugged in, double-click **`run_beatwash.bat`** instead. It
   finds the cable's COM port by itself (or pass `--port COM4`).

The first run sets up a private Python environment in `.venv`, which takes a minute.

Other options: `--artnet 127.0.0.1` also sends Art-Net (for visualizers or network
nodes), `--host 0.0.0.0` lets a phone on the same network open the control page.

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
  right, the output is right.

## Develop

```
pip install -e .[dev]
python -m pytest
python -m beatwash --sim
```

MIT licensed. See LICENSE.

# SPDX-License-Identifier: GPL-3.0-or-later
"""Check and use the rekordbox reader on its own.

    python -m beatwash.rekordbox             # follow rekordbox, print the decks, save a report
    python -m beatwash.rekordbox --osc 127.0.0.1:4460 [--link]   # also send OSC / Ableton Link
    python -m beatwash.rekordbox --sim       # the same against a simulated rekordbox
    python -m beatwash.rekordbox --record FILE.jsonl   # append anonymized poll samples
    python -m beatwash.rekordbox --forget    # drop the saved offsets for this rekordbox

Running it is the opt-in: it reads rekordbox's memory, read-only, while it runs.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path

from ..system import save_json
from .chains import Chain
from .probe import read_field
from .reader import NOTICE, RekordboxReader
from .recording import PollRecorder


def diagnostics(reader: RekordboxReader, slots: int = 8) -> dict:
    """What each deck-1 chain's neighbours read, level by level: if deck numbering or a
    slot is wrong, this shows where the other decks really are."""
    t, pm = reader.table, reader.pm
    if t is None or pm is None or not t.decks:
        return {}
    out = {}
    for name, chain in t.decks[0].items():
        levels = []
        for level in range(len(chain.derefs)):
            row = []
            for k in range(-2, slots):
                derefs = list(chain.derefs)
                derefs[level] += 8 * k
                if derefs[level] < 0:
                    continue
                c = Chain(tuple(derefs), chain.final)
                addr = c.resolve(pm)
                try:
                    v = read_field(pm, c, name, t.tempo_encoding)
                except Exception:
                    v = None
                row.append({"slot": k, "chain": c.text(), "addr": hex(addr) if addr else None,
                            "value": v if not isinstance(v, str) else v[-90:]})
            levels.append(row)
        out[name] = levels
    return out


def write_report(reader: RekordboxReader, path: Path) -> bool:
    try:
        save_json(path, {
            "status": reader.status(), "notes": reader.notes[-40:],
            "table": reader.table.to_json() if reader.table else None,
            "decks": [r.to_dict() for r in reader.readings()],
            "diagnostics": diagnostics(reader), "discovery": reader.discovery_report})
        return True
    except OSError:
        return False


def data_dir() -> Path:
    from ..__main__ import data_dir as app_data_dir
    return app_data_dir()


def _sim_opener(clock):
    from .sim import SimRekordbox, write_track
    sim = SimRekordbox(build=5, clock=clock)
    folder = Path(tempfile.mkdtemp(prefix="beatwash-rb-sim-"))
    tracks = [write_track(folder, "Sunrise", "Sim Artist", 124.0), write_track(folder, "Night Drive", "Sim Artist", 128.0)]
    script = [(0.5, lambda: sim.load(0, tracks[0])), (3.0, lambda: sim.play(0)),
              (25.0, lambda: (sim.load(1, tracks[1]), sim.set_pitch(1, -0.031), sim.play(1))),
              (40.0, lambda: (sim.play(0, False), sim.set_master(1)))]
    t0 = clock.now()

    def tick():
        while script and clock.now() - t0 >= script[0][0]:
            script.pop(0)[1]()
    return sim, tick


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m beatwash.rekordbox", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=0, help="stop after this long (default: until Ctrl+C)")
    ap.add_argument("--osc", metavar="HOST:PORT", help="send rkbx_link-style OSC here")
    ap.add_argument("--link", action="store_true", help="also lead an Ableton Link session (needs aalink)")
    ap.add_argument("--sim", action="store_true", help="use a simulated rekordbox")
    ap.add_argument("--forget", action="store_true", help="forget the saved offsets for the running rekordbox")
    ap.add_argument("--record", type=Path, metavar="FILE.jsonl", help="append anonymized poll samples")
    ap.add_argument("--record-hz", type=float, default=50.0, metavar="HZ",
                    help="maximum recording rate from 1 to 50 Hz (default: every poll)")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    if not 1 <= args.record_hz <= 50:
        ap.error("--record-hz must be between 1 and 50")
    if args.record and args.forget:
        ap.error("--record cannot be combined with --forget")
    if args.record and args.record.suffix.lower() != ".jsonl":
        ap.error("--record needs a .jsonl output file")
    try:
        sys.stdout.reconfigure(line_buffering=True)   # closing the window must not lose output
    except (AttributeError, ValueError):
        pass
    logging.basicConfig(level=logging.WARNING if args.quiet else logging.INFO, format="%(message)s")
    print(NOTICE, "\n")

    folder = data_dir()
    tick = lambda: None
    if args.sim:
        from .sim import SimClock
        clock = SimClock(time.monotonic())
        sim, tick = _sim_opener(clock)
        folder = Path(tempfile.mkdtemp(prefix="beatwash-rb-data-"))
        reader = RekordboxReader(folder, enabled=True, opener=lambda: sim, now=clock.now, sleep=clock.sleep,
                                capture_discovery=True)
        advance = lambda dt: (time.sleep(dt), clock.sleep(dt))
    else:
        reader = RekordboxReader(folder, enabled=True, capture_discovery=True)
        advance = time.sleep
    if args.forget:
        reader.step()
        if reader.build:
            reader.store.forget(reader.build)
            print(f"forgot the saved offsets for {reader.build}")
        return 0
    if args.osc:
        from .outputs import OscOutput
        host, _, port = args.osc.rpartition(":")
        reader.add_listener(OscOutput(host or "127.0.0.1", int(port)))
    if args.link:
        from .outputs import LinkOutput
        link = LinkOutput()
        print(link.error or "Ableton Link on")
        if link.active:
            reader.add_listener(link)

    report = folder / "rekordbox-check.json"
    start, last_print, last_state, last_report = time.monotonic(), 0.0, None, 0.0
    try:
        with (PollRecorder(args.record, args.record_hz) if args.record else nullcontext()) as recorder:
            while not args.seconds or time.monotonic() - start < args.seconds:
                tick()
                reader.step()
                st = reader.status()
                if recorder:
                    recorder.write(reader)
                state = (st["state"], st["detail"])
                if state != last_state:
                    print(f"[{st['state']}] {st['detail']}")
                    last_state = state
                if time.monotonic() - last_print > 1.0 and st["state"] == "reading":
                    last_print = time.monotonic()
                    line = []
                    for r in reader.readings():
                        if not r.loaded:
                            continue
                        line.append(f"{'*' if r.master else ' '}{r.deck}: {r.bpm:6.2f} bpm "
                                    f"{'>' if r.playing else '|'} {r.seconds:6.1f}s bar {r.bar_beat:4.2f} "
                                    f"{r.phrase or '-':6} {r.title[:28]}")
                    print("   ".join(line) or "(no tracks loaded)")
                if time.monotonic() - last_report > 10.0 and (reader.table or reader.discovery_report):
                    last_report = time.monotonic()
                    write_report(reader, report)    # kept current, so closing the window keeps it
                advance(0.02)
    except KeyboardInterrupt:
        pass
    except OSError as e:
        if args.record is None:
            raise
        print(f"Unable to write recording: {e}", file=sys.stderr)
        return 1
    if write_report(reader, report):
        print(f"\nreport saved to {report}")
    st = reader.status()
    print(json.dumps({k: st[k] for k in ("state", "detail", "version", "offsets")}, indent=2))
    return 0 if st["state"] == "reading" else 1


if __name__ == "__main__":
    sys.exit(main())

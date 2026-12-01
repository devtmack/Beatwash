# SPDX-License-Identifier: GPL-3.0-or-later
"""Hardware check for the first time the rig is plugged in: ``python -m beatwash.check``.

Walks through the USB-DMX cable, every fixture, the channel assumptions in the fixture
profiles, the XDJ-XZ link and the sound input, asking yes/no questions where a person has
to look at the lights. Everything goes into a report file to send back for fixes.
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .fixtures import ProfileLibrary
from .outputs import OpenDmxOutput, list_serial_ports
from .patch import Patch
from .render import LightState
from .show import Show, Source

Ask = Callable[[str], str]


@dataclass
class Report:
    lines: List[str] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)

    def say(self, text: str = "") -> None:
        print(text)
        self.lines.append(text)

    def result(self, name: str, ok: Optional[bool], detail: str = "") -> None:
        mark = {True: "PASS", False: "FAIL", None: "SKIP"}[ok]
        line = f"[{mark}] {name}" + (f": {detail}" if detail else "")
        self.say(line)
        if ok is False:
            self.problems.append(line)

    def text(self) -> str:
        head = ["Beatwash hardware check", time.strftime("%Y-%m-%d %H:%M"), ""]
        tail = ["", "Problems:" if self.problems else "No problems found."] + self.problems
        return "\n".join(head + self.lines + tail) + "\n"


class Manual(Source):
    """A source the check sets by hand."""
    name = "hardware check"

    def __init__(self) -> None:
        self.now: Dict[str, LightState] = {}

    def states(self, show, now):
        return {k: v.copy() for k, v in self.now.items()}


def yes(ask: Ask, question: str) -> Optional[bool]:
    while True:
        a = ask(f"{question} [y = yes, n = no, s = skip] ").strip().lower()
        if a in ("y", "yes"):
            return True
        if a in ("n", "no"):
            return False
        if a in ("s", "skip", ""):
            return None


def check_cable(rep: Report, out: OpenDmxOutput, wait: float = 3.0) -> bool:
    rep.say("== USB-DMX cable ==")
    ports = list_serial_ports()
    if not ports:
        rep.say("No serial ports at all. Is the cable plugged in? On Windows it should appear in "
                "Device Manager under Ports (COM & LPT) as USB Serial Port.")
    for p in ports:
        rep.say(f"  {p['device']}: {p['description']}{'  <- FTDI, looks like the cable' if p['ftdi'] else ''}")
    t = time.monotonic()
    while time.monotonic() - t < wait and not (out.connected and out.stats.fps > 0):
        time.sleep(0.1)
    time.sleep(min(2.0, wait))
    fps = out.stats.fps
    ok = out.connected and fps > 20
    rep.result("Cable opens and sends DMX", ok,
               f"{out.port}, {fps:.0f} frames per second" if out.connected else (out.stats.last_error or "not found"))
    if out.connected and fps < 30:
        rep.say("  Frame rate is low. Most lights cope, but tell me the number above.")
    return bool(out.connected)


def check_fixtures(rep: Report, show: Show, src: Manual, ask: Ask, pause: float = 1.5) -> None:
    order = show.patch.ordered()
    every = [f.id for f in order]

    def all_(st: LightState) -> None:
        src.now = {fid: st.copy() for fid in every}

    rep.say("")
    rep.say("== Each light, left to right ==")
    rep.say("Each light comes on red by itself, in the order the show uses for chases.")
    for i, f in enumerate(order, start=1):
        src.now = {f.id: LightState(intensity=1.0, color=(1.0, 0.0, 0.0))}
        time.sleep(pause / 5)
        ok = yes(ask, f"{i}/{len(order)}: Is only {f.name} lit (red), and is it number {i} from the left?")
        detail = f"address {f.universe}.{f.address:03d}"
        if ok is False:
            detail += ". Saw: " + ask("  What did you see? ").strip()
        rep.result(f"{f.name} on its own", ok, detail)

    rep.say("")
    rep.say("== Colors ==")
    for name, rgb in (("red", (1, 0, 0)), ("green", (0, 1, 0)), ("blue", (0, 0, 1)), ("white", (1, 1, 1))):
        all_(LightState(intensity=1.0, color=rgb))
        time.sleep(pause)
        ok = yes(ask, f"Is every light {name}?")
        rep.result(f"All {name}", ok, "" if ok is not False else "Saw: " + ask("  Which lights were wrong, and what color? ").strip())

    rep.say("")
    rep.say("== Strobe and program channels ==")
    all_(LightState(intensity=1.0, color=(1, 1, 1)))
    time.sleep(pause)
    rep.result("Steady with strobe channel at 0", yes(ask, "Are all lights steady white (no flicker, no built-in program running)?"),
               "the profiles assume 0 means strobe open and no program")
    all_(LightState(intensity=1.0, color=(1, 1, 1), strobe_hz=4.0))
    time.sleep(pause)
    rep.result("Fixture strobe works", yes(ask, "Are they flashing now (about 4 times a second)?"),
               "only used as a fallback; the show strobes in software")

    rep.say("")
    rep.say("== Dimmer ==")
    for k in range(61):
        all_(LightState(intensity=k / 60, color=(1, 1, 1)))
        time.sleep(pause / 30)
    rep.result("Smooth fade up", yes(ask, "Did they all fade up smoothly from dark to full?"))

    rep.say("")
    rep.say("== Dark ==")
    src.now = {}
    time.sleep(pause)
    rep.result("Fully dark", yes(ask, "Is every light completely off, including any dim glow?"))


def check_replug(rep: Report, out: OpenDmxOutput, show: Show, src: Manual, ask: Ask) -> None:
    rep.say("")
    rep.say("== Unplug and replug ==")
    order = [f.id for f in show.patch.ordered()]
    src.now = {fid: LightState(intensity=0.6, color=(0.2, 0.4, 1.0)) for fid in order}
    a = ask("Unplug the USB-DMX cable from the laptop, wait 3 seconds, plug it back in, "
            "then press Enter (or type s to skip): ").strip().lower()
    if a == "s":
        rep.result("Recovers after a replug", None)
        return
    t = time.monotonic()
    while time.monotonic() - t < 15 and not (out.connected and out.stats.fps > 20):
        time.sleep(0.2)
    rep.result("Recovers after a replug", bool(out.connected and out.stats.fps > 20),
               f"back after {time.monotonic() - t:.1f} s" if out.connected else (out.stats.last_error or "did not come back"))
    if out.connected:
        rep.result("Lights blue again after replug", yes(ask, "Are the lights blue again?"))


def check_xdj(rep: Report, ask: Ask, seconds: float = 80.0) -> None:
    rep.say("")
    rep.say("== XDJ-XZ ==")
    if yes(ask, "Is the XDJ-XZ on and connected to this laptop (LINK cable or USB)?") is not True:
        rep.result("XDJ-XZ link", None, "not connected")
        return
    from .xdj.link import XdjLink, discover
    found = discover(timeout=5.0)
    if not found:
        rep.result("XDJ-XZ found on the network", False,
                   "nothing heard on port 50000. Check the cable, and that Windows Firewall allows Python on private networks")
        return
    iface, ip, mask, mac, models = found
    rep.result("XDJ-XZ found on the network", True, f"{', '.join(models)} on {iface} ({ip})")
    rep.say("Load a track you've analysed in rekordbox (with phrases) and press play on a deck.")
    ask("Press Enter when a track is playing: ")
    link = XdjLink()
    link.start()
    t0 = time.monotonic()
    last_beat, moving_late, phrases, seen = None, False, 0, ""
    try:
        while time.monotonic() - t0 < seconds:
            time.sleep(5)
            m = link.state()
            el = time.monotonic() - t0
            phrases = max(phrases, len(m.phrases))
            if m.playing:
                seen = f"{m.track.title or '?'} - {m.track.artist or '?'}, key {m.track.key or '?'}, {m.bpm} BPM, deck {m.track.deck}"
            rep.say(f"  {el:4.0f} s  {link.status}  beat {m.beat:.1f}  section {m.section}  phrases {len(m.phrases)}"
                    f"  hello replies {link.hello_replies}")
            if el > 65 and last_beat is not None and m.beat != last_beat:
                moving_late = True
            last_beat = m.beat
    finally:
        link.stop()
    rep.result("Reads the playing deck", bool(seen), seen or "no playing deck seen")
    rep.result("Keeps following after a minute", moving_late,
               f"answered {link.hello_replies} rekordbox hellos" if moving_late else
               "status stopped. Note whether rekordbox was open on this laptop")
    rep.result("Reads rekordbox phrases off the USB stick", phrases > 0,
               f"{phrases} sections" if phrases else "no phrases. Was the track analysed with phrase analysis on?")


def check_audio(rep: Report, ask: Ask, seconds: float = 12.0) -> None:
    rep.say("")
    rep.say("== Sound input ==")
    from .engine.audio import AudioInput
    devs = AudioInput.devices()
    if not devs:
        rep.result("Sound input", None, "no inputs found")
        return
    for d in devs:
        rep.say(f"  {d['index']}: {d['name']}")
    a = ask("Number of the input to test (Enter for the default, s to skip): ").strip().lower()
    if a == "s":
        rep.result("Sound input", None)
        return
    dev = int(a) if a.isdigit() else None
    ask("Play music into that input (line from the XZ booth out is best), then press Enter: ")
    src = AudioInput(dev)
    src.start()
    if src.error:
        rep.result("Sound input opens", False, src.error)
        return
    time.sleep(seconds)
    m = src.state()
    src.stop()
    rep.result("Sound input opens", True, f"device {dev if dev is not None else 'default'}")
    rep.result("Hears a beat", m.playing and m.bpm > 0,
               f"{m.bpm} BPM, confidence {m.confidence:.2f}, level {m.energy:.2f}")


def main(argv=None, ask: Ask = input) -> int:
    ap = argparse.ArgumentParser(prog="beatwash.check", description="Check the cable, lights, XDJ-XZ and sound input.")
    ap.add_argument("--port", help="COM port of the USB-DMX cable (default: find it)")
    ap.add_argument("--show", type=Path, help="show file (default: your saved show)")
    ap.add_argument("--only", choices=["cable", "lights", "xdj", "audio"], action="append",
                    help="run just these parts (repeatable)")
    args = ap.parse_args(argv)
    from .__main__ import REPO_SHOWS, data_dir
    show_path = args.show or (data_dir() / "show.json")
    if not show_path.exists():
        show_path = REPO_SHOWS / "tmack-rig.json"
    parts = set(args.only or ["cable", "lights", "xdj", "audio"])
    rep = Report()
    rep.say(f"Show: {show_path}")

    if parts & {"cable", "lights"}:
        out = OpenDmxOutput(port=args.port)
        src = Manual()
        show = Show(Patch.load(show_path), ProfileLibrary([data_dir() / "profiles"]), [out])
        show.set_source(src)
        show.start()
        try:
            if check_cable(rep, out) and "lights" in parts:
                check_fixtures(rep, show, src, ask)
                check_replug(rep, out, show, src, ask)
        finally:
            show.stop()
    if "xdj" in parts:
        check_xdj(rep, ask)
    if "audio" in parts:
        check_audio(rep, ask)

    path = data_dir() / "hardware-check.txt"
    path.write_text(rep.text(), encoding="utf-8")
    rep.say("")
    rep.say(f"{len(rep.problems)} problem(s). Report saved to {path}")
    rep.say("Send that file (or paste it) so anything wrong can be fixed before the gig.")
    return 0 if not rep.problems else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped.")
        sys.exit(130)

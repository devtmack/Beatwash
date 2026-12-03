# SPDX-License-Identifier: GPL-3.0-or-later
"""Hardware check for the first time the rig is plugged in: ``python -m beatwash.check``.

Walks through the USB-DMX cable (found by its FTDI USB id, DMX timing, a replug and a
soak), every fixture at its address, the channel assumptions in the fixture profiles, the
XDJ-XZ link and the sound input, asking yes/no questions where a person has to look at the
lights. It ends with the pass/fail table from HARDWARE_BRINGUP.md, and everything goes into
a report file to send back for fixes.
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
from .outputs.opendmx import (
    DMX_BREAK_MIN_US,
    DMX_MAB_MIN_US,
    DMX_MAX_FPS,
    DMX_MAX_GAP_S,
    diagnose,
)
from .patch import Patch
from .render import LightState
from .show import Show, Source

Ask = Callable[[str], str]

# The rows of HARDWARE_BRINGUP.md's table, in the order they are done. A test keeps the
# two in step.
STEPS = (
    ("cable", "Cable seen (FTDI USB id)"),
    ("port", "Driver and COM port"),
    ("timing", "DMX timing (rate, jitter, break, MAB)"),
    ("address", "Each light at its address"),
    ("looks", "Colours, strobe, dimmer, dark"),
    ("replug", "Recovers after a replug"),
    ("soak", "10-minute soak, no dropped frames"),
    ("xdj", "XDJ-XZ link"),
    ("firewall", "Firewall lets the XDJ-XZ in"),
    ("audio", "Sound input"),
)


@dataclass
class Report:
    lines: List[str] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    steps: Dict[str, List[Optional[bool]]] = field(default_factory=dict)

    def say(self, text: str = "") -> None:
        print(text)
        self.lines.append(text)

    def result(self, name: str, ok: Optional[bool], detail: str = "", step: str = "") -> None:
        mark = {True: "PASS", False: "FAIL", None: "SKIP"}[ok]
        line = f"[{mark}] {name}" + (f": {detail}" if detail else "")
        self.say(line)
        if ok is False:
            self.problems.append(line)
        if step:
            self.steps.setdefault(step, []).append(ok)

    def step(self, key: str) -> str:
        got = self.steps.get(key)
        if not got:
            return "not run"
        return "FAIL" if False in got else "PASS" if True in got else "SKIP"

    def table(self) -> List[str]:
        width = max(len(title) for _, title in STEPS)
        rows = [f"{'#':>2}  {'Step':<{width}}  Result", f"{'':->2}  {'':-<{width}}  -------"]
        rows += [f"{i:>2}  {title:<{width}}  {self.step(key)}" for i, (key, title) in enumerate(STEPS, start=1)]
        return rows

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


def qlc_running() -> bool:
    try:
        import psutil
        return any("qlcplus" in (p.info.get("name") or "").lower() for p in psutil.process_iter(["name"]))
    except Exception:
        return False


def check_cable(rep: Report, out: OpenDmxOutput, wait: float = 3.0, timing_s: float = 5.0) -> bool:
    rep.say("== USB-DMX cable ==")
    ports = list_serial_ports()
    if not ports:
        rep.say("  No serial ports at all.")
    for p in ports:
        ids = f"{p['vid']:04x}:{p['pid']:04x}" if p.get("vid") is not None and p.get("pid") is not None else ""
        rep.say(f"  {p['device']}: {p['description']}" +
                (f"  <- FTDI {p.get('chip') or 'chip'} ({ids}), looks like the cable" if p["ftdi"] else ""))
    t = time.monotonic()
    while time.monotonic() - t < wait and not (out.connected and out.stats.fps > 0):
        time.sleep(0.1)
    cables = [p["device"] for p in ports if p["ftdi"]]
    if out.connected:
        rep.result("USB-DMX cable seen", True, str(out.port) if out.port in cables else
                   f"{out.port} opened, though it doesn't report an FTDI id", step="cable")
        rep.result("Cable opens and sends DMX", True, f"{out.port}", step="port")
    else:
        from .system import port_in_use
        problem, next_step = diagnose(out.port, out.stats.last_error, ports,
                                      beatwash_running=port_in_use("127.0.0.1", 8765), qlc_running=qlc_running())
        rep.result("USB-DMX cable seen", bool(cables),
                   ", ".join(cables) if cables else "no FTDI device on any port", step="cable")
        rep.result("Cable opens and sends DMX", False, problem, step="port")
        rep.say(f"  Next: {next_step}")
        return False
    if timing_s > 0:
        rep.say(f"  Measuring DMX timing for {timing_s:.0f} s...")
        out.timing.reset()
        time.sleep(timing_s)
        judge_timing(rep, out.timing.summary(), out.rate_hz)
    return True


def judge_timing(rep: Report, t: dict, target_hz: float) -> None:
    """Hold measured timing against DMX512's limits for a transmitter."""
    if t.get("frames", 0) < 3:
        rep.result("DMX timing", False, f"only {t.get('frames', 0)} frames went out", step="timing")
        return
    fps = t.get("fps", 0.0)
    rep.result("Frame rate", 30 <= fps <= DMX_MAX_FPS,
               f"{fps:.1f} per second (Beatwash aims for {target_hz:.0f}, DMX allows up to {DMX_MAX_FPS:.0f})", step="timing")
    rep.result("Steady timing", t["late"] == 0 and t["max_gap_ms"] < DMX_MAX_GAP_S * 1000,
               f"jitter {t['jitter_ms']} ms, worst frame {t['worst_ms']} ms off, longest gap {t['max_gap_ms']} ms, "
               f"{t['late']} late frames", step="timing")
    rep.result("Break", t["min_break_us"] >= DMX_BREAK_MIN_US,
               f"shortest {t['min_break_us']} us, typical {t['median_break_us']} us (DMX needs {DMX_BREAK_MIN_US} us or more)",
               step="timing")
    rep.result("Mark after break", t["min_mab_us"] >= DMX_MAB_MIN_US,
               f"shortest {t['min_mab_us']} us, typical {t['median_mab_us']} us (DMX needs {DMX_MAB_MIN_US} us or more)",
               step="timing")
    rep.say("  Timed on the laptop's side. A DMX tester or a scope shows the wire itself.")


def check_fixtures(rep: Report, show: Show, src: Manual, ask: Ask, pause: float = 1.5) -> None:
    order = show.patch.ordered()
    every = [f.id for f in order]

    def all_(st: LightState) -> None:
        src.now = {fid: st.copy() for fid in every}

    rep.say("")
    rep.say("== Each light, left to right ==")
    rep.say("Set each light to its DMX address first (on its display or DIP switches):")
    for f in order:
        try:
            mode = show.library.get(f.profile).mode(f.mode)
            what = f"{mode.footprint}-channel mode ({mode.name})"
        except KeyError:
            what = f"mode {f.mode}"
        rep.say(f"  {f.name}: address {f.address:03d} on universe {f.universe}, {what}")
    rep.say("Each light comes on red by itself, in the order the show uses for chases.")
    for i, f in enumerate(order, start=1):
        src.now = {f.id: LightState(intensity=1.0, color=(1.0, 0.0, 0.0))}
        time.sleep(pause / 5)
        ok = yes(ask, f"{i}/{len(order)}: Is only {f.name} lit (red), and is it number {i} from the left?")
        detail = f"address {f.universe}.{f.address:03d}"
        if ok is False:
            detail += ". Saw: " + ask("  What did you see? ").strip()
        rep.result(f"{f.name} on its own", ok, detail, step="address")

    rep.say("")
    rep.say("== Colors ==")
    for name, rgb in (("red", (1, 0, 0)), ("green", (0, 1, 0)), ("blue", (0, 0, 1)), ("white", (1, 1, 1))):
        all_(LightState(intensity=1.0, color=rgb))
        time.sleep(pause)
        ok = yes(ask, f"Is every light {name}?")
        rep.result(f"All {name}", ok, "" if ok is not False else "Saw: " + ask("  Which lights were wrong, and what color? ").strip(),
                   step="looks")

    rep.say("")
    rep.say("== Strobe and program channels ==")
    all_(LightState(intensity=1.0, color=(1, 1, 1)))
    time.sleep(pause)
    steady = yes(ask, "Are all lights steady white (no flicker, no built-in program running)?")
    rep.result("Steady with strobe channel at 0", steady,
               "the profiles assume 0 means strobe open and no program", step="looks")
    if steady is False:
        find_program_value(rep, show, src, ask, pause)
    all_(LightState(intensity=1.0, color=(1, 1, 1), strobe_hz=4.0))
    time.sleep(pause)
    rep.result("Fixture strobe works", yes(ask, "Are they flashing now (about 4 times a second)?"),
               "only used as a fallback; the show strobes in software", step="looks")

    rep.say("")
    rep.say("== Dimmer ==")
    for k in range(61):
        all_(LightState(intensity=k / 60, color=(1, 1, 1)))
        time.sleep(pause / 30)
    rep.result("Smooth fade up", yes(ask, "Did they all fade up smoothly from dark to full?"), step="looks")

    rep.say("")
    rep.say("== Dark ==")
    src.now = {}
    time.sleep(pause)
    rep.result("Fully dark", yes(ask, "Is every light completely off, including any dim glow?"), step="looks")


# Values tried on a program channel that flickers at its default. Printed charts often call the
# whole low range "Auto" when the bottom of it really leaves the light under DMX control.
PROGRAM_TRIES = (0, 1, 5, 10, 20, 50, 100, 150, 200, 250)


def program_channels(show: Show) -> Dict[str, tuple]:
    """Profile key -> (channel key, candidate values, fixtures) for each profile in the
    rig with a program channel. Sound-mode ranges are left out of the candidates."""
    found: Dict[str, tuple] = {}
    for f in show.patch.ordered():
        try:
            mode = show.library.get(f.profile).mode(f.mode)
        except KeyError:
            continue
        ch = next((c for c in mode.channels if c.role == "program"), None)
        if ch is None:
            continue
        if f.profile not in found:
            sound = [r for r in ch.ranges if "sound" in f"{r.detail} {r.comment}".lower()]
            tries = [v for v in (ch.default, *PROGRAM_TRIES) if not any(r.lo <= v <= r.hi for r in sound)]
            found[f.profile] = (ch.key, list(dict.fromkeys(tries)), [])
        found[f.profile][2].append(f)
    return found


def find_program_value(rep: Report, show: Show, src: Manual, ask: Ask, pause: float = 1.5) -> None:
    """Something wasn't steady: for each fixture type with a program channel, try values on it
    (steady white, everything else dark) until the person sees it hold still."""
    rep.say("")
    rep.say("== Program channel ==")
    for profile, (key, tries, fixtures) in program_channels(show).items():
        names = ", ".join(f.name for f in fixtures)
        if not yes(ask, f"Did {names} flicker or change on their own?"):
            continue
        found = None
        for v in tries:
            src.now = {f.id: LightState(intensity=1.0, color=(1, 1, 1), extra={key: v / 255}) for f in fixtures}
            time.sleep(pause * 2)
            ok = yes(ask, f"{key} at {v}: are {names} steady white now?")
            if ok is None:
                break
            if ok:
                found = v
                break
        rep.result(f"{names}: {key} value for plain DMX control", found is not None,
                   f"steady at {found}: set the profile's {key} defaultValue to {found} ({profile})"
                   if found is not None else f"none of {tries} held steady ({profile})", step="looks")


def check_replug(rep: Report, out: OpenDmxOutput, show: Show, src: Manual, ask: Ask) -> None:
    rep.say("")
    rep.say("== Unplug and replug ==")
    order = [f.id for f in show.patch.ordered()]
    src.now = {fid: LightState(intensity=0.6, color=(0.2, 0.4, 1.0)) for fid in order}
    a = ask("Unplug the USB-DMX cable from the laptop, wait 3 seconds, plug it back in, "
            "then press Enter (or type s to skip): ").strip().lower()
    if a == "s":
        rep.result("Recovers after a replug", None, step="replug")
        return
    t = time.monotonic()
    while time.monotonic() - t < 15 and not (out.connected and out.stats.fps > 20):
        time.sleep(0.2)
    back = bool(out.connected and out.stats.fps > 20)
    if back and out.lost == 0:
        detail = "it never noticed the cable go. Was it really unplugged?"
    elif back:
        detail = f"back after {time.monotonic() - t:.1f} s"
    else:
        detail = out.stats.last_error or "did not come back"
    rep.result("Recovers after a replug", back, detail, step="replug")
    if back:
        rep.result("Lights blue again after replug", yes(ask, "Are the lights blue again?"), step="replug")


def check_soak(rep: Report, out: OpenDmxOutput, minutes: float = 10.0, tick: float = 60.0) -> bool:
    """Keep sending for a while and count every late frame and lost cable."""
    rep.say("")
    rep.say(f"== {minutes:g}-minute soak ==")
    rep.say("The lights stay as they are. Leave the laptop alone until it finishes.")
    lost0, start = out.lost, time.monotonic()
    out.timing.reset()
    end = start + minutes * 60
    while time.monotonic() < end:
        time.sleep(max(0.0, min(tick, end - time.monotonic())))
        t = out.timing.summary()
        rep.say(f"  {(time.monotonic() - start) / 60:4.1f} min  {t.get('fps', 0.0):5.1f} fps  "
                f"{t['late']} late  longest gap {t['max_gap_ms']} ms  cable lost {out.lost - lost0}x")
    t = out.timing.summary()
    lost = out.lost - lost0
    ok = t["frames"] > 0 and lost == 0 and t["late"] == 0 and t["max_gap_ms"] < DMX_MAX_GAP_S * 1000
    rep.result(f"{minutes:g}-minute soak", ok, f"{t['frames']} frames, {t['late']} late, longest gap "
               f"{t['max_gap_ms']} ms, cable lost {lost} times", step="soak")
    return ok


def check_xdj(rep: Report, ask: Ask, seconds: float = 80.0) -> None:
    rep.say("")
    rep.say("== XDJ-XZ ==")
    if yes(ask, "Is the XDJ-XZ on and connected to this laptop (LINK cable or USB)?") is not True:
        rep.result("XDJ-XZ link", None, "not connected", step="xdj")
        return
    from .xdj.link import XdjLink, discover
    found = discover(timeout=5.0)
    if not found:
        rep.result("XDJ-XZ found on the network", False,
                   "nothing heard on port 50000. Check the cable, and that Windows Firewall allows Python on private networks",
                   step="xdj")
        rep.result("Firewall lets the XDJ-XZ in", None, "can't tell until the XDJ-XZ is heard", step="firewall")
        return
    iface, ip, mask, mac, models = found
    rep.result("XDJ-XZ found on the network", True, f"{', '.join(models)} on {iface} ({ip})", step="xdj")
    rep.result("Firewall lets the XDJ-XZ in", True, "its packets reach Beatwash", step="firewall")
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
    rep.result("Reads the playing deck", bool(seen), seen or "no playing deck seen", step="xdj")
    rep.result("Keeps following after a minute", moving_late,
               f"answered {link.hello_replies} rekordbox hellos" if moving_late else
               "status stopped. Note whether rekordbox was open on this laptop", step="xdj")
    rep.result("Reads rekordbox phrases off the USB stick", phrases > 0,
               f"{phrases} sections" if phrases else "no phrases. Was the track analysed with phrase analysis on?",
               step="xdj")


def check_audio(rep: Report, ask: Ask, seconds: float = 12.0) -> None:
    rep.say("")
    rep.say("== Sound input ==")
    from .engine.audio import AudioInput
    devs = AudioInput.devices()
    if not devs:
        rep.result("Sound input", None, "no inputs found", step="audio")
        return
    for d in devs:
        rep.say(f"  {d['index']}: {d['name']}")
    a = ask("Number of the input to test (Enter for the default, s to skip): ").strip().lower()
    if a == "s":
        rep.result("Sound input", None, step="audio")
        return
    dev = int(a) if a.isdigit() else None
    ask("Play music into that input (line from the XZ booth out is best), then press Enter: ")
    src = AudioInput(dev)
    src.start()
    if src.error:
        rep.result("Sound input opens", False, src.error, step="audio")
        return
    time.sleep(seconds)
    m = src.state()
    src.stop()
    rep.result("Sound input opens", True, f"device {dev if dev is not None else 'default'}", step="audio")
    rep.result("Hears a beat", m.playing and m.bpm > 0,
               f"{m.bpm} BPM, confidence {m.confidence:.2f}, level {m.energy:.2f}", step="audio")


def main(argv=None, ask: Ask = input) -> int:
    ap = argparse.ArgumentParser(prog="beatwash.check", description="Check the cable, lights, XDJ-XZ and sound input.")
    ap.add_argument("--port", help="COM port of the USB-DMX cable (default: find it)")
    ap.add_argument("--show", type=Path, help="show file (default: your saved show)")
    ap.add_argument("--only", choices=["cable", "lights", "soak", "xdj", "audio"], action="append",
                    help="run just these parts (repeatable)")
    ap.add_argument("--soak-minutes", type=float, default=10.0, help="how long the soak runs (default 10)")
    args = ap.parse_args(argv)
    from .__main__ import REPO_SHOWS, data_dir
    show_path = args.show or (data_dir() / "show.json")
    if not show_path.exists():
        show_path = REPO_SHOWS / "tmack-rig.json"
    parts = set(args.only or ["cable", "lights", "soak", "xdj", "audio"])
    rep = Report()
    rep.say(f"Show: {show_path}")

    if parts & {"cable", "lights", "soak"}:
        out = OpenDmxOutput(port=args.port)
        src = Manual()
        show = Show(Patch.load(show_path), ProfileLibrary([data_dir() / "profiles"]), [out])
        show.set_source(src)
        show.start()
        try:
            if check_cable(rep, out):
                if "lights" in parts:
                    check_fixtures(rep, show, src, ask)
                    check_replug(rep, out, show, src, ask)
                if "soak" in parts and args.soak_minutes > 0:
                    src.now = {f.id: LightState(intensity=0.3, color=(0.2, 0.4, 1.0)) for f in show.patch.ordered()}
                    if yes(ask, f"Run the {args.soak_minutes:g}-minute soak now (dim blue, hands off)?"):
                        check_soak(rep, out, args.soak_minutes)
                    else:
                        rep.result(f"{args.soak_minutes:g}-minute soak", None, step="soak")
        finally:
            show.stop()
    if "xdj" in parts:
        check_xdj(rep, ask)
    if "audio" in parts:
        check_audio(rep, ask)

    rep.say("")
    rep.say("== HARDWARE_BRINGUP.md checklist ==")
    for line in rep.table():
        rep.say(line)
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

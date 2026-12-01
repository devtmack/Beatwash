# SPDX-License-Identifier: GPL-3.0-or-later
"""First-run setup: from install to lights reacting to music in a few minutes.

The wizard page (``#setup`` on the control page, ``web/setup.js``) walks through six steps:
music source, output, fixtures, placement, a test and saving a venue. This module holds the
parts that need to be right and tested:

- ``SetupFlow``: which step the wizard is on, what was chosen so far, and whether setup has
  been done (so it only opens by itself on a fresh install). Kept in ``<data dir>/setup.json``.
- ``plan()``: auto-addressing a list of fixtures from a start address, with a channel map and
  overlap warnings, without changing the show.
- ``SetupTest``: the colour sweep and the chase in stage order used by the Test step. It is a
  show source like the test pattern, so Kill, blackout and the master still sit above it,
  and it hands the rig back to the source it replaced.

Nothing here arms fog or lasers, and the test never lights a fog machine or a laser: those
fixtures are left out of the sweep and the chase.
"""

from __future__ import annotations

import colorsys
import json
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from .patch import UNIVERSE_SIZE, PatchedFixture, Patch
from .render import LightState
from .show import Source

STEPS = ("welcome", "output", "fixtures", "place", "test", "save")
MUSIC_CHOICES = ("xdj", "rekordbox", "audio")
OUTPUT_KINDS = ("usb-dmx", "art-net", "sacn", "sim")
# Group names the wizard gives each kind of fixture, so the engine can give PARs and bars
# different jobs (see effects.split_parts) without anyone typing group names.
GROUP_FOR_KIND = {"par": "PARs", "bar": "Bars", "wash": "Washes", "moving_head": "Movers",
                  "scanner": "Scanners", "strobe": "Strobes", "blinder": "Blinders",
                  "laser": "Lasers", "fog": "Fog", "hazer": "Fog", "effect": "Effects",
                  "matrix": "Matrix", "dimmer": "Dimmers"}
# The notice the rekordbox source itself gives (``describe()["notice"]``) is the one shown;
# this copy of its words is only for when the source can't be asked.
REKORDBOX_NOTICE = ("Reads rekordbox's memory and analysis files on this computer to follow your decks. "
                    "Read-only: it never changes rekordbox, its files or its library. It's off unless "
                    "you turn it on.")


# ============================================================================ flow
class SetupFlow:
    """The wizard's progress. Every step can be skipped, and the whole wizard can be skipped.

    ``done`` turns true when the wizard is finished or skipped, and stays true when it is run
    again from Live, so it only ever opens by itself once."""

    def __init__(self, path: Optional[Path], fresh: bool = True) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self.step = STEPS[0]
        self.done = False
        self.skipped = False
        self.visited: List[str] = []
        self.skipped_steps: List[str] = []
        self.choices: Dict[str, dict] = {}
        loaded = self._load()
        if not loaded and not fresh:
            # An install from before the wizard existed: the rig is already set up.
            self.done = True
            self._save()

    # ------------------------------------------------------------------ persistence
    def _load(self) -> bool:
        if self.path is None:
            return False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict):
            return False
        if data.get("step") in STEPS:
            self.step = data["step"]
        self.done = bool(data.get("done"))
        self.skipped = bool(data.get("skipped"))
        self.visited = [s for s in data.get("visited") or [] if s in STEPS]
        self.skipped_steps = [s for s in data.get("skipped_steps") or [] if s in STEPS]
        ch = data.get("choices")
        self.choices = {k: v for k, v in ch.items() if k in STEPS and isinstance(v, dict)} if isinstance(ch, dict) else {}
        return True

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.describe(), indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass            # the wizard still works this session; it may open again next launch

    # ------------------------------------------------------------------ moves
    @property
    def first_run(self) -> bool:
        return not self.done

    def describe(self) -> dict:
        return {"step": self.step, "index": STEPS.index(self.step), "steps": list(STEPS),
                "done": self.done, "skipped": self.skipped, "first_run": self.first_run,
                "visited": list(self.visited), "skipped_steps": list(self.skipped_steps),
                "choices": {k: dict(v) for k, v in self.choices.items()}}

    def _go(self, step: str) -> None:
        if step not in STEPS:
            raise ValueError(f"Unknown setup step {step!r}")
        self.step = step
        if step not in self.visited:
            self.visited.append(step)

    def act(self, action: str, step: str = "", choice: Optional[dict] = None) -> dict:
        """Move the wizard. ``next`` records ``choice`` for the step it leaves, ``skip`` leaves
        it without one, ``back`` and ``goto`` move freely (the Test step's "Something's off"
        links back to the step that fixes it), ``skip_all`` closes the wizard, ``restart``
        opens it again at the first step, and ``finish`` closes it as done."""
        with self._lock:
            i = STEPS.index(self.step)
            if action == "next":
                if choice is not None:
                    if not isinstance(choice, dict):
                        raise ValueError("A step's choice must be an object")
                    self.choices[self.step] = dict(choice)
                    if self.step in self.skipped_steps:
                        self.skipped_steps.remove(self.step)
                if i + 1 < len(STEPS):
                    self._go(STEPS[i + 1])
            elif action == "skip":
                if self.step not in self.skipped_steps and self.step not in self.choices:
                    self.skipped_steps.append(self.step)
                if i + 1 < len(STEPS):
                    self._go(STEPS[i + 1])
                else:
                    self.done, self.skipped = True, True
            elif action == "back":
                if i > 0:
                    self._go(STEPS[i - 1])
            elif action == "goto":
                self._go(step)
            elif action == "skip_all":
                self.done, self.skipped = True, True
            elif action == "restart":
                self.step, self.visited, self.skipped_steps, self.skipped = STEPS[0], [STEPS[0]], [], False
            elif action == "finish":
                self.done, self.skipped = True, False
            else:
                raise ValueError(f"Unknown setup action {action!r}")
            self._save()
            return self.describe()


# ============================================================================ detection
def detect_music(engine) -> List[dict]:
    """What can feed the engine, and whether each one is there right now."""
    srcs = getattr(engine, "music_sources", {}) or {}
    out = []

    def info(key):
        s = srcs.get(key)
        if s is None:
            return None
        try:
            return s.describe()
        except Exception as e:      # a source that can't say must not break the wizard
            return {"error": str(e)}

    xdj = info("xdj")
    out.append({"key": "xdj", "label": "Pro DJ Link",
                "detail": "Pioneer players on the same network (XDJ-XZ, CDJs): track, beat grid and phrases.",
                "present": xdj is not None,
                "found": bool(xdj and xdj.get("connected")),
                "status": (xdj or {}).get("status", "") if xdj else "Not running",
                "simulated": bool(xdj and xdj.get("simulated"))})
    rb = info("rekordbox")
    out.append({"key": "rekordbox", "label": "rekordbox on this laptop", "opt_in": True,
                "notice": (rb or {}).get("notice") or REKORDBOX_NOTICE,
                "detail": "Follows rekordbox desktop's decks: track, beat grid and phrases.",
                "present": rb is not None, "enabled": bool(rb and rb.get("enabled")),
                "found": bool(rb and rb.get("connected")),
                "status": ("Not available" if rb is None else
                           (rb.get("status") or "") if rb.get("enabled") else "Off. Pick it to turn it on")})
    au = info("audio")
    out.append({"key": "audio", "label": "Sound input",
                "detail": "A line in or microphone: beats and drops from what the room hears.",
                "present": au is not None,
                "found": bool(au and au.get("running") and not au.get("error")),
                "status": (au or {}).get("error") or ("Listening" if au and au.get("running") else "Not running")})
    return out


def detect_outputs(routing, ports: List[dict]) -> dict:
    """USB-DMX cables (FTDI first) and Art-Net nodes found on the network."""
    nodes: List[dict] = []
    error = ""
    if routing is not None:
        try:
            routing.discovery.request()
            nodes = routing.discovery.nodes()
            error = routing.discovery.error
        except Exception as e:
            error = str(e)
    cables = [p for p in ports if p.get("ftdi")]
    return {"cables": cables, "ports": ports, "nodes": nodes, "discovery_error": error}


def output_routing(choice: dict) -> dict:
    """The output routing a wizard choice stands for (checked by ``parse_routing`` on save).
    "sim" means no hardware: no physical route, the stage view still shows every frame."""
    kind = (choice or {}).get("kind")
    if kind not in OUTPUT_KINDS:
        raise ValueError("Choose a USB cable, an Art-Net node, sACN or the simulator")
    if kind == "sim":
        return {"routes": []}
    universe = 1
    if kind == "usb-dmx":
        return {"routes": [{"kind": "usb-dmx", "universe": universe, "port": str(choice.get("port") or "")}]}
    if kind == "art-net":
        return {"routes": [{"kind": "art-net", "universe": universe, "host": str(choice.get("host") or ""),
                            "target": int(choice.get("target", 0))}]}
    return {"routes": [{"kind": "sacn", "universe": universe, "target": int(choice.get("target", 1)),
                        "host": str(choice.get("host") or ""), "priority": 100, "source_name": "Beatwash"}]}


# ============================================================================ addressing
def resolve(item: dict, lib, catalog=None) -> dict:
    """Profile facts for one wizard line: name, kind, mode and footprint. Catalog fixtures
    are read without installing them, so planning never changes anything."""
    if item.get("profile") and item["profile"] in lib.profiles:
        prof = lib.get(item["profile"])
        mode = _mode(prof, item.get("mode"))
        return {"profile": prof.key, "catalog": "", "name": prof.name, "kind": prof.kind,
                "hazard": prof.hazard, "mode": mode.name, "footprint": mode.footprint}
    cid = item.get("catalog")
    if cid and catalog is not None:
        from .catalog import profile_key
        from .fixtures import parse_profile
        key = profile_key(cid)
        if key in lib.profiles:
            return resolve({**item, "profile": key}, lib, catalog)
        try:
            prof = parse_profile(key, catalog.profile(cid))
        except KeyError:
            raise ValueError(f"No fixture {cid!r} in the library") from None
        mode = _mode(prof, item.get("mode"))
        return {"profile": key, "catalog": cid, "name": prof.name, "kind": prof.kind,
                "hazard": prof.hazard, "mode": mode.name, "footprint": mode.footprint}
    raise ValueError("Pick a fixture from the library")


def _mode(prof, name):
    try:
        return prof.mode(name or None)
    except KeyError:
        raise ValueError(f"{prof.name} has no mode {name!r}") from None


def _short(name: str) -> str:
    return name.split("(")[0].strip() or "Fixture"


def plan(items: List[dict], lib, catalog=None, start: int = 1, universe: int = 1,
         existing: Optional[List[PatchedFixture]] = None) -> dict:
    """Give each fixture the next free address, from ``start`` in ``universe``.

    Lines may pin their own ``address`` (the wizard lets you type one); everything after
    carries on from there. A fixture that would run past channel 512 moves to the start of
    the next universe. Returns the fixtures, a channel map per universe and every overlap,
    including overlaps with ``existing`` fixtures when adding to a rig."""
    if not isinstance(items, list) or not items:
        raise ValueError("Add at least one fixture")
    start = 1 if start is None or start == "" else int(start)
    universe = 1 if universe is None or universe == "" else int(universe)
    if not 1 <= start <= UNIVERSE_SIZE:
        raise ValueError("The start address must be from 1 to 512")
    if universe < 1:
        raise ValueError("The universe must be 1 or higher")
    fixtures: List[dict] = []
    nxt, uni = start, universe
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each fixture line must be an object")
        info = resolve(item, lib, catalog)
        count = int(item.get("count", 1))
        if not 1 <= count <= 64:
            raise ValueError("Use a quantity from 1 to 64")
        fp = info["footprint"]
        if fp > UNIVERSE_SIZE:
            raise ValueError(f"{info['name']} uses more than 512 channels")
        if item.get("address"):
            nxt = int(item["address"])
            uni = int(item.get("universe") or uni)
            if not 1 <= nxt <= UNIVERSE_SIZE:
                raise ValueError("Addresses run from 1 to 512")
        base = str(item.get("name") or _short(info["name"]))[:40]
        group = GROUP_FOR_KIND.get(info["kind"], "")
        for i in range(count):
            if nxt + fp - 1 > UNIVERSE_SIZE:
                if item.get("address") and i == 0:
                    pass            # a pinned address that doesn't fit is reported below
                else:
                    uni, nxt = uni + 1, 1
            fixtures.append({**info, "name": base if count == 1 else f"{base} {i + 1}",
                             "universe": uni, "address": nxt, "group": group,
                             "end": nxt + fp - 1})
            nxt += fp
    return {"fixtures": fixtures, "map": channel_map(fixtures, existing, lib),
            "overlaps": overlaps(fixtures, existing, lib),
            "next_address": nxt, "universe": uni}


def _ranges(fixtures: List[dict], existing, lib) -> List[dict]:
    out = [{"name": f["name"], "universe": int(f["universe"]), "start": int(f["address"]),
            "end": int(f["address"]) + int(f["footprint"]) - 1, "new": True} for f in fixtures]
    for f in existing or []:
        try:
            fp = f.channels(lib).footprint
        except KeyError:
            continue
        out.append({"name": f.name, "universe": f.universe, "start": f.address,
                    "end": f.address + fp - 1, "new": False})
    return out


def channel_map(fixtures: List[dict], existing=None, lib=None) -> Dict[str, List[dict]]:
    """Per universe, every fixture's channel span in address order (for the wizard's map)."""
    out: Dict[str, List[dict]] = {}
    for r in sorted(_ranges(fixtures, existing, lib), key=lambda r: (r["universe"], r["start"])):
        out.setdefault(str(r["universe"]), []).append(r)
    return out


def overlaps(fixtures: List[dict], existing=None, lib=None) -> List[dict]:
    """Every pair of fixtures sharing a channel, plus fixtures that run past channel 512."""
    rs = _ranges(fixtures, existing, lib)
    found = []
    for r in rs:
        if r["start"] < 1 or r["end"] > UNIVERSE_SIZE:
            found.append({"a": r["name"], "b": "", "universe": r["universe"],
                          "from": r["start"], "to": r["end"],
                          "message": f"{r['name']} needs channels {r['start']}-{r['end']}, past 512"})
    for i, a in enumerate(rs):
        for b in rs[i + 1:]:
            if a["universe"] != b["universe"] or not (a["new"] or b["new"]):
                continue
            lo, hi = max(a["start"], b["start"]), min(a["end"], b["end"])
            if lo <= hi:
                found.append({"a": a["name"], "b": b["name"], "universe": a["universe"], "from": lo, "to": hi,
                              "message": f"{a['name']} and {b['name']} share channel{'s' if hi > lo else ''} "
                                         f"{lo}{'-' + str(hi) if hi > lo else ''} in universe {a['universe']}"})
    return found


def build_patch(planned: List[dict], current: Patch, replace: bool) -> Patch:
    """The show's patch with the planned fixtures in it: instead of the rig (``replace``, the
    first-run default) or added to it. New fixtures spread evenly left to right in the order
    they were listed, ready to be placed on the Stage step."""
    keep = [] if replace else [PatchedFixture(**vars(f)) for f in current.fixtures]
    patch = Patch(keep, current.name, current.stage, current.output_routing)
    n = len(planned)
    rightmost = max((f.x for f in keep), default=None)
    for i, p in enumerate(planned):
        x = round((i + 0.5) / n, 3) if rightmost is None else round(min(1.0, rightmost + 0.1 * (i + 1)), 3)
        patch.fixtures.append(PatchedFixture(
            id=patch.new_id(p["name"]), name=p["name"], profile=p["profile"], mode=p["mode"],
            universe=int(p["universe"]), address=int(p["address"]),
            groups=[p["group"]] if p.get("group") else [], x=x))
    return patch


# ============================================================================ test
class SetupTest(Source):
    """The Test step's colour sweep and chase. Runs instead of the engine while the step is
    open, then hands the rig back. After ``LIMIT_S`` it hands back by itself, so a closed
    browser tab never leaves the rig on a test."""

    name = "setup test"
    LIMIT_S = 120.0
    CHASE_STEP_S = 0.5
    SWEEP_S = 6.0

    def __init__(self, mode: str, previous: Source, now: Optional[float] = None) -> None:
        if mode not in ("sweep", "chase"):
            raise ValueError("The test is a colour sweep or a chase")
        self.mode = mode
        self.previous = previous
        self.started = time.monotonic() if now is None else now
        self.step_text = ""

    def expired(self, now: float) -> bool:
        return now - self.started > self.LIMIT_S

    def states(self, show, now):
        if self.expired(now):
            return self.previous.states(show, now)
        lib = show.library
        order = []
        for f in show.patch.ordered():
            try:
                if lib.get(f.profile).hazard:
                    continue        # never light a fog machine or a laser from a test
            except KeyError:
                continue
            order.append(f)
        t = now - self.started
        out: Dict[str, LightState] = {}
        if not order:
            return out
        if self.mode == "sweep":
            hue = (t / self.SWEEP_S) % 1.0
            rgb = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
            self.step_text = "Colour sweep"
            for f in order:
                out[f.id] = LightState(intensity=1.0, color=rgb)
            return out
        k = int(t / self.CHASE_STEP_S) % len(order)
        self.step_text = f"Chase: {order[k].name}"
        for i, f in enumerate(order):
            out[f.id] = LightState(intensity=1.0 if i == k else 0.0, color=(1.0, 1.0, 1.0))
        return out

    def describe(self):
        return {"name": self.name, "mode": self.mode, "step": self.step_text}

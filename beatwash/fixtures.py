# SPDX-License-Identifier: GPL-3.0-or-later
"""Fixture profiles: what each DMX channel of a fixture does.

Profiles are stored in a subset of the Open Fixture Library (OFL) JSON format, so
fixtures exported from https://open-fixture-library.org can be dropped into
``beatwash/profiles`` (or the user profile folder) and used as they are.

The engine never writes channel numbers. It produces a ``LightState`` per fixture
(intensity, color, strobe, ...) and the profile turns that into channel values.
That is what lets one engine drive any mix of fixtures.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Dict, List, Optional, Tuple

PROFILE_KEY = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")   # a profile's key is also its file name


def make_key(text: str) -> str:
    """Lower-case letters and digits joined by hyphens: \"Acme & Co/Bar 6\" becomes \"acme-co-bar-6\"."""
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")

BUILTIN_DIR = Path(__file__).parent / "profiles"

# Channel roles the renderer understands. Anything else is "generic" and is held at
# its default value.
COLOR_ROLES = ("red", "green", "blue", "white", "amber", "uv", "cyan", "magenta", "yellow", "lime")
ROLES = ("intensity", "intensity_fine", *COLOR_ROLES, "strobe", "program", "program_speed",
         "pan", "pan_fine", "tilt", "tilt_fine", "fog", "haze", "color_wheel", "gobo", "gobo_rotation",
         "prism", "focus", "generic")
# A channel that turns the gobo (or prism) rather than picks one: "Gobo rotation", "Prism rot.".
_ROTATION_NAME = re.compile(r"rot", re.I)

# Fixture categories that must never be driven like an ordinary light.
# A fogger makes thick bursts (armed, rationed); a hazer makes a thin steady haze (its own
# on/off and level, no burst limits).
HAZARD_CATEGORIES = {"Laser": "laser", "Smoke": "fog", "Hazer": "haze"}
# A channel of a laser built into a multi-part fixture (GigBAR-style: PARs, derbies,
# strobes and a laser on one bar). Those channels are always held off; see render.py.
LASER_KEY = re.compile(r"\blaser", re.I)
# A channel that starts a fixture's own built-in show. A mode with one of these could run
# a built-in laser by itself, so a multi-part fixture in such a mode is held dark.
AUTO_KEY = re.compile(r"mode|auto|program|show|operat|sound|macro|preset", re.I)
# A strobe panel on a multi-part fixture ("White Strobe Dimmer", "UV Strobe"): only lit by
# white (or UV) light, so a coloured look doesn't leave a blinding white panel on.
STROBE_PANEL_KEY = re.compile(r"strobe", re.I)

# What a fixture looks like, for the Stage view's models and the Patch list's icons.
KINDS = ("par", "bar", "wash", "moving_head", "scanner", "strobe", "blinder", "laser", "fog",
         "hazer", "effect", "matrix", "dimmer", "generic")


def fixture_kind(categories: List[str], name: str = "", hazard: str = "") -> str:
    """The body shape a fixture is drawn with, from its OFL categories and name."""
    cats = set(categories or [])
    n = (name or "").lower()
    if hazard == "laser":
        return "laser"
    if re.search(r"gig ?bar", n):        # PARs, derbies, heads and a held-off laser on one bar
        return "bar"
    if "Laser" in cats:
        return "laser"
    if hazard == "haze" or "Hazer" in cats or re.search(r"\bhaze", n):
        return "hazer"
    if "Smoke" in cats or hazard == "fog":
        return "fog"
    if cats & {"Moving Head"}:
        return "moving_head"
    if cats & {"Scanner", "Barrel Scanner"}:
        return "scanner"
    if "Pixel Bar" in cats or re.search(r"\bbar\b|gig ?bar|batten|strip|\blinear", n):
        return "bar"
    if "Blinder" in cats:
        return "blinder"
    if "Strobe" in cats:
        return "strobe"
    if "Matrix" in cats:
        return "matrix"
    if cats & {"Flower", "Effect"}:
        return "effect"
    if re.search(r"\bpar\b|par ?\d|\bpar[- ]?can", n):
        return "par"
    if re.search(r"\bwash\b", n):
        return "wash"
    if "Color Changer" in cats:
        return "par"
    if "Dimmer" in cats:
        return "dimmer"
    return "generic"

_OFL_COLORS = {
    "red": "red", "green": "green", "blue": "blue", "white": "white", "warm white": "white",
    "cold white": "white", "amber": "amber", "uv": "uv", "cyan": "cyan", "magenta": "magenta",
    "yellow": "yellow", "lime": "lime",
}
_FOG_WORDS = re.compile(r"fog|smoke|haze|faze|output|volume|pump", re.I)
_FINE_ROLES = {"pan": "pan_fine", "tilt": "tilt_fine", "intensity": "intensity_fine"}


@dataclass
class Range:
    lo: int
    hi: int
    kind: str          # OFL capability type, e.g. "ShutterStrobe"
    detail: str = ""   # e.g. shutterEffect "Open" / "Strobe"
    comment: str = ""
    start: str = ""    # speedStart / brightnessStart, e.g. "1Hz", "slow", "100%"
    end: str = ""
    colors: List[str] = field(default_factory=list)   # "#rrggbb" for color wheel slots / presets
    slot: str = ""     # wheel slot type, e.g. "Open", "Color", "Gobo"

    @property
    def size(self) -> int:
        return self.hi - self.lo + 1


@dataclass
class Channel:
    key: str
    role: str
    default: int = 0
    ranges: List[Range] = field(default_factory=list)
    fine_of: str = ""      # key of the coarse channel this is the low byte of
    pixel: str = ""        # pixel (head) key on multi-head fixtures

    def coverage(self, *kinds: str) -> int:
        return sum(r.size for r in self.ranges if r.kind in kinds)

    def level_range(self) -> Tuple[int, int, bool]:
        """DMX span of the dimmer part of a channel, and whether it runs bright to dark."""
        return self._level_range

    @cached_property
    def _level_range(self) -> Tuple[int, int, bool]:
        # Read on every frame, and a profile never changes once it is loaded.
        best = max((r for r in self.ranges if r.kind == "Intensity"), key=lambda r: r.size, default=None)
        if best is None:
            return 0, 255, False
        rev = _percent(best.start, 0.0) > _percent(best.end, 1.0)
        return best.lo, best.hi, rev

    def value_for(self, kind: str, detail: str = "") -> Optional[Tuple[int, int]]:
        for r in self.ranges:
            if r.kind == kind and (not detail or r.detail.lower() == detail.lower()):
                return r.lo, r.hi
        return None


@dataclass
class Pixel:
    slots: Dict[str, int]    # zero-based channel indexes within the fixture
    offset: tuple[float, float, float]


PIXEL_ROLES = ("red", "green", "blue", "white", "amber", "uv", "lime", "intensity")


def pixel_offsets(points):
    low = [min(p[axis] for p in points) for axis in range(3)]
    high = [max(p[axis] for p in points) for axis in range(3)]
    return [tuple((v - a) / (b - a) - 0.5 if a != b else 0.0
                  for v, a, b in zip(p, low, high)) for p in points]


@dataclass
class Mode:
    name: str
    channels: List[Channel]
    heads: List[List[int]] = field(default_factory=list)   # channel indexes per pixel/head
    positions: List[Optional[tuple]] = field(default_factory=list)
    pixels: tuple[Pixel, ...] = field(init=False)

    def __post_init__(self) -> None:
        heads = self.heads
        if not heads:
            groups: Dict[str, List[int]] = {}
            for i, ch in enumerate(self.channels):
                if ch.pixel:
                    groups.setdefault(ch.pixel, []).append(i)
            heads = list(groups.values())
        cells, keys, points = [], [], []
        for j, head in enumerate(heads):
            slots = {self.channels[i].role: i for i in head
                     if 0 <= i < len(self.channels) and self.channels[i].role in PIXEL_ROLES
                     and not LASER_KEY.search(self.channels[i].key)}
            if not {"red", "green", "blue"} <= slots.keys():
                continue
            key = self.channels[slots["red"]].pixel
            if self.positions and (j >= len(self.positions) or self.positions[j] is None):
                continue                    # an OFL group alias, rather than a physical pixel
            if not self.positions and key.lower() in {"all", "all pixels", "master"}:
                continue
            cells.append(slots)
            keys.append(key)
            if self.positions:
                points.append(tuple(self.positions[j] or ()))      # None was skipped above
        if len(cells) <= 1:
            slots = {}
            for i, c in enumerate(self.channels):
                if c.role in PIXEL_ROLES and not LASER_KEY.search(c.key):
                    slots.setdefault(c.role, i)
            self.pixels = (Pixel(slots, (0.0, 0.0, 0.0)),)
            return
        if not points:
            matches = [re.fullmatch(r"\((\d+),\s*(\d+)(?:,\s*(\d+))?\)", key) for key in keys]
            points = ([tuple(int(x or 1) for x in match.groups()) for match in matches if match]
                      if all(matches) else [(i, 0, 0) for i in range(len(cells))])
        self.pixels = tuple(Pixel(slots, offset) for slots, offset in zip(cells, pixel_offsets(points)))

    @property
    def footprint(self) -> int:
        return len(self.channels)

    def has(self, role: str) -> bool:
        return any(c.role == role for c in self.channels)


@dataclass
class Profile:
    key: str
    name: str
    manufacturer: str
    categories: List[str]
    modes: List[Mode]
    physical: dict = field(default_factory=dict)
    notes: str = ""
    source: dict = field(default_factory=dict)

    def _laser_by_name(self) -> bool:
        return "Laser" in self.categories or re.search(r"\blaser", self.name, re.I) is not None or \
            any(LASER_KEY.search(c.key) for m in self.modes for c in m.channels)

    @staticmethod
    def part_mode_safe(mode: Mode) -> bool:
        """A mode of a multi-part laser fixture that Beatwash can drive: its lights have
        their own colour channels and nothing on it can start a built-in show."""
        return any(c.role in ("red", "green", "blue") and not LASER_KEY.search(c.key) for c in mode.channels) \
            and not any(AUTO_KEY.search(c.key) and not LASER_KEY.search(c.key) for c in mode.channels)

    # Read for every fixture on every frame; a profile never changes once parse_profile
    # has built it, so each is worked out once.
    @cached_property
    def laser_part(self) -> bool:
        """A multi-part fixture with a laser built in beside ordinary lights (a GigBAR 2:
        PARs, derbies, strobes and a laser). In a mode where that is safe its lights are
        driven like any fixture and its laser channels are always held off; any other mode
        (an auto-show mode) is held dark. It is not a "laser" hazard as a whole."""
        return self._laser_by_name() and any(
            any(LASER_KEY.search(c.key) for c in m.channels) and self.part_mode_safe(m) for m in self.modes)

    @cached_property
    def hazard(self) -> str:
        """"laser", "fog" or "haze" for fixtures that must not be driven like a light, else "".
        A fixture filed as both a fogger and a hazer is treated as a fogger (the stricter rule)."""
        if "Smoke" in self.categories:
            return "fog"
        if "Hazer" in self.categories:
            return "haze"
        if self._laser_by_name():       # some libraries file lasers as "Effect"
            return "" if self.laser_part else "laser"
        return ""

    def mode(self, name: Optional[str] = None) -> Mode:
        if name is None:
            return self.modes[0]
        for m in self.modes:
            if m.name == name:
                return m
        raise KeyError(f"{self.key} has no mode {name!r} (modes: {[m.name for m in self.modes]})")

    @property
    def kind(self) -> str:
        cats = [c for c in self.categories if c != "Laser"] if self.laser_part else self.categories
        return fixture_kind(cats, self.name, self.hazard)

    def shape(self) -> dict:
        """Physical facts the Stage view draws with: beam angle, size, pan/tilt range."""
        phys = self.physical or {}
        out: dict = {}
        lens = (phys.get("lens") or {}).get("degreesMinMax")
        if lens:
            out["beam"] = float(max(lens))
        dims = phys.get("dimensions")
        if isinstance(dims, list) and len(dims) == 3:
            out["size_mm"] = dims
        focus = phys.get("focus") or {}
        for k, short in (("panMax", "pan_max"), ("tiltMax", "tilt_max")):
            if isinstance(focus.get(k), (int, float)):
                out[short] = focus[k]
        return out

    def to_summary(self) -> dict:
        return {
            "key": self.key, "name": self.name, "manufacturer": self.manufacturer,
            "categories": self.categories, "notes": self.notes, "hazard": self.hazard,
            "source": self.source, "kind": self.kind, "shape": self.shape(),
            "modes": [{"name": m.name, "channels": [_channel_summary(c) for c in m.channels],
                       "pixels": [{"slots": p.slots, "offset": p.offset} for p in m.pixels]}
                      for m in self.modes],
        }


def _channel_summary(c: Channel) -> dict:
    out = {"key": c.key, "role": c.role, "default": c.default}
    if c.role == "color_wheel":   # lets the stage view show what color the wheel is on
        out["slots"] = [[r.lo, r.hi, r.colors[0]] for r in c.ranges if r.kind == "WheelSlot" and r.colors]
    return out


# --------------------------------------------------------------------------- parsing
def _percent(text: str, default: float) -> float:
    """OFL brightness words and percents as 0..1 ("off", "dark", "bright", "50%")."""
    t = (text or "").strip().lower()
    if not t:
        return default
    if t in ("off", "dark"):
        return 0.0
    if t in ("bright", "on"):
        return 1.0
    if t.endswith("%"):
        try:
            return float(t[:-1]) / 100.0
        except ValueError:
            return default
    return default


def hz_of(text: str) -> Optional[float]:
    """"20Hz" -> 20.0, "120bpm" -> 2.0; None for words like "slow"."""
    t = (text or "").strip().lower().replace(" ", "")
    try:
        if t.endswith("hz"):
            return float(t[:-2])
        if t.endswith("bpm"):
            return float(t[:-3]) / 60.0
    except ValueError:
        return None
    return None


def _role_and_ranges(name: str, spec: dict) -> Tuple[str, int, List[Range]]:
    caps = spec.get("capabilities") or ([spec["capability"]] if "capability" in spec else [])
    ranges: List[Range] = []
    for cap in caps:
        lo, hi = cap.get("dmxRange", [0, 255])
        ranges.append(Range(
            lo, hi, cap.get("type", "Generic"),
            cap.get("shutterEffect") or cap.get("effectName") or cap.get("effectPreset") or cap.get("comment", ""),
            comment=cap.get("comment", ""),
            start=str(cap.get("speedStart") or cap.get("brightnessStart") or cap.get("speed") or ""),
            end=str(cap.get("speedEnd") or cap.get("brightnessEnd") or cap.get("speed") or ""),
            colors=list(cap.get("colors") or []),
            slot=cap.get("slotType", ""),
        ))
    for r in ranges:
        # Some converted profiles file a shutter channel's dimmer part as "Open" with a
        # "Dimmer 0-100%" comment; treat it as the dimmer it is, or the light sits dark.
        if r.kind == "ShutterStrobe" and r.detail.lower() == "open" and r.size >= 64 \
                and re.search(r"\bdimm", r.comment, re.I):
            r.kind, r.start, r.end = "Intensity", "0%", "100%"
    types = {r.kind for r in ranges}
    probe = Channel(name, "generic", 0, ranges)
    role = "generic"
    if "Intensity" in types and (len(types) == 1 or probe.coverage("Intensity") >= 64):
        role = "intensity"          # includes dimmer channels with a small strobe/closed part
    elif "ColorIntensity" in types:
        color = (next(c for c in caps if c.get("type") == "ColorIntensity").get("color") or "").lower()
        role = _OFL_COLORS.get(color, "generic")
    elif "ShutterStrobe" in types or "StrobeSpeed" in types:
        role = "strobe"
    elif "Focus" in types:
        role = "focus"
    elif "WheelSlotRotation" in types or ("WheelSlot" in types and
                                          re.search(r"gobo.*\b(rot|rotation|rotate|spin|indexing)\b", name, re.I)):
        role = "gobo_rotation"      # turns the gobo in its slot ("Gobo rotation"), not a wheel of gobos
    elif "Prism" in types and "PrismRotation" not in types and not _ROTATION_NAME.search(name) \
            and not re.search(r"frost|zoom|macro", name, re.I):
        role = "prism"
    elif "WheelSlot" in types:
        role = "color_wheel" if any(r.colors and r.slot != "Open" for r in ranges) else "gobo"
    elif "Effect" in types or "ColorPreset" in types:
        role = "program"
    elif "EffectSpeed" in types or "Speed" in types:
        role = "program_speed"
    elif "Pan" in types:
        role = "pan_fine" if "fine" in name.lower() else "pan"
    elif "Tilt" in types:
        role = "tilt_fine" if "fine" in name.lower() else "tilt"
    elif "Fog" in types or "FogOutput" in types:
        role = "fog"
    default = spec.get("defaultValue", 0)
    if isinstance(default, str):  # OFL allows "50%"
        default = round(float(default.rstrip("%")) * 2.55)
    if "defaultValue" not in spec:
        if role == "strobe":
            open_range = next((r for r in ranges if r.kind == "ShutterStrobe" and r.detail.lower() == "open"), None)
            default = open_range.lo if open_range else 0
        elif role in ("color_wheel", "gobo"):
            open_slot = next((r for r in ranges if r.slot == "Open"), None)
            default = open_slot.lo if open_slot else 0
        elif role in ("program", "generic") and ranges:
            at_zero = next((r for r in ranges if r.lo <= 0 <= r.hi), None)
            idle = next((r for r in ranges if r.kind == "NoFunction"), None)
            if at_zero is not None and at_zero.kind not in ("NoFunction", "Generic") and idle is not None:
                default = idle.lo   # never start a fixture in an auto program or reset by accident
    return role, int(default), ranges


def parse_profile(key: str, data: dict) -> Profile:
    if data.get("matrix") and any(isinstance(ch, dict) for m in data.get("modes", []) for ch in m["channels"]):
        from .catalog.ofl import normalize
        data = normalize(data, data.get("manufacturer", ""), key)
    available = data.get("availableChannels", {})
    channels: Dict[str, Channel] = {}
    for name, spec in available.items():
        role, default, ranges = _role_and_ranges(name, spec)
        channels[name] = Channel(name, role, default, ranges,
                                 fine_of=spec.get("fineOf", ""), pixel=str(spec.get("pixelKey", "")))
    for ch in channels.values():
        coarse = channels.get(ch.fine_of) if ch.fine_of else None
        if coarse is not None:
            ch.role = _FINE_ROLES.get(coarse.role, "generic")
            ch.default = 0
    cats = data.get("categories", [])
    if any(c in ("Smoke", "Hazer") for c in cats):
        out_role = "fog" if "Smoke" in cats else "haze"
        for ch in channels.values():   # a fog or haze pump must never follow the light level
            if ch.role == "intensity" and _FOG_WORDS.search(ch.key):
                ch.role = out_role
            elif ch.role == "fog":
                ch.role = out_role
    modes = []
    for m in data.get("modes", []):
        chs: List[Channel] = []
        for ch_name in m["channels"]:
            if ch_name is None:   # OFL uses null for an unused slot
                chs.append(Channel(f"unused{len(chs) + 1}", "generic"))
            else:
                chs.append(channels[ch_name])
        modes.append(Mode(m.get("shortName") or m["name"], chs, [list(h) for h in m.get("heads", [])],
                          m.get("pixelPositions", [])))
    if not modes:
        raise ValueError(f"profile {key} has no modes")
    return Profile(
        key=key,
        name=data.get("name", key),
        manufacturer=data.get("manufacturer", ""),
        categories=data.get("categories", []),
        modes=modes,
        physical=data.get("physical", {}),
        notes=data.get("comment", ""),
        source=data.get("source", {}),
    )


def load_profile_file(path: Path) -> Profile:
    data = json.loads(path.read_text(encoding="utf-8"))
    return parse_profile(path.stem, data)


class ProfileLibrary:
    """All known profiles: built-in ones plus any in extra folders (later folders win)."""

    def __init__(self, folders: Optional[List[Path]] = None):
        self.folders = [BUILTIN_DIR] + list(folders or [])
        self.profiles: Dict[str, Profile] = {}
        self.errors: Dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        self.profiles.clear()
        self.errors.clear()
        for folder in self.folders:
            if not folder.is_dir():
                continue
            for path in sorted(folder.glob("*.json")):
                try:
                    p = load_profile_file(path)
                    self.profiles[p.key] = p
                except Exception as e:  # a bad file must not stop the show
                    self.errors[path.name] = str(e)

    def get(self, key: str) -> Profile:
        return self.profiles[key]

    def add(self, key: str, data: dict, folder: Path) -> Profile:
        """Validate and save a new (custom or imported) profile."""
        if not PROFILE_KEY.fullmatch(str(key)):          # it becomes a file name: no "..", no slashes
            raise ValueError(f"Bad fixture profile name {key!r}")
        profile = parse_profile(key, data)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{key}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        if folder not in self.folders:
            self.folders.append(folder)
        self.profiles[key] = profile
        return profile

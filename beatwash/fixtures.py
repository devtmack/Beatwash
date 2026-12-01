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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BUILTIN_DIR = Path(__file__).parent / "profiles"

# Channel roles the renderer understands. Anything else is "generic" and is held at
# its default value.
COLOR_ROLES = ("red", "green", "blue", "white", "amber", "uv", "cyan", "magenta", "yellow", "lime")
ROLES = ("intensity", *COLOR_ROLES, "strobe", "program", "program_speed",
         "pan", "pan_fine", "tilt", "tilt_fine", "fog", "generic")

_OFL_COLORS = {
    "red": "red", "green": "green", "blue": "blue", "white": "white", "warm white": "white",
    "cold white": "white", "amber": "amber", "uv": "uv", "cyan": "cyan", "magenta": "magenta",
    "yellow": "yellow", "lime": "lime",
}


@dataclass
class Range:
    lo: int
    hi: int
    kind: str          # OFL capability type, e.g. "ShutterStrobe"
    detail: str = ""   # e.g. shutterEffect "Open" / "Strobe"


@dataclass
class Channel:
    key: str
    role: str
    default: int = 0
    ranges: List[Range] = field(default_factory=list)

    def value_for(self, kind: str, detail: str = "") -> Optional[Tuple[int, int]]:
        for r in self.ranges:
            if r.kind == kind and (not detail or r.detail.lower() == detail.lower()):
                return r.lo, r.hi
        return None


@dataclass
class Mode:
    name: str
    channels: List[Channel]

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

    def mode(self, name: Optional[str] = None) -> Mode:
        if name is None:
            return self.modes[0]
        for m in self.modes:
            if m.name == name:
                return m
        raise KeyError(f"{self.key} has no mode {name!r} (modes: {[m.name for m in self.modes]})")

    def to_summary(self) -> dict:
        return {
            "key": self.key, "name": self.name, "manufacturer": self.manufacturer,
            "categories": self.categories, "notes": self.notes,
            "modes": [{"name": m.name, "channels": [{"key": c.key, "role": c.role, "default": c.default}
                                                    for c in m.channels]} for m in self.modes],
        }


# --------------------------------------------------------------------------- parsing
def _role_and_ranges(name: str, spec: dict) -> Tuple[str, int, List[Range]]:
    caps = spec.get("capabilities") or ([spec["capability"]] if "capability" in spec else [])
    ranges: List[Range] = []
    for cap in caps:
        lo, hi = cap.get("dmxRange", [0, 255])
        ranges.append(Range(lo, hi, cap.get("type", "Generic"),
                            cap.get("shutterEffect") or cap.get("effectName") or cap.get("comment", "")))
    types = {r.kind for r in ranges}
    role = "generic"
    if "Intensity" in types and len(types) == 1:
        role = "intensity"
    elif "ColorIntensity" in types:
        color = (caps[0].get("color") or "").lower()
        role = _OFL_COLORS.get(color, "generic")
    elif "ShutterStrobe" in types or "StrobeSpeed" in types:
        role = "strobe"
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
    if role == "strobe" and "defaultValue" not in spec:
        open_range = next((r for r in ranges if r.kind == "ShutterStrobe" and r.detail.lower() == "open"), None)
        default = open_range.lo if open_range else 0
    return role, int(default), ranges


def parse_profile(key: str, data: dict) -> Profile:
    available = data.get("availableChannels", {})
    channels: Dict[str, Channel] = {}
    for name, spec in available.items():
        role, default, ranges = _role_and_ranges(name, spec)
        channels[name] = Channel(name, role, default, ranges)
    modes = []
    for m in data.get("modes", []):
        chs = []
        for ch_name in m["channels"]:
            if ch_name is None:   # OFL uses null for an unused slot
                chs.append(Channel(f"unused{len(chs) + 1}", "generic"))
            else:
                chs.append(channels[ch_name])
        modes.append(Mode(m.get("shortName") or m["name"], chs))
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
        profile = parse_profile(key, data)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{key}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        if folder not in self.folders:
            self.folders.append(folder)
        self.profiles[key] = profile
        return profile

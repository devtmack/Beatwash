# SPDX-License-Identifier: GPL-3.0-or-later
"""The patch: which fixtures are in the show, where they sit, and their DMX addresses."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Dict, List, Optional, Union

from .aim import clean_point_at, clean_positions
from .fixtures import Mode, ProfileLibrary
from .render import CURVES
from .outputs.routing import parse_routing
from .system import save_json

UNIVERSE_SIZE = 512


@dataclass
class PatchedFixture:
    id: str
    name: str
    profile: str           # profile key
    mode: str              # mode short name
    universe: int = 1      # 1-based, like the fixture menus and most consoles
    address: int = 1       # 1-based start address
    groups: List[str] = field(default_factory=list)
    x: float = 0.5         # stage position, 0 = far left, 1 = far right (chases follow it)
    y: float = 0.0         # 0 = front edge of the stage, 1 = back wall
    # Set by dragging fixtures on the Stage view. Empty / None means "pick by fixture type".
    mount: str = ""        # "floor", "stand" or "truss"
    z: Optional[float] = None        # height in metres for fixtures on a stand
    aim_pan: float = 0.0             # degrees the body is turned, 0 = facing the room
    aim_tilt: Optional[float] = None  # degrees below level for fixed lights (90 = straight down)
    curve: str = "linear"            # brightness curve: linear, soft, medium or deep (render.CURVES)
    # Moving heads: "" follows the music; a position's name or {"a": spot, "b": spot} points
    # it there (aim.py). Set on the Stage view.
    point_at: Union[str, dict] = ""

    def channels(self, lib: ProfileLibrary) -> Mode:
        return lib.get(self.profile).mode(self.mode)


@dataclass
class Issue:
    fixture_id: str
    message: str


MOUNTS = ("", "floor", "stand", "truss")

# The room the Stage view draws, in metres. "truss_y" is where the truss stands, 0 = front.
DEFAULT_STAGE = {"width": 8.0, "depth": 5.0, "truss_height": 3.2, "truss_y": 0.85}
_STAGE_LIMITS = {"width": (2.0, 40.0), "depth": (1.5, 30.0), "truss_height": (1.5, 12.0), "truss_y": (0.0, 1.0)}


def clean_stage(data: Optional[dict]) -> dict:
    out = dict(DEFAULT_STAGE)
    for k, (lo, hi) in _STAGE_LIMITS.items():
        try:
            out[k] = max(lo, min(hi, float((data or {}).get(k, out[k]))))
        except (TypeError, ValueError):
            pass
    return out


_FIELDS = None


def _fixture_from_dict(d: dict) -> PatchedFixture:
    """Unknown keys (from a newer Beatwash) are dropped; bad placement values fall back."""
    global _FIELDS
    if not isinstance(d, dict):
        raise ValueError("Each fixture must be an object")
    if _FIELDS is None:
        _FIELDS = {f.name for f in fields(PatchedFixture)}
    f = PatchedFixture(**{k: v for k, v in d.items() if k in _FIELDS})
    if f.mount not in MOUNTS:
        f.mount = ""
    if f.z is not None:
        f.z = max(0.0, min(15.0, float(f.z)))
    if f.aim_tilt is not None:
        f.aim_tilt = max(-90.0, min(90.0, float(f.aim_tilt)))
    f.aim_pan = float(f.aim_pan or 0.0) % 360.0
    if f.curve not in CURVES:
        f.curve = "linear"
    f.point_at = clean_point_at(f.point_at)
    return f


class Patch:
    def __init__(self, fixtures: Optional[List[PatchedFixture]] = None, name: str = "Default show",
                 stage: Optional[dict] = None, output_routing: Optional[dict] = None,
                 positions: Optional[list] = None):
        self.name = name
        self.fixtures: List[PatchedFixture] = list(fixtures or [])
        self.stage = clean_stage(stage)
        self.positions: List[dict] = clean_positions(positions)    # saved mover positions (aim.py)
        self.output_routing = (None if output_routing is None else
                               {"routes": [route.to_dict() for route in parse_routing(output_routing)]})

    # ---------------------------------------------------------------- ordering
    def ordered(self, group: Optional[str] = None) -> List[PatchedFixture]:
        """Fixtures left to right; chases step through them in this order."""
        fs = [f for f in self.fixtures if group is None or group in f.groups]
        return sorted(fs, key=lambda f: (f.x, f.name))

    def groups(self) -> List[str]:
        seen: List[str] = []
        for f in self.ordered():
            for g in f.groups:
                if g not in seen:
                    seen.append(g)
        return seen

    def get(self, fid: str) -> PatchedFixture:
        for f in self.fixtures:
            if f.id == fid:
                return f
        raise KeyError(fid)

    def new_id(self, base: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-") or "fixture"
        existing = {f.id for f in self.fixtures}
        n = 1
        while f"{slug}-{n}" in existing:
            n += 1
        return f"{slug}-{n}"

    def next_free_address(self, lib: ProfileLibrary, footprint: int, universe: int = 1) -> int:
        used = self.used_channels(lib).get(universe, set())
        for start in range(1, UNIVERSE_SIZE - footprint + 2):
            if not any(c in used for c in range(start, start + footprint)):
                return start
        raise ValueError(f"universe {universe} has no room for {footprint} channels")

    # ---------------------------------------------------------------- checks
    def used_channels(self, lib: ProfileLibrary) -> Dict[int, set]:
        used: Dict[int, set] = {}
        for f in self.fixtures:
            try:
                n = f.channels(lib).footprint
            except KeyError:
                continue
            used.setdefault(f.universe, set()).update(range(f.address, f.address + n))
        return used

    def validate(self, lib: ProfileLibrary) -> List[Issue]:
        issues: List[Issue] = []
        owner: Dict[tuple, str] = {}
        for f in self.fixtures:
            try:
                mode = f.channels(lib)
            except KeyError as e:
                issues.append(Issue(f.id, f"Unknown fixture type or mode: {e}"))
                continue
            if f.universe < 1:
                issues.append(Issue(f.id, "Universe must be 1 or higher"))
            end = f.address + mode.footprint - 1
            if f.address < 1 or end > UNIVERSE_SIZE:
                issues.append(Issue(f.id, f"Channels {f.address}-{end} don't fit in 1-512"))
            for c in range(f.address, end + 1):
                other = owner.get((f.universe, c))
                if other and other != f.id:
                    issues.append(Issue(f.id, f"Channel {c} in universe {f.universe} overlaps {other}"))
                    break
                owner[(f.universe, c)] = f.id
        return issues

    # ---------------------------------------------------------------- frames
    def place(self, lib: ProfileLibrary, values: Dict[str, bytes]) -> Dict[int, bytearray]:
        """Build one 512-channel frame per universe from per-fixture channel values."""
        frames: Dict[int, bytearray] = {}
        for f in self.fixtures:
            data = values.get(f.id)
            if data is None:
                continue
            frame = frames.setdefault(f.universe, bytearray(UNIVERSE_SIZE))
            start = f.address - 1
            n = min(len(data), UNIVERSE_SIZE - start)
            if n > 0 and start >= 0:
                frame[start:start + n] = data[:n]
        return frames

    def universes(self) -> List[int]:
        return sorted({f.universe for f in self.fixtures}) or [1]

    # ---------------------------------------------------------------- files
    def to_dict(self) -> dict:
        out = {"name": self.name, "stage": dict(self.stage), "fixtures": [asdict(f) for f in self.fixtures],
               "positions": [dict(p) for p in self.positions]}
        if self.output_routing is not None:
            out["output_routing"] = {"routes": [dict(route) for route in self.output_routing["routes"]]}
        return out

    @classmethod
    def from_dict(cls, data: dict) -> "Patch":
        fixtures = [_fixture_from_dict(f) for f in data.get("fixtures", [])]
        return cls(fixtures, data.get("name", "Show"), data.get("stage"), data.get("output_routing"),
                   data.get("positions"))

    def save(self, path: Path) -> None:
        save_json(path, self.to_dict())

    @classmethod
    def load(cls, path: Path) -> "Patch":
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))

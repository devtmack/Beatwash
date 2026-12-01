"""The patch: which fixtures are in the show, where they sit, and their DMX addresses."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .fixtures import Mode, ProfileLibrary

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
    x: float = 0.5         # stage position, 0 = far left, 1 = far right
    y: float = 0.0         # 0 = front truss/floor line, 1 = back (for later 2D layouts)

    def channels(self, lib: ProfileLibrary) -> Mode:
        return lib.get(self.profile).mode(self.mode)


@dataclass
class Issue:
    fixture_id: str
    message: str


class Patch:
    def __init__(self, fixtures: Optional[List[PatchedFixture]] = None, name: str = "Default show"):
        self.name = name
        self.fixtures: List[PatchedFixture] = list(fixtures or [])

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
        return {"name": self.name, "fixtures": [asdict(f) for f in self.fixtures]}

    @classmethod
    def from_dict(cls, data: dict) -> "Patch":
        fixtures = [PatchedFixture(**f) for f in data.get("fixtures", [])]
        return cls(fixtures, data.get("name", "Show"))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "Patch":
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))

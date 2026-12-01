# SPDX-License-Identifier: GPL-3.0-or-later
"""Fixture profile checks: ``python -m beatwash.catalog --check``.

Finds the mistakes that make a light misbehave on the night: a mode whose channel count
is wrong or out of range, two channels fighting over one job, a fine channel without its
coarse one, a colour mix missing a colour, two modes with one name (only the first can be
picked), and a moving head with no pan/tilt range (aiming needs it).
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from ..fixtures import BUILTIN_DIR, COLOR_ROLES, LASER_KEY, parse_profile
from . import EXTRA_DIR

# Roles where two channels doing the same job in one part of a fixture is a mistake.
SINGLE_ROLES = (*COLOR_ROLES, "intensity", "intensity_fine", "pan", "pan_fine", "tilt", "tilt_fine")
# Words that name a channel's job, so what is left of its name is the part it belongs to
# ("Par 1 Red" is part "par 1", "Spots Pan Fine" is part "spots").
# A colour word names the job of a colour channel but the part for anything else
# ("White Strobe Dimmer" and "UV Strobe Dimmer" are two panels, each with its own dimmer).
# Warm and cold white are two jobs, so those words stay in the part.
_COLOR_WORDS = re.compile(r"\b(red|green|blue|white|amber|uv|violet|purple|cyan|magenta|yellow|lime)\b", re.I)
_JOB_WORDS = re.compile(
    r"\b(dimmer|intensity|master|brightness|strobe|shutter|pan|tilt|fine|msb|lsb|coarse|16[- ]?bit|"
    r"color|colour|wheel|gobo|speed|channel|ch)\b", re.I)
_FINE_NAME = re.compile(r"\b(fine|lsb|16[- ]?bit)\b", re.I)
_COUNT_IN_NAME = re.compile(r"(?<![\d.])(\d{1,3})\s*-?\s*(?:ch|chan|channels?)\b", re.I)


def _part(key: str, role: str = "") -> str:
    text = _JOB_WORDS.sub(" ", key.lower())
    if role in COLOR_ROLES:
        text = _COLOR_WORDS.sub(" ", text)
    return " ".join(text.split())


def problems(key: str, data: dict) -> List[str]:
    """Everything wrong with one OFL-style profile, as plain sentences. Empty when fine."""
    out: List[str] = []
    available = data.get("availableChannels") or {}
    raw_modes = data.get("modes") or []
    if not raw_modes:
        return ["has no modes"]
    for m in raw_modes:
        label = m.get("shortName") or m.get("name") or "?"
        chans = m.get("channels") or []
        missing = sorted({c for c in chans if isinstance(c, str) and c not in available})
        if missing:
            out.append(f"mode {label}: uses channels that aren't defined: {', '.join(missing)}")
    if out:
        return out              # it can't be parsed; the rest would only repeat this
    try:
        prof = parse_profile(key, data)
    except Exception as e:      # any parse failure is the finding
        return [f"doesn't load: {e}"]

    names = Counter(m.name for m in prof.modes)
    out += [f"{n} modes are called {name!r}, so only the first can be picked" for name, n in names.items() if n > 1]

    for raw, mode in zip(raw_modes, prof.modes, strict=True):
        label = mode.name
        n = mode.footprint
        if n == 0:
            out.append(f"mode {label}: has no channels")
            continue
        if n > 512:
            out.append(f"mode {label}: {n} channels won't fit in one universe")
        stated = {int(x) for t in (raw.get("name", ""), raw.get("shortName", "")) for x in _COUNT_IN_NAME.findall(t or "")}
        if stated and n not in stated:
            out.append(f"mode {label}: its name says {'/'.join(map(str, sorted(stated)))} channels but it lists {n}")

        seen: dict = {}
        keys = [c.key for c in mode.channels]
        for c in mode.channels:
            if c.role in SINGLE_ROLES and not LASER_KEY.search(c.key) and not _FINE_NAME.search(c.key):
                slot = (c.pixel, _part(c.key, c.role), c.role)
                if slot in seen and seen[slot] != c.key:
                    out.append(f"mode {label}: {seen[slot]!r} and {c.key!r} are both {c.role}")
                seen.setdefault(slot, c.key)
            if c.fine_of and c.fine_of not in keys:
                out.append(f"mode {label}: fine channel {c.key!r} has no {c.fine_of!r} in this mode")
            for a, b in zip(c.ranges, c.ranges[1:], strict=False):
                if b.lo <= a.hi:
                    out.append(f"mode {label}: {c.key!r} has overlapping DMX ranges {a.lo}-{a.hi} and {b.lo}-{b.hi}")
                    break

        parts: dict = {}
        for c in mode.channels:
            if c.role in ("red", "green", "blue") and not LASER_KEY.search(c.key):
                parts.setdefault((c.pixel, _part(c.key, c.role)), set()).add(c.role)
        for (_, part), roles in parts.items():
            lack = [r for r in ("red", "green", "blue") if r not in roles]
            if lack and len(roles) >= 2:
                out.append(f"mode {label}: {(part or 'the light')!r} has {' and '.join(sorted(roles))} but no {' or '.join(lack)}")

    moves = any(m.has("pan") or m.has("tilt") for m in prof.modes)
    if moves:
        focus = (prof.physical or {}).get("focus") or {}
        lack = [k for k in ("panMax", "tiltMax") if not isinstance(focus.get(k), (int, float)) or focus[k] <= 0]
        if lack:
            out.append(f"is a mover but has no {' or '.join(lack)} (physical.focus), so it can't be aimed")
    return out


def own_profiles() -> Iterator[Tuple[str, Path]]:
    """Beatwash's own profiles: the built-in ones and the catalog extras (the GigBARs)."""
    for path in sorted(BUILTIN_DIR.glob("*.json")):
        yield path.stem, path
    for path in sorted(EXTRA_DIR.glob("*/*.json")):
        yield f"beatwash:{path.parent.name}/{path.stem}", path


def check_library(limit: Optional[int] = None) -> List[Tuple[str, List[str]]]:
    """The imported OFL and QLC+ fixtures (``beatwash:`` entries are checked as files)."""
    import json

    from . import Catalog
    cat = Catalog(extra=None)
    found = []
    for e in cat._load()["fixtures"]:
        errs = problems(e["id"], json.loads(e["profile"]))
        if errs:
            found.append((e["id"], errs))
            if limit and len(found) >= limit:
                break
    return found

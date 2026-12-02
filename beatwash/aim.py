# SPDX-License-Identifier: GPL-3.0-or-later
"""Moving heads that point at things: the DJ, the dance floor, a spot on the floor.

A *target* is where a beam should land: a built-in place ("dj", "floor", "crowd",
"ceiling") or a point ``[x, y, h]`` in the same stage units the patch uses (x 0 = far left
to 1 = far right, y 0 = front edge to 1 = back wall and below 0 out in the room, h metres
above the floor). A *position* is a named target, or two for a slow sweep between them.
Positions store targets, never raw pan and tilt, so they still land on the DJ when the
truss moves or the venue changes.

The geometry is the Stage view's (web/stage3d.js): a head hangs from the truss upside
down or stands on its base, its body turned by ``aim_pan``. At pan and tilt 0.5 the beam
points along the yoke (straight up when standing, down when hung); pan turns the yoke and
tilt swings the head toward the room. ``pan_angles`` works that backwards: from where a
head is and what it should hit, to the pan and tilt (0..1) that hit it.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, List, Optional, Sequence, Tuple

if TYPE_CHECKING:
    from .patch import PatchedFixture

Point = Tuple[float, float, float]          # metres: X across, Y up, Z toward the room

# Built-in places, in the order the Stage view and the effect editor list them.
BUILT_IN = {"DJ": "dj", "Dance floor": "floor", "Crowd": "crowd", "Ceiling": "ceiling"}
BUILT_IN_KEYS = set(BUILT_IN.values())
DEFAULT_PAN, DEFAULT_TILT = 540.0, 270.0    # degrees, for heads whose profile doesn't say
PIVOT = 0.46                 # metres from a head's base to its tilt axis on the 3D model
TRUSS_DROP = 0.145 + 0.11    # how far below the truss height a hung head's base sits
DJ_HEIGHT = 1.2              # the DJ's hands and decks, over the booth
CROWD_HEIGHT = 2.4           # just over the crowd's heads (the laser rule's head height)
SWEEP_BEATS = 32.0           # one slow pass between a sweep's two spots
MAX_POSITIONS = 32


# ---------------------------------------------------------------------------- cleaning
def clean_target(t) -> object:
    """A built-in key or an [x, y, h] point. Raises ValueError otherwise."""
    if isinstance(t, str):
        if t in BUILT_IN_KEYS:
            return t
        raise ValueError(f"Unknown place {t!r}")
    if isinstance(t, (list, tuple)) and len(t) in (2, 3):
        try:
            x, y = float(t[0]), float(t[1])
            h = float(t[2]) if len(t) == 3 else 0.0
        except (TypeError, ValueError):
            raise ValueError("A spot is [x, y, height]") from None
        if not all(math.isfinite(v) for v in (x, y, h)):
            raise ValueError("A spot is [x, y, height]")
        return [round(max(-1.0, min(2.0, x)), 4), round(max(-4.0, min(2.0, y)), 4), round(max(0.0, min(20.0, h)), 3)]
    raise ValueError("A spot is a place name or [x, y, height]")


def clean_aim(a) -> Optional[dict]:
    """{"a": target, "b": target (optional: sweep between them)}, or None."""
    if not isinstance(a, dict) or "a" not in a:
        return None
    out = {"a": clean_target(a["a"])}
    if a.get("b") is not None:
        out["b"] = clean_target(a["b"])
    return out


def clean_positions(items) -> List[dict]:
    """Your saved positions: a name each (not a built-in's) and an aim. Bad ones dropped."""
    out: List[dict] = []
    seen = set(k.lower() for k in BUILT_IN)
    for p in (items if isinstance(items, list) else [])[:MAX_POSITIONS]:
        if not isinstance(p, dict):
            continue
        name = " ".join(str(p.get("name") or "").split())[:40]
        if not name or name.lower() in seen or name.lower().startswith("shape:"):
            continue
        try:
            aim = clean_aim(p)
        except ValueError:
            continue
        if aim is None:
            continue
        seen.add(name.lower())
        out.append({"name": name, **aim})
    return out


def clean_point_at(v):
    """A fixture's "Point at": "" (follow the music), a position's name, or an aim dict."""
    if isinstance(v, str):
        return " ".join(v.split())[:40]
    try:
        return clean_aim(v) or ""
    except ValueError:
        return ""


def resolve_aim(v, positions: Sequence[dict]) -> Optional[dict]:
    """The aim a "Point at" value or an effect's movers setting means, or None to follow
    the music (also for a position that has since been deleted)."""
    if isinstance(v, dict):
        return v
    if not v:
        return None
    if v in BUILT_IN:
        return {"a": BUILT_IN[v]}
    for p in positions:
        if p["name"] == v:
            return p
    return None


# ---------------------------------------------------------------------------- geometry
def stage_point(x: float, y: float, h: float, stage: dict) -> Point:
    return ((x - 0.5) * stage["width"], h, (0.5 - y) * stage["depth"])


def head_scale(shape: dict) -> float:
    """The Stage view scales its head model to the fixture's real height (about 0.5 m)."""
    s = shape.get("size_mm")
    if isinstance(s, list) and len(s) == 3 and all(isinstance(v, (int, float)) and v > 0 for v in s):
        return max(0.6, min(1.6, s[1] / 1000 / 0.5))
    return 1.0


def mount_of(f: PatchedFixture) -> str:
    return f.mount or "truss"        # where the Stage view puts a moving head until placed


def pivot(f: PatchedFixture, stage: dict, shape: Optional[dict] = None) -> Tuple[Point, bool]:
    """Where a head's tilt axis is in the room, and whether it hangs upside down."""
    mount = mount_of(f)
    X, Z = (f.x - 0.5) * stage["width"], (0.5 - f.y) * stage["depth"]
    if mount == "truss":
        Z, Y = (0.5 - stage["truss_y"]) * stage["depth"], stage["truss_height"] - TRUSS_DROP
    elif mount == "stand":
        Y = 2.0 if f.z is None else f.z
    else:
        Y = 0.0
    hung = mount == "truss"
    up = PIVOT * head_scale(shape or {})
    return (X, Y - up if hung else Y + up, Z), hung


def target_point(t, f: PatchedFixture, stage: dict) -> Point:
    D, H = stage["depth"], stage["truss_height"]
    if t == "dj":                    # the booth sits just behind mid-stage (stage3d boothZ)
        return (0.0, DJ_HEIGHT, -0.05 * D)
    if t == "floor":                 # the middle of the dance floor, 2 m out from the stage
        return (0.0, 0.0, D / 2 + 2.0)
    if t == "crowd":                 # over the crowd's heads, a little further out
        return (0.0, CROWD_HEIGHT, D / 2 + 3.0)
    if t == "ceiling":               # straight above the head, leaning a little to the room
        (X, _, Z), _ = pivot(f, stage)
        return (X, H + 3.0, Z + 0.5)
    x, y, h = t
    return stage_point(x, y, h, stage)


def in_audience(p: Point, stage: dict) -> bool:
    """Out past the front edge of the stage, where the crowd is."""
    return p[2] > stage["depth"] / 2 + 1e-6


def pan_tilt(f: PatchedFixture, shape: dict, stage: dict, target: Point,
             near: Optional[Tuple[float, float]] = None) -> Tuple[float, float]:
    """Pan and tilt (0..1) that point head ``f`` at ``target``. A 540° head can reach most
    places two or three ways; the one closest to ``near`` (where it is now) wins, so it
    doesn't swing the long way round. A place it can't reach gets the nearest it can."""
    pan_max = math.radians(float(shape.get("pan_max") or DEFAULT_PAN))
    tilt_max = math.radians(float(shape.get("tilt_max") or DEFAULT_TILT))
    (px, py, pz), hung = pivot(f, stage, shape)
    vx, vy, vz = target[0] - px, target[1] - py, target[2] - pz
    n = math.sqrt(vx * vx + vy * vy + vz * vz)
    if n < 1e-6:
        return 0.5, 0.5
    vx, vy, vz = vx / n, vy / n, vz / n
    # Undo the body's turn (the Stage view turns it by -aim_pan about the vertical) ...
    a = math.radians(f.aim_pan or 0.0)
    vx, vz = vx * math.cos(a) + vz * math.sin(a), -vx * math.sin(a) + vz * math.cos(a)
    # ... and the upside-down hang, into the yoke's own frame, where the beam is
    # (sin t sin p, cos t, sin t cos p).
    if hung:
        vx, vy = -vx, -vy
    t = math.acos(max(-1.0, min(1.0, vy)))
    p = math.atan2(vx, vz) if t > 1e-9 else 0.0
    best = None
    for pp, tt in ((p, t), (p + math.pi, -t), (p - math.pi, -t)):
        for k in (-2, -1, 0, 1, 2):
            cand = pp + 2 * math.pi * k
            pan = cand / pan_max + 0.5
            tilt = tt / tilt_max + 0.5
            # Out of range: clamp, and count how far off it is so reachable answers win.
            off = max(0.0, abs(pan - 0.5) - 0.5) + max(0.0, abs(tilt - 0.5) - 0.5)
            pan, tilt = max(0.0, min(1.0, pan)), max(0.0, min(1.0, tilt))
            ref = near or (0.5, 0.5)
            score = (round(off, 6), (pan - ref[0]) ** 2 + (tilt - ref[1]) ** 2)
            if best is None or score < best[0]:
                best = (score, pan, tilt)
    assert best is not None
    return best[1], best[2]


def sweep_point(a: Point, b: Point, beat: float, beats: float = SWEEP_BEATS) -> Point:
    """A slow ease back and forth between two spots, one pass every ``beats``."""
    k = 0.5 - 0.5 * math.cos(math.pi * beat / beats)
    return (a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k)


def aim_point(aim: dict, f: PatchedFixture, stage: dict, beat: float) -> Point:
    a = target_point(aim["a"], f, stage)
    if aim.get("b") is None:
        return a
    return sweep_point(a, target_point(aim["b"], f, stage), beat)


def aims_audience(aim: dict, f: PatchedFixture, stage: dict) -> bool:
    return any(in_audience(target_point(aim[k], f, stage), stage) for k in ("a", "b") if aim.get(k) is not None)


# SPDX-License-Identifier: GPL-3.0-or-later
"""Flatten an Open Fixture Library fixture into the plain profile format Beatwash reads.

OFL fixtures can use features the runtime parser doesn't need to know about: fine
channel aliases, switching channels, template channels repeated per pixel, and wheels.
This expands all of that at build time, so every catalog profile is a flat
``availableChannels`` map plus modes that list channel keys in DMX order.
"""

from __future__ import annotations

import re
from functools import cmp_to_key
from typing import Dict, List, Optional

# Capability fields worth keeping; everything else (helpWanted, menuClick, ...) is dropped.
_CAP_KEYS = ("type", "dmxRange", "color", "colors", "shutterEffect", "effectName", "effectPreset",
             "comment", "speedStart", "speedEnd", "speed", "brightnessStart", "brightnessEnd",
             "soundControlled", "slotType", "fogType")


def _natural_cmp(a: str, b: str) -> int:
    def key(s):
        return [(0, int(t), "") if t.isdigit() else (1, 0, t.lower()) for t in re.split(r"(\d+)", s) if t]
    ka, kb = key(a), key(b)
    return (ka > kb) - (ka < kb)


class _Matrix:
    def __init__(self, m: dict):
        if "pixelKeys" in m:
            structure = m["pixelKeys"]
        else:
            x, y, z = m["pixelCount"]
            axes = [a for a, n in zip("XYZ", (x, y, z)) if n > 1]
            structure = [[[self._default_key(axes, xi, yi, zi) for xi in range(1, x + 1)]
                          for yi in range(1, y + 1)] for zi in range(1, z + 1)]
        self.pos: Dict[str, tuple] = {}
        for zi, plane in enumerate(structure):
            for yi, row in enumerate(plane):
                for xi, key in enumerate(row):
                    if key is not None:
                        self.pos[key] = (xi + 1, yi + 1, zi + 1)
        self.keys = sorted(self.pos, key=cmp_to_key(_natural_cmp))
        self.groups: Dict[str, List[str]] = {}
        for gk, g in (m.get("pixelGroups") or {}).items():
            if isinstance(g, list):
                self.groups[gk] = g
            elif g == "all":
                self.groups[gk] = list(self.keys)
            else:
                base = self.keys if "name" in g else self.by_order("XYZ")
                self.groups[gk] = [k for k in base if self._fits(k, g)]

    @staticmethod
    def _default_key(axes, x, y, z):
        if len(axes) <= 1:
            return str(max(x, y, z))
        if len(axes) == 2:
            first = x if "X" in axes else y
            last = y if "Y" in axes else z
            return f"({first}, {last})"
        return f"({x}, {y}, {z})"

    def by_order(self, order: str) -> List[str]:
        idx = {"X": 0, "Y": 1, "Z": 2}
        a, b, c = (idx[ch] for ch in order)
        return sorted(self.keys, key=lambda k: (self.pos[k][c], self.pos[k][b], self.pos[k][a]))

    def _fits(self, key: str, g: dict) -> bool:
        p = self.pos[key]
        for axis, i in (("x", 0), ("y", 1), ("z", 2)):
            for c in g.get(axis, []):
                if not _num_ok(c, p[i]):
                    return False
        return all(re.search(pat, key) for pat in g.get("name", []))

    def repeat_for(self, spec) -> List[str]:
        if isinstance(spec, list):
            return spec
        if spec == "eachPixelABC":
            return list(self.keys)
        if spec == "eachPixelGroup":
            return list(self.groups)
        if spec.startswith("eachPixel"):
            return self.by_order(spec[len("eachPixel"):])
        raise ValueError(f"unknown repeatFor {spec!r}")


def _num_ok(c: str, v: int) -> bool:
    if c.startswith(">="):
        return v >= int(c[2:])
    if c.startswith("<="):
        return v <= int(c[2:])
    if c.startswith("="):
        return v == int(c[1:])
    if c == "even":
        return v % 2 == 0
    if c == "odd":
        return v % 2 == 1
    m = re.fullmatch(r"(\d+)n(?:\+(\d+))?", c)
    if m:
        n, r = int(m.group(1)), int(m.group(2) or 0)
        return v % n == r
    return True


def _slot(wheels: dict, wheel_name: str, number) -> Optional[dict]:
    slots = (wheels.get(wheel_name) or {}).get("slots") or []
    if not isinstance(number, (int, float)) or number != int(number):
        return None   # split slot between two colors
    i = int(number) - 1
    return slots[i] if 0 <= i < len(slots) else None


def _clean_cap(cap: dict, shift: int, channel_key: str, wheels: dict) -> dict:
    out = {k: cap[k] for k in _CAP_KEYS if k in cap}
    lo, hi = cap.get("dmxRange", [0, (256 << shift) - 1])
    out["dmxRange"] = [lo >> shift, hi >> shift]
    if cap.get("type") in ("WheelSlot", "WheelShake") and "slotNumber" in cap:
        wheel_name = cap.get("wheel") or channel_key
        if isinstance(wheel_name, list):
            wheel_name = wheel_name[0]
        slot = _slot(wheels, wheel_name, cap["slotNumber"])
        if slot:
            out["slotType"] = slot.get("type", "")
            if slot.get("type") == "Color":
                out["colors"] = slot.get("colors") or []
                out.setdefault("comment", slot.get("name", ""))
            elif slot.get("type") == "Open":
                out["colors"] = ["#ffffff"]
            if cap["type"] == "WheelShake" and slot.get("type") == "Open":
                out.pop("colors", None)
        if cap["type"] == "WheelShake":
            out["type"] = "WheelShake"
    if cap.get("type") == "WheelSlot" and not out.get("colors"):
        out.pop("colors", None)
    return out


def _resolution_shift(spec: dict) -> int:
    res = spec.get("dmxValueResolution")
    if res:
        return (int(res.rstrip("bit")) // 8 - 1) * 8
    return 8 * len(spec.get("fineChannelAliases") or [])


def _channel(key: str, spec: dict, wheels: dict) -> dict:
    shift = _resolution_shift(spec)
    caps = spec.get("capabilities") or ([spec["capability"]] if "capability" in spec else [])
    out: dict = {}
    if "defaultValue" in spec:
        dv = spec["defaultValue"]
        out["defaultValue"] = dv if isinstance(dv, str) else int(dv) >> shift
    clean = [_clean_cap(c, shift, key, wheels) for c in caps]
    if len(clean) == 1 and clean[0]["dmxRange"] == [0, 255]:
        out["capability"] = clean[0]
    else:
        out["capabilities"] = clean
    return out


def _switch_default(spec: dict, alias: str) -> Optional[str]:
    """The channel a switching alias points at while its controller is at its default."""
    caps = spec.get("capabilities") or [spec.get("capability", {})]
    shift = _resolution_shift(spec)
    dv = spec.get("defaultValue", 0)
    if isinstance(dv, str):
        dv = round(float(dv.rstrip("%")) * 2.55) << shift
    for cap in caps:
        lo, hi = cap.get("dmxRange", [0, (256 << shift) - 1])
        if lo <= dv <= hi and alias in cap.get("switchChannels", {}):
            return cap["switchChannels"][alias]
    for cap in caps:
        if alias in cap.get("switchChannels", {}):
            return cap["switchChannels"][alias]
    return None


def normalize(data: dict, manufacturer: str, source_path: str = "") -> dict:
    wheels = data.get("wheels") or {}
    available: Dict[str, dict] = {}       # flattened channel key -> spec
    raw: Dict[str, dict] = {}             # flattened channel key -> original OFL spec

    def add(key: str, spec: dict, pixel: str = ""):
        raw[key] = spec
        available[key] = _channel(key, spec, wheels)
        if pixel:
            available[key]["pixelKey"] = pixel
        for fine in spec.get("fineChannelAliases") or []:
            available[fine] = {"capability": {"type": "Generic", "comment": f"{key} fine"}, "fineOf": key}
            if pixel:
                available[fine]["pixelKey"] = pixel

    matrix = _Matrix(data["matrix"]) if "matrix" in data else None
    templates = data.get("templateChannels") or {}
    template_keys: Dict[str, tuple] = {}   # resolved key -> (template key, pixel)
    if matrix and templates:
        for pixel in list(matrix.keys) + list(matrix.groups):
            for tkey, tspec in templates.items():
                ch_key = tkey.replace("$pixelKey", pixel)
                spec = _resolve_template(tspec, pixel)
                template_keys[ch_key] = (tkey, pixel)
                if ch_key not in (data.get("availableChannels") or {}):
                    add(ch_key, spec, pixel)
    for key, spec in (data.get("availableChannels") or {}).items():
        add(key, spec)

    # switching channel aliases -> the channel they point at by default
    switch: Dict[str, Optional[str]] = {}
    for spec in raw.values():
        for cap in spec.get("capabilities") or []:
            for alias in (cap.get("switchChannels") or {}):
                if alias not in switch:
                    switch[alias] = _switch_default(spec, alias)

    modes = []
    used: set = set()
    for m in data.get("modes", []):
        names: List[Optional[str]] = []
        for entry in m["channels"]:
            if isinstance(entry, dict):     # matrix insert block
                if not matrix:
                    raise ValueError("matrixChannels insert without a matrix")
                pixels = matrix.repeat_for(entry["repeatFor"])
                tlist = entry["templateChannels"]
                if entry.get("channelOrder") == "perChannel":
                    seq = [t.replace("$pixelKey", p) if t else None for t in tlist for p in pixels]
                else:
                    seq = [t.replace("$pixelKey", p) if t else None for p in pixels for t in tlist]
                names.extend(seq)
            else:
                names.append(entry)
        resolved: List[Optional[str]] = []
        for n in names:
            if n is not None and n not in available and n in switch:
                n = switch[n]
            if n is not None and n not in available:
                raise ValueError(f"mode {m.get('name')!r} uses unknown channel {n!r}")
            resolved.append(n)
            if n:
                used.add(n)
        heads = _heads(resolved, available)
        mode = {"name": m["name"], "shortName": m.get("shortName") or m["name"], "channels": resolved}
        if len(heads) > 1:
            mode["heads"] = heads
            if matrix is not None:
                mode["pixelPositions"] = [matrix.pos.get(available[resolved[h[0]] or ""]["pixelKey"]) for h in heads]
        modes.append(mode)
    available = {k: v for k, v in available.items() if k in used}

    physical = _physical(data.get("physical") or {})
    swing = {k: v for k, v in _swings(data.get("availableChannels") or {}).items()
             if k not in physical.get("focus", {})}
    if swing:
        physical["focus"] = {**physical.get("focus", {}), **swing}
    links = data.get("links") or {}
    out = {
        "name": data["name"],
        "manufacturer": manufacturer,
        "categories": data.get("categories", []),
        "physical": physical,
        "source": {"library": "ofl", "path": source_path,
                   "manual": (links.get("manual") or [""])[0],
                   "product": (links.get("productPage") or [""])[0]},
        "availableChannels": available,
        "modes": modes,
    }
    if data.get("comment"):
        out["comment"] = data["comment"]
    return out


def _resolve_template(spec, pixel: str):
    if isinstance(spec, str):
        return spec.replace("$pixelKey", pixel)
    if isinstance(spec, list):
        return [_resolve_template(s, pixel) for s in spec]
    if isinstance(spec, dict):
        return {k.replace("$pixelKey", pixel): _resolve_template(v, pixel) for k, v in spec.items()}
    return spec


def _heads(names: List[Optional[str]], available: dict) -> List[List[int]]:
    heads: Dict[str, List[int]] = {}
    for i, n in enumerate(names):
        if n and available[n].get("pixelKey"):
            heads.setdefault(available[n]["pixelKey"], []).append(i)
    return list(heads.values())


_DEG = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*deg\s*$")


def _swings(channels: dict) -> dict:
    """panMax/tiltMax from the Pan and Tilt channels' own angles ("0deg" to "540deg"), which
    is where most OFL moving heads give their range rather than in physical.focus."""
    out: dict = {}
    for ch in channels.values():
        caps = ch.get("capabilities") or ([ch["capability"]] if isinstance(ch.get("capability"), dict) else [])
        for cap in caps:
            key = {"Pan": "panMax", "Tilt": "tiltMax"}.get(cap.get("type"))
            a, b = (_DEG.match(str(cap.get(k, ""))) for k in ("angleStart", "angleEnd"))
            if key and a and b:
                span = abs(float(b.group(1)) - float(a.group(1)))
                if span > 0:
                    span = int(span) if span.is_integer() else span
                    out[key] = max(out.get(key, 0), span)
    return out


def _physical(p: dict) -> dict:
    out = {}
    for k in ("power", "weight", "dimensions", "DMXconnector"):
        if k in p:
            out[k] = p[k]
    lens = p.get("lens") or {}
    if "degreesMinMax" in lens:
        out["lens"] = {"degreesMinMax": lens["degreesMinMax"]}
    bulb = p.get("bulb") or {}
    if bulb.get("type"):
        out["bulb"] = {"type": bulb["type"]}
    focus = p.get("focus") or {}      # a moving head's pan and tilt range, for pointing it at things
    ranges = {k: focus[k] for k in ("panMax", "tiltMax") if isinstance(focus.get(k), (int, float)) and focus[k] > 0}
    if ranges:
        out["focus"] = ranges
    return out

# SPDX-License-Identifier: GPL-3.0-or-later
"""Effects you make yourself, in the effect editor.

A user effect is a stack of one to ``MAX_LAYERS`` layers. Each layer is a **base type**
(chase, wave, pulse, strobe, sparkle, colour cycle, fill...) with a few plain settings:

- ``speed``: beats per step or per cycle (a chase step, a wave pass, a pulse),
- ``direction``: along the fixtures' stage positions (left to right, centre out...),
- ``colors``: from the look, white, or your own list, held solid, cycled, spread or blended,
- ``group``: one fixture group, or the whole rig,
- ``width``, ``fade``, ``curve``, ``level`` and ``floor`` to shape it.

Ripple, meteor, twinkle, fire and aurora are ported from QLC+'s RGB scripts (see
``engine.pixels``). Fire and aurora make their own colours from the layer's colours.

Tags say which song sections the effect suits (intro, groove, build, drop, break,
outro) and the track intensity range it suits, so the live engine can pick it for a scene
alongside its own recipes.

Safety: a user effect compiles to ordinary engine layers and runs through
``apply_layers`` inside ``LiveEngine.states``, so it gets exactly what the built-in
recipes get. Its strobe base is the engine's own ``strobe`` gate, so it is capped at
``MAX_FLASH_HZ``, counts toward the strobe budget, is dropped when the budget runs out,
and is left out on tracks too soft for strobes. Every other base is slowed at run time so
no step or pulse comes faster than ``MAX_FLASH_HZ`` (the QLC+ ones a quarter of it). Effects
only make colours and levels: there is no way to describe fog or lasers, and nothing here
can arm them. Kill, blackout and master sit above everything in ``Show``.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
from dataclasses import replace as dc_replace
from pathlib import Path
from typing import Dict, List, Optional

from ..safety import max_per_beat
from . import pixels  # noqa: F401  (registers the QLC+ ports the bases below run)
from .effects import LIBRARY, Layer, effect, hex_rgb
from ..system import save_json

log = logging.getLogger(__name__)

FORMAT = "beatwash-effects"          # the store file and multi-effect exports
ONE_FORMAT = "beatwash-effect"       # a single exported effect
VERSION = 1
MAX_EFFECTS = 200
MAX_LAYERS = 6
MIN_BEATS = 0.25                     # the fastest built-in recipes step every 1/4 beat
MAX_BEATS = 64.0
SECTIONS = ("intro", "groove", "build", "drop", "break", "outro")
SCOPES = ("global", "venue")
CURVES = ("linear", "smooth", "sharp")
COLOR_SOURCES = ("look", "white", "custom")
COLOR_MODES = ("solid", "cycle", "spread", "gradient")
MAX_COLORS = 8
DIRECTIONS = ("left_to_right", "right_to_left", "center_out", "outside_in")
CHASE_DIRECTIONS = DIRECTIONS + ("ping_pong", "random")

# Base types: what each one is, and which settings it reads (the editor shows only those).
BASES: Dict[str, dict] = {
    "fill": {"name": "Fill", "kind": "level", "uses": ["level"],
             "description": "Steady light at one level"},
    "color_cycle": {"name": "Colour cycle", "kind": "level", "uses": ["speed", "level"],
                    "description": "Steps through the colours on the beat"},
    "chase": {"name": "Chase", "kind": "level", "uses": ["speed", "direction", "fade", "curve", "level", "floor"],
              "description": "One step at a time across the rig"},
    "comet": {"name": "Comet", "kind": "level", "uses": ["speed", "direction", "fade", "curve", "level", "floor"],
              "description": "A bright head with a fading tail"},
    "wave": {"name": "Wave", "kind": "level", "uses": ["speed", "direction", "width", "curve", "level", "floor"],
             "description": "A soft band of light rolling across"},
    "bounce": {"name": "Bounce", "kind": "level", "uses": ["speed", "width", "curve", "level", "floor"],
               "description": "A spot gliding end to end and back"},
    "pulse": {"name": "Pulse", "kind": "level", "uses": ["speed", "fade", "curve", "level", "floor"],
              "description": "Kicks up on the beat and decays"},
    "breathe": {"name": "Breathe", "kind": "level", "uses": ["speed", "curve", "level", "floor"],
                "description": "Slow rise and fall"},
    "sparkle": {"name": "Sparkle", "kind": "level", "uses": ["speed", "width", "curve", "level", "floor"],
                "description": "Random twinkles; width sets how many"},
    "strobe": {"name": "Strobe", "kind": "gate", "uses": ["speed", "level"],
               "description": "Flashes, capped at 10 per second and inside the strobe budget"},
    # Ported from QLC+'s RGB scripts (engine.pixels).
    "ripple": {"name": "Ripple", "kind": "level", "uses": ["speed", "direction", "width", "fade", "curve", "level", "floor"],
               "description": "Rings spread out from a point on the stage; a new one each step"},
    "meteor": {"name": "Meteor", "kind": "level", "uses": ["speed", "direction", "fade", "curve", "level", "floor"],
               "description": "Meteors cross the rig with fading tails; fade sets the tail"},
    "twinkle": {"name": "Twinkle", "kind": "level", "uses": ["speed", "width", "curve", "level", "floor"],
                "description": "Soft random glints; width sets how many"},
    "fire": {"name": "Fire", "kind": "level", "uses": ["speed", "width", "curve", "level", "floor"],
             "description": "A flickering flame, brightest in the middle; width sets its size",
             "own_colors": "The look's colours give flame colours; your colours run from coolest to hottest"},
    "aurora": {"name": "Aurora", "kind": "level", "uses": ["speed", "width", "curve", "level", "floor"],
               "description": "Slow bands of colour drift over the rig; width sets how many",
               "own_colors": "The colours drift across the rig in slow bands"},
}
OWN_COLORS = ("fire", "aurora")    # bases that make their own colours from the layer's
DEFAULT_LAYER = {"base": "chase", "speed": 1.0, "direction": "left_to_right",
                 "colors": {"source": "look", "list": [], "mode": "solid"},
                 "group": "", "width": 0.35, "fade": 0.25, "curve": "linear", "level": 1.0, "floor": 0.0}
_HEX = re.compile(r"#[0-9a-fA-F]{6}")
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")


# ============================================================================ engine layers
def capped_beats(beats: float, bpm: float) -> float:
    """Beats per step, slowed so steps never come faster than MAX_FLASH_HZ."""
    per_beat = 1.0 / max(beats, 1e-6)
    capped = max_per_beat(bpm, per_beat)
    return beats if capped >= per_beat else 1.0 / capped


def _curve(v: float, kind: str) -> float:
    v = max(0.0, min(1.0, v))
    if kind == "smooth":
        return v * v * (3 - 2 * v)
    if kind == "sharp":
        return v ** 3
    return v


@effect("user_color", "Your colours", "color", "Colours from an effect you made",
        colors=(), mode="solid", speed=1.0, label="", base="", width=0.35)
def user_color(ctx, p):
    beats = capped_beats(p["speed"], ctx.music.bpm)
    if p["base"] in OWN_COLORS:
        return LIBRARY[p["base"] + "_color"].fn(ctx, {"beats": beats, "width": p["width"], "colors": p["colors"]})
    pal = [hex_rgb(h) for h in p["colors"]] or ctx.palette
    mode = p["mode"]
    if mode == "solid" or len(pal) == 1:
        return [pal[0]] * ctx.n
    c2 = dc_replace(ctx, palette=pal)
    if mode == "cycle":
        return LIBRARY["cycle"].fn(c2, {"beats": beats})
    if mode == "spread":
        return LIBRARY["spread"].fn(c2, {"beats": beats})
    return LIBRARY["gradient"].fn(c2, {"bars": beats})


@effect("user_level", "Your movement", "level", "Levels from an effect you made",
        base="fill", speed=1.0, direction="left_to_right", width=0.35, fade=0.25, curve="linear",
        level=1.0, floor=0.0, label="")
def user_level(ctx, p):
    base = p["base"]
    beats = capped_beats(p["speed"], ctx.music.bpm)
    d = p["direction"]
    if base == "chase":
        raw = LIBRARY["chase"].fn(ctx, {"pattern": d, "beats": beats, "tail": p["fade"], "floor": 0.0})
    elif base == "comet":
        raw = LIBRARY["comet"].fn(ctx, {"pattern": d, "beats": beats, "tail": max(0.05, p["fade"]), "floor": 0.0})
    elif base == "wave":
        raw = LIBRARY["wave"].fn(ctx, {"pattern": d, "bars": beats / 4, "width": max(0.05, p["width"])})
    elif base == "bounce":
        raw = LIBRARY["bounce"].fn(ctx, {"beats": beats, "width": max(0.05, p["width"]), "floor": 0.0})
    elif base == "pulse":
        raw = LIBRARY["pulse"].fn(ctx, {"every": beats, "depth": 1.0, "speed": 2 + (1 - p["fade"]) * 10})
    elif base == "breathe":
        raw = LIBRARY["breathe"].fn(ctx, {"bars": beats / 4, "depth": 1.0})
    elif base == "sparkle":
        raw = LIBRARY["sparkle"].fn(ctx, {"rate": beats, "density": max(0.05, p["width"]), "base": 0.0})
    elif base == "ripple":
        raw = LIBRARY["ripple"].fn(ctx, {"pattern": d, "beats": beats, "width": p["width"], "fade": p["fade"],
                                         "floor": 0.0})
    elif base == "meteor":
        raw = LIBRARY["meteor"].fn(ctx, {"pattern": d, "beats": beats, "tail": p["fade"], "floor": 0.0})
    elif base == "twinkle":
        raw = LIBRARY["twinkle"].fn(ctx, {"beats": beats, "density": max(0.05, p["width"]), "floor": 0.0})
    elif base in ("fire", "aurora"):
        raw = LIBRARY[base].fn(ctx, {"beats": beats, "width": p["width"], "floor": 0.0})
    else:                                    # fill, colour cycle, and the level under a strobe
        raw = [1.0] * ctx.n
    lo, hi = p["floor"], p["level"]
    return [lo + (hi - lo) * _curve(v, p["curve"]) for v in raw]


@effect("user_mask", "Only some groups", "level", "Leaves fixtures outside an effect's groups dark",
        groups=())
def user_mask(ctx, p):
    want = set(p["groups"])
    return [1.0 if want & set(gs) else 0.0 for gs in ctx.groups]


def compile_layers(eff: dict) -> List[Layer]:
    """A cleaned user effect as engine layers: per layer a colour layer, then a level layer,
    then (for the strobe base) the engine's own strobe gate. Fixtures that no layer reaches
    stay dark."""
    eff = clean_effect(eff)
    out: List[Layer] = []
    groups = [ly["group"] for ly in eff["layers"]]
    if all(groups):
        out.append(Layer("user_mask", {"groups": sorted(set(groups))}))
    for ly in eff["layers"]:
        g = {"group": ly["group"]} if ly["group"] else {}
        label = f"{eff['name']}: {BASES[ly['base']]['name']}"
        cols = ly["colors"]
        listed = ["#ffffff"] if cols["source"] == "white" else (cols["list"] if cols["source"] == "custom" else [])
        mode = "cycle" if ly["base"] == "color_cycle" and cols["mode"] == "solid" else cols["mode"]
        own = {"base": ly["base"], "width": ly["width"]} if ly["base"] in OWN_COLORS else {}
        out.append(Layer("user_color", {"colors": listed, "mode": mode, "speed": ly["speed"], "label": label,
                                        **own, **g}))
        level_params = {k: ly[k] for k in ("speed", "direction", "width", "fade", "curve", "level", "floor")}
        if ly["base"] == "strobe":
            out.append(Layer("user_level", {**level_params, "base": "fill", "floor": 0.0, "label": label, **g}))
            out.append(Layer("strobe", {"per_beat": round(1.0 / ly["speed"], 3), **g}))
        else:
            out.append(Layer("user_level", {**level_params, "base": ly["base"], "label": label, **g}))
    return out


# ============================================================================ validation
def _num(v, lo: float, hi: float, what: str) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number") from None
    if x != x or not lo <= x <= hi:
        raise ValueError(f"{what} must be between {lo:g} and {hi:g}")
    return x


def _text(v, what: str, max_len: int = 40) -> str:
    s = str(v if v is not None else "").strip()
    if len(s) > max_len or any(ord(c) < 32 for c in s):
        raise ValueError(f"{what} is too long or has odd characters")
    return s


def clean_layer(data) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Each layer must be an object")
    d = {**DEFAULT_LAYER, **data}
    base = d["base"]
    if base not in BASES:
        raise ValueError(f"Unknown base type {base!r}")
    lo_beats = 0.125 if base == "strobe" else MIN_BEATS
    hi_beats = 2.0 if base == "strobe" else MAX_BEATS
    speed = _num(d["speed"], lo_beats, hi_beats, "Speed (beats)")
    direction = d["direction"]
    if direction not in (CHASE_DIRECTIONS if base == "chase" else DIRECTIONS):
        raise ValueError(f"Unknown direction {direction!r} for {BASES[base]['name']}")
    cols = d["colors"] if isinstance(d["colors"], dict) else {}
    source = cols.get("source", "look")
    if source not in COLOR_SOURCES:
        raise ValueError(f"Unknown colour source {source!r}")
    mode = cols.get("mode", "solid")
    if mode not in COLOR_MODES:
        raise ValueError(f"Unknown colour mode {mode!r}")
    listed = cols.get("list") or []
    if not isinstance(listed, list) or len(listed) > MAX_COLORS:
        raise ValueError(f"Up to {MAX_COLORS} colours")
    for h in listed:
        if not isinstance(h, str) or not _HEX.fullmatch(h):
            raise ValueError(f"Colours are #rrggbb, not {h!r}")
    if source == "custom" and not listed:
        raise ValueError("Pick at least one colour, or use the look's")
    curve = d["curve"]
    if curve not in CURVES:
        raise ValueError(f"Unknown curve {curve!r}")
    level = _num(d["level"], 0.0, 1.0, "Level")
    floor = _num(d["floor"], 0.0, 1.0, "Floor")
    if floor > level:
        raise ValueError("The floor can't be above the level")
    return {"base": base, "speed": speed, "direction": direction,
            "colors": {"source": source, "list": [h.lower() for h in listed] if source == "custom" else [],
                       "mode": mode},
            "group": _text(d["group"], "Group"),
            "width": _num(d["width"], 0.0, 1.0, "Width"), "fade": _num(d["fade"], 0.0, 1.0, "Fade"),
            "curve": curve, "level": level, "floor": floor}


def clean_tags(data) -> dict:
    d = data if isinstance(data, dict) else {}
    secs = d.get("sections") or []
    if not isinstance(secs, list) or any(s not in SECTIONS for s in secs):
        raise ValueError(f"Sections are {', '.join(SECTIONS)}")
    rng = d.get("intensity") or [0.0, 1.0]
    if not isinstance(rng, (list, tuple)) or len(rng) != 2:
        raise ValueError("Intensity range is [low, high]")
    lo, hi = _num(rng[0], 0.0, 1.0, "Intensity low"), _num(rng[1], 0.0, 1.0, "Intensity high")
    if lo > hi:
        raise ValueError("Intensity low is above high")
    return {"sections": [s for s in SECTIONS if s in secs], "intensity": [lo, hi]}


# Gobo, gobo spin and prism for spots that have them; "" leaves it to the engine's look.
BEAM = {"gobo": ("", "open", "change"), "gobo_spin": ("", "still", "slow", "fast"), "prism": ("", "on", "off")}


def clean_beam(data) -> dict:
    out = {}
    for key, options in BEAM.items():
        v = str(data.get(key) or "")
        if v not in options:
            raise ValueError(f"{key.replace('_', ' ').capitalize()} is one of {', '.join(o for o in options if o)}")
        if v:
            out[key] = v
    return out


def clean_effect(data) -> dict:
    """Raise ValueError unless ``data`` is a user effect; return a clean copy (unknown keys
    dropped, so nothing else, like fog or laser settings, can ride along)."""
    if not isinstance(data, dict):
        raise ValueError("An effect must be an object")
    name = _text(data.get("name"), "Name")
    if not name:
        raise ValueError("Give the effect a name")
    scope = data.get("scope") or "global"
    if scope not in SCOPES:
        raise ValueError(f"Scope is global or venue, not {scope!r}")
    layers = data.get("layers")
    if not isinstance(layers, list) or not 1 <= len(layers) <= MAX_LAYERS:
        raise ValueError(f"An effect has 1 to {MAX_LAYERS} layers")
    eid = str(data.get("id") or "")
    if eid and not _ID.fullmatch(eid):
        raise ValueError("Bad effect id")
    out = {"id": eid, "name": name, "scope": scope, "auto": bool(data.get("auto", True)),
           "layers": [clean_layer(ly) for ly in layers], "tags": clean_tags(data.get("tags")), **clean_beam(data)}
    movers = " ".join(str(data.get("movers") or "").split())[:40]
    if movers:      # a position's name: the moving heads point there while this effect runs
        out["movers"] = movers
    return out


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    return s or "effect"


# ============================================================================ store
class UserEffectStore:
    """Your effects, in ``<data dir>/effects.json``. Global effects are always there;
    venue effects belong to the venue last saved or loaded and travel in its venue file."""

    def __init__(self, path: Optional[Path]) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self.effects: List[dict] = []
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.effects = self._clean_list(data.get("effects") or [])
        except (OSError, ValueError, AttributeError) as e:
            log.warning("Could not read your effects (%s); starting with none", e)

    def _clean_list(self, items) -> List[dict]:
        out: List[dict] = []
        seen: set = set()
        for raw in items[:MAX_EFFECTS]:
            try:
                eff = clean_effect(raw)
            except ValueError as e:
                log.warning("Skipped an effect: %s", e)
                continue
            if not eff["id"] or eff["id"] in seen:
                eff["id"] = self._free_id(eff["name"], seen)
            seen.add(eff["id"])
            out.append(eff)
        return out

    def _save(self) -> None:
        if not self.path:
            return
        try:
            save_json(self.path, {"format": FORMAT, "version": VERSION, "effects": self.effects})
        except OSError as e:
            log.warning("Could not save your effects: %s", e)

    def _free_id(self, name: str, taken=None) -> str:
        taken = set(taken or ()) | {e["id"] for e in self.effects}
        base = _slug(name)
        vid, n = base, 2
        while vid in taken:
            vid, n = f"{base}-{n}", n + 1
        return vid

    # ------------------------------------------------------------------ API
    def list(self) -> List[dict]:
        return copy.deepcopy(self.effects)

    def get(self, eid: str) -> dict:
        for e in self.effects:
            if e["id"] == eid:
                return copy.deepcopy(e)
        raise KeyError(eid)

    def save(self, data) -> dict:
        """Create an effect, or replace the one with the same id."""
        eff = clean_effect(data)
        with self._lock:
            for i, e in enumerate(self.effects):
                if eff["id"] and e["id"] == eff["id"]:
                    self.effects[i] = eff
                    break
            else:
                if len(self.effects) >= MAX_EFFECTS:
                    raise ValueError(f"Up to {MAX_EFFECTS} effects")
                eff["id"] = self._free_id(eff["name"])
                self.effects.append(eff)
            self._save()
        return copy.deepcopy(eff)

    def duplicate(self, eid: str) -> dict:
        eff = self.get(eid)
        eff["id"] = ""
        eff["name"] = (eff["name"] + " copy")[:40]
        return self.save(eff)

    def delete(self, eid: str) -> None:
        with self._lock:
            before = len(self.effects)
            self.effects = [e for e in self.effects if e["id"] != eid]
            if len(self.effects) == before:
                raise KeyError(eid)
            self._save()

    def export(self, eid: Optional[str] = None) -> dict:
        if eid:
            return {"format": ONE_FORMAT, "version": VERSION, "effect": self.get(eid)}
        return {"format": FORMAT, "version": VERSION, "effects": self.list()}

    def import_(self, doc) -> List[str]:
        """Add the effects in an exported file. Every effect is checked before any is added;
        ids that clash get a new one, so importing never overwrites."""
        if not isinstance(doc, dict) or doc.get("format") not in (FORMAT, ONE_FORMAT):
            raise ValueError("That isn't a Beatwash effect file")
        if int(doc.get("version", 0) or 0) > VERSION:
            raise ValueError("That file was saved by a newer Beatwash; update first")
        items = [doc.get("effect")] if doc["format"] == ONE_FORMAT else (doc.get("effects") or [])
        if not isinstance(items, list) or not items:
            raise ValueError("The file has no effects")
        cleaned = [clean_effect(x) for x in items]
        with self._lock:
            if len(self.effects) + len(cleaned) > MAX_EFFECTS:
                raise ValueError(f"Up to {MAX_EFFECTS} effects")
            ids = []
            for eff in cleaned:
                eff["id"] = self._free_id(eff["id"] or eff["name"])
                self.effects.append(eff)
                ids.append(eff["id"])
            self._save()
        return ids

    # ------------------------------------------------------------------ engine
    def candidates(self, section: str, intensity: float) -> List[dict]:
        """Effects the engine may pick for this section at this track intensity."""
        out = []
        for e in self.effects:
            lo, hi = e["tags"]["intensity"]
            if e["auto"] and section in e["tags"]["sections"] and lo <= intensity <= hi:
                out.append(e)
        return out

    # ------------------------------------------------------------------ venues
    def venue_effects(self) -> List[dict]:
        return [copy.deepcopy(e) for e in self.effects if e["scope"] == "venue"]

    def load_venue(self, items) -> None:
        """Swap the venue effects for a venue's own (global effects stay)."""
        if not isinstance(items, list):
            raise ValueError("Venue effects must be a list")
        cleaned = [clean_effect(x) for x in items]
        with self._lock:
            self.effects = [e for e in self.effects if e["scope"] != "venue"]
            for eff in cleaned[:MAX_EFFECTS - len(self.effects)]:
                eff["scope"] = "venue"
                eff["id"] = self._free_id(eff["id"] or eff["name"])
                self.effects.append(eff)
            self._save()


def clean_venue_effects(items) -> List[dict]:
    """Check a venue file's effects list; raise ValueError on anything bad."""
    if not isinstance(items, list) or len(items) > MAX_EFFECTS:
        raise ValueError("Venue effects must be a list")
    out = []
    for x in items:
        eff = clean_effect(x)
        eff["scope"] = "venue"
        out.append(eff)
    return out

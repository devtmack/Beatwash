"""The live engine: reads the music, picks scenes, outputs light states.

It is a show ``Source``, so the show loop calls ``states()`` 40 times a second.
Scenes change on section changes (intro, build, drop, ...) and every 8 bars inside
long sections, so the show keeps moving without repeating itself.
"""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..render import LightState
from ..show import Source
from .effects import Ctx, Layer, apply_layers, hex_rgb
from .music import MusicSource, MusicState

LOOKS: Dict[str, List[str]] = {
    "Deep ocean": ["#1d6cff", "#00c2c7", "#5a3dff"],
    "Sunset": ["#ff4a1c", "#ff9d1c", "#ff2a6d"],
    "Acid": ["#b6ff1c", "#00ffa2", "#ff1cc8"],
    "Ice": ["#e9f4ff", "#7cc7ff", "#a99cff"],
    "Fire": ["#ff2200", "#ff7a00", "#ffc400"],
    "Neon": ["#ff2bd6", "#7a2bff", "#2bffea"],
    "Warm white": ["#fff1dc", "#ffd9a8", "#fff1dc"],
}
ENERGY_MODES = ("auto", "chill", "groove", "peak")

L = Layer
# Scene recipes per section. Each recipe is a stack: color, then levels, then gates.
RECIPES: Dict[str, List[List[Layer]]] = {
    "intro": [
        [L("wash", {"bars": 4}), L("breathe", {"bars": 2, "depth": 0.5}), L("energy", {"floor": 0.4})],
        [L("spread", {"beats": 8}), L("wave", {"bars": 2}), L("energy", {"floor": 0.4})],
        [L("wash", {"bars": 8}), L("chase", {"pattern": "ping_pong", "beats": 2, "floor": 0.25})],
    ],
    "groove": [
        [L("spread", {"beats": 4}), L("pulse", {"depth": 0.5})],
        [L("cycle", {"beats": 8}), L("chase", {"pattern": "left_to_right", "beats": 1, "floor": 0.2})],
        [L("odd_even_color", {"beats": 2}), L("pulse", {"depth": 0.4})],
        [L("wash", {"bars": 2}), L("wave", {"pattern": "center_out", "bars": 1}), L("pulse", {"depth": 0.3})],
        [L("split", {"bars": 2}), L("chase", {"pattern": "ping_pong", "beats": 0.5, "floor": 0.25})],
        [L("rainbow", {"bars": 4}), L("pulse", {"depth": 0.5})],
    ],
    "build": [
        [L("cycle", {"beats": 4}), L("chase", {"pattern": "left_to_right", "beats": 1, "floor": 0.1}),
         L("ramp"), L("strobe_ramp")],
        [L("wash", {"bars": 2}), L("chase", {"pattern": "outside_in", "beats": 0.5, "floor": 0.1}),
         L("ramp"), L("strobe_ramp")],
        [L("spread", {"beats": 2}), L("pulse", {"every": 0.5, "depth": 0.8}), L("ramp"), L("strobe_ramp")],
    ],
    "drop": [
        [L("cycle", {"beats": 4}), L("odd_even"), L("pulse", {"depth": 0.4})],
        [L("spread", {"beats": 2}), L("chase", {"pattern": "random", "beats": 0.5, "floor": 0.3}),
         L("pulse", {"depth": 0.3})],
        [L("odd_even_color", {"beats": 1}), L("pulse", {"depth": 0.6, "speed": 7})],
        [L("cycle", {"beats": 2}), L("chase", {"pattern": "center_out", "beats": 0.5, "floor": 0.2})],
        [L("rainbow", {"bars": 1}), L("chase", {"pattern": "ping_pong", "beats": 0.25, "floor": 0.3})],
        [L("split", {"bars": 1}), L("pulse", {"every": 0.5, "depth": 0.6})],
    ],
    "break": [
        [L("snap"), L("wash", {"bars": 4}), L("wave", {"pattern": "center_out", "bars": 4}),
         L("energy", {"floor": 0.25})],
        [L("snap"), L("spread", {"beats": 16}), L("breathe", {"bars": 4, "depth": 0.7})],
        [L("wash", {"bars": 8}), L("sparkle", {"rate": 1.0, "density": 0.25, "base": 0.2})],
    ],
    "outro": [
        [L("wash", {"bars": 4}), L("fade_out"), L("breathe", {"bars": 2, "depth": 0.4})],
        [L("spread", {"beats": 8}), L("sparkle", {"rate": 0.5, "density": 0.3}), L("fade_out")],
    ],
    "idle": [
        [L("wash", {"bars": 8}), L("breathe", {"bars": 4, "depth": 0.5})],
    ],
}
# Higher energy modes reach for strobes in drops; chill leaves them out.
PEAK_EXTRAS: Dict[str, List[Layer]] = {
    "drop": [L("random_strobe", {"per_beat": 2, "density": 0.6})],
}


@dataclass
class Scene:
    section: str
    layers: List[Layer]
    seed: int
    beat0: float
    accent: str = ""          # "uv" or "amber" accent for fixtures that have it


@dataclass
class Settings:
    look: str = "Deep ocean"
    energy: str = "auto"
    hold: bool = False
    strobe: bool = False
    blackout: bool = False
    music: str = "auto"       # auto | audio | xdj | sim | file


class LiveEngine(Source):
    name = "live"

    def __init__(self, music_sources: Dict[str, MusicSource], settings: Optional[Settings] = None,
                 seed: Optional[int] = None) -> None:
        self.music_sources = music_sources
        self.settings = settings or Settings()
        self.rng = random.Random(seed)
        self.scene: Optional[Scene] = None
        self.music = MusicState()
        self.active_music = "none"
        self._last_recipe: Dict[str, int] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ music
    def pick_music(self, now: float) -> MusicState:
        want = self.settings.music
        order = [want] if want != "auto" else ["xdj", "audio", "file", "sim"]
        fallback = None
        for name in order:
            src = self.music_sources.get(name)
            if not src:
                continue
            m = src.state(now)
            if m.playing:
                self.active_music = name
                return m
            fallback = fallback or (name, m)
        if fallback:
            self.active_music = fallback[0]
            return fallback[1]
        self.active_music = "none"
        return MusicState()

    # ------------------------------------------------------------------ scenes
    def _choose(self, section: str, beat: float) -> Scene:
        options = RECIPES.get(section) or RECIPES["groove"]
        last = self._last_recipe.get(section)
        idxs = [i for i in range(len(options)) if i != last] or [0]
        i = self.rng.choice(idxs)
        self._last_recipe[section] = i
        layers = list(options[i])
        mode = self.settings.energy
        if mode == "peak" or (mode == "auto" and self.music.energy > 0.85):
            layers += PEAK_EXTRAS.get(section, [])
        if mode == "chill":
            layers = [ly for ly in layers if ly.effect not in ("strobe_ramp", "random_strobe", "strobe")]
        accent = "uv" if section == "break" else ("amber" if section == "intro" else "")
        return Scene(section, layers, self.rng.randrange(1 << 30), float(int(beat)), accent)

    def _maybe_new_scene(self, m: MusicState, section: str) -> None:
        if self.settings.hold and self.scene:
            return
        s = self.scene
        if s is None or s.section != section:
            # Start on the bar line so chases line up with the music.
            self.scene = self._choose(section, m.section_start if m.playing else m.beat)
            return
        # Change every 8 bars inside a section, on a bar line.
        if section not in ("build", "break") and m.beat - s.beat0 >= 32 and m.beat_in_bar == 0:
            self.scene = self._choose(section, m.beat)

    # ------------------------------------------------------------------ output
    def states(self, show, now: float):
        with self._lock:
            m = self.pick_music(now)
            self.music = m
            section = m.section if m.playing else "idle"
            self._maybe_new_scene(m, section)
            order = show.patch.ordered()
            n = len(order)
            if not n or self.scene is None:
                return {}
            palette = [hex_rgb(h) for h in LOOKS.get(self.settings.look, LOOKS["Deep ocean"])]
            if not m.playing:   # idle: keep time ourselves so the slow wash still moves
                m = MusicState(beat=now * 0.5, bpm=30)
            ctx = Ctx(n=n, xs=[f.x for f in order], groups=[f.groups for f in order], music=m,
                      palette=palette, seed=self.scene.seed, beat0=self.scene.beat0)
            colors, levels = apply_layers(ctx, self.scene.layers)

            # Drop hit: a white flash on the first beat of a drop.
            if section == "drop" and 0 <= m.beat - m.section_start < 1 and not self.settings.hold:
                k = 1 - (m.beat - m.section_start)
                colors = [(1.0, 1.0, 1.0)] * n
                levels = [max(lv, k) for lv in levels]

            mode = self.settings.energy
            scale = {"chill": 0.6, "groove": 0.85, "peak": 1.0, "auto": 1.0}[mode]
            out = {}
            for f, c, lv in zip(order, colors, levels):
                st = LightState(intensity=max(0.0, min(1.0, lv * scale)), color=c)
                if self.scene.accent == "uv":
                    st.uv = 0.6 * st.intensity
                elif self.scene.accent == "amber":
                    st.amber = 0.4 * st.intensity
                out[f.id] = st

            if self.settings.strobe:
                on = (m.beat * 4 if m.bpm else now * 10) % 1.0 < 0.35
                for st in out.values():
                    st.color, st.intensity, st.uv, st.amber = (1.0, 1.0, 1.0), (1.0 if on else 0.0), 0.0, 0.0
            if self.settings.blackout:
                for st in out.values():
                    st.intensity = 0.0
            return out

    def describe(self) -> dict:
        m = self.music
        s = self.scene
        return {
            "name": self.name,
            "music": m.to_dict(),
            "music_source": self.active_music,
            "music_sources": {k: v.describe() for k, v in self.music_sources.items()},
            "scene": {"section": s.section, "layers": [ly.describe() for ly in s.layers], "accent": s.accent,
                      "since_beat": s.beat0} if s else None,
            "settings": vars(self.settings),
        }

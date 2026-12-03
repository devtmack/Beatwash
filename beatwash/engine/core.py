# SPDX-License-Identifier: GPL-3.0-or-later
"""The live engine: reads the music, picks scenes, outputs light states.

It is a show ``Source``, so the show loop calls ``states()`` 40 times a second.
Scenes change on section changes (intro, build, drop, ...) and every 8 bars inside
long sections, so the show keeps moving without repeating itself.
"""

from __future__ import annotations

import json
import logging
import math
import random
import zlib
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..aim import aim_point, aims_audience, pan_tilt, resolve_aim
from ..render import STROBE_GATE, LightState
from ..show import Source
from .effects import Ctx, Layer, apply_layers, hex_rgb, order_along, part_names, split_parts, strobe_active
from .moves import SPREAD_SHAPES, offset, phase, shape_of
from .pixels import apply_pixel_look, stage_pixels
from .user_effects import BEAM, compile_layers as compile_user_effect   # also registers the user_* layers
from .intensity import SOFT_BELOW, label as intensity_label, score as intensity_score
from .keys import key_palette
from .music import MusicSource, MusicState
from ..safety import FogGuard, LaserGuard, StrobeGuard, max_per_beat
from ..system import save_json

if TYPE_CHECKING:
    from ..cues import CueEngine
    from .recorder import ShowRecorder
    from .user_effects import UserEffectStore

log = logging.getLogger(__name__)
STROBE_EFFECTS = ("strobe", "strobe_ramp", "random_strobe")

LOOKS: Dict[str, List[str]] = {
    "Deep ocean": ["#1d6cff", "#00c2c7", "#5a3dff"],
    "Sunset": ["#ff4a1c", "#ff9d1c", "#ff2a6d"],
    "Acid": ["#b6ff1c", "#00ffa2", "#ff1cc8"],
    "Ice": ["#e9f4ff", "#7cc7ff", "#a99cff"],
    "Fire": ["#ff2200", "#ff7a00", "#ffc400"],
    "Neon": ["#ff2bd6", "#7a2bff", "#2bffea"],
    "Warm white": ["#fff1dc", "#ffd9a8", "#fff1dc"],
}
KEY_LOOK = "From the key"       # palette follows the playing track's key (Camelot wheel)
SPEEDS = (0.5, 1.0, 2.0)
TAP_MIN, TAP_MAX = 60.0, 200.0     # tap tempo range, BPM
HARD_CUT = ("drop", "build", "break")
# Moving heads: (shape, bars per cycle, pan size, tilt size) per section. Pan/tilt are
# 0..1 with 0.5 straight ahead; tilt stays above 0.35 so beams don't drop into faces.
MOVES = {
    "idle": ("circle", 8, 0.10, 0.05), "intro": ("circle", 8, 0.15, 0.08), "outro": ("circle", 8, 0.12, 0.06),
    "groove": ("figure8", 4, 0.25, 0.12), "break": ("circle", 8, 0.20, 0.10),
    "build": ("sweep", 2, 0.30, 0.05), "drop": ("fan", 1, 0.35, 0.15),
}
# Each section also has a newer shape (engine/moves.py); a scene runs one or the other.
SECTION_SHAPES = {"idle": ("circle",), "intro": ("circle", "leaf"), "outro": ("circle", "leaf"),
                  "groove": ("figure8", "lissajous"), "break": ("circle", "leaf"),
                  "build": ("sweep", "diamond"), "drop": ("fan", "square")}
TILT_MIN = 0.35
FADE_BEATS = 1.0
# How a new scene comes in when it doesn't hard-cut, per section: (transition, beats).
# A wipe sweeps the new scene across the rig along a pattern; a dip dims the old scene and
# brings the new one up out of it. Picked per change from the scene's own seed.
TRANSITIONS: Dict[str, List[Tuple[str, float]]] = {
    "intro": [("fade", 4.0), ("wipe:left_to_right", 4.0), ("wipe:center_out", 4.0)],
    "outro": [("fade", 4.0), ("wipe:outside_in", 4.0)],
    "idle": [("fade", 4.0)],
    "groove": [("fade", 1.0), ("fade", 2.0), ("wipe:left_to_right", 2.0), ("wipe:right_to_left", 2.0),
               ("wipe:center_out", 2.0), ("dip", 1.0)],
    "drop": [("wipe:center_out", 1.0), ("wipe:left_to_right", 1.0), ("cut", 0.0)],
}
WIPE_EDGE = 0.35            # softness of a wipe's edge, as a share of the rig
PALETTE_GLIDE_S = 1.5       # a look or key change glides into the new colours
ENERGY_MODES = ("auto", "chill", "groove", "peak")
PREVIEW_S = 30.0            # an effect editor preview lapses unless the editor renews it
PREVIEW_BPM = 120.0         # the preview's own clock when no music is playing

L = Layer
# Scene recipes per section. Each recipe is a stack: color, then levels, then gates.
RECIPES: Dict[str, List[List[Layer]]] = {
    "intro": [
        [L("wash", {"bars": 4}), L("breathe", {"bars": 2, "depth": 0.5}), L("energy", {"floor": 0.4})],
        [L("spread", {"beats": 8}), L("wave", {"bars": 2}), L("energy", {"floor": 0.4})],
        [L("wash", {"bars": 8}), L("chase", {"pattern": "ping_pong", "beats": 2, "floor": 0.25})],
        [L("gradient", {"bars": 8}), L("bounce", {"beats": 8, "floor": 0.3}), L("energy", {"floor": 0.4})],
    ],
    "groove": [
        [L("spread", {"beats": 4}), L("pulse", {"depth": 0.5})],
        [L("cycle", {"beats": 8}), L("chase", {"pattern": "left_to_right", "beats": 1, "floor": 0.2})],
        [L("odd_even_color", {"beats": 2}), L("pulse", {"depth": 0.4})],
        [L("wash", {"bars": 2}), L("wave", {"pattern": "center_out", "bars": 1}), L("pulse", {"depth": 0.3})],
        [L("split", {"bars": 2}), L("chase", {"pattern": "ping_pong", "beats": 0.5, "floor": 0.25})],
        [L("rainbow", {"bars": 4}), L("pulse", {"depth": 0.5})],
        [L("spread", {"beats": 8}), L("punch", {"floor": 0.4})],
        # two roles: one part chases while the other holds a slow breathing wash
        [L("wash", {"bars": 4}), L("cycle", {"beats": 4, "part": "b"}),
         L("chase", {"pattern": "left_to_right", "beats": 1, "floor": 0.15, "part": "a"}),
         L("breathe", {"bars": 2, "depth": 0.4, "part": "b"})],
        [L("gradient", {"bars": 4}), L("comet", {"beats": 2, "floor": 0.2}), L("pulse", {"depth": 0.3})],
        [L("color_chase", {"beats": 1}), L("downbeat", {"low": 0.6})],
        [L("gradient", {"bars": 2}), L("bounce", {"beats": 4, "floor": 0.25}), L("downbeat", {"low": 0.7})],
    ],
    "build": [
        [L("cycle", {"beats": 4}), L("chase", {"pattern": "left_to_right", "beats": 1, "floor": 0.1}),
         L("ramp"), L("strobe_ramp")],
        [L("wash", {"bars": 2}), L("chase", {"pattern": "outside_in", "beats": 0.5, "floor": 0.1}),
         L("ramp"), L("strobe_ramp")],
        [L("spread", {"beats": 2}), L("pulse", {"every": 0.5, "depth": 0.8}), L("ramp"), L("strobe_ramp")],
        [L("color_chase", {"beats": 0.5}), L("comet", {"beats": 1, "floor": 0.1}), L("ramp"), L("strobe_ramp")],
        # QLC+ ports (engine.pixels): meteors pick up pace with the build's ramp
        [L("spread", {"beats": 2}), L("meteor", {"beats": 1, "floor": 0.1}), L("ramp"), L("strobe_ramp")],
    ],
    "drop": [
        [L("cycle", {"beats": 4}), L("odd_even"), L("pulse", {"depth": 0.4})],
        [L("spread", {"beats": 2}), L("chase", {"pattern": "random", "beats": 0.5, "floor": 0.3}),
         L("pulse", {"depth": 0.3})],
        [L("odd_even_color", {"beats": 1}), L("pulse", {"depth": 0.6, "speed": 7})],
        [L("cycle", {"beats": 2}), L("chase", {"pattern": "center_out", "beats": 0.5, "floor": 0.2})],
        [L("rainbow", {"bars": 1}), L("chase", {"pattern": "ping_pong", "beats": 0.25, "floor": 0.3})],
        [L("split", {"bars": 1}), L("pulse", {"every": 0.5, "depth": 0.6})],
        [L("cycle", {"beats": 4}), L("punch", {"floor": 0.25}), L("odd_even", {"beats": 2, "low": 0.5})],
        [L("cycle", {"beats": 2}), L("spread", {"beats": 1, "part": "a"}),
         L("odd_even", {"beats": 0.5, "part": "a"}), L("pulse", {"depth": 0.6, "part": "b"})],
        [L("split", {"bars": 1}), L("chase", {"pattern": "outside_in", "beats": 0.5, "floor": 0.2, "part": "a"}),
         L("punch", {"floor": 0.3, "part": "b"})],
        # gentler drops, for soft tracks (vocal, deep, slow)
        [L("wash", {"bars": 2}), L("wave", {"pattern": "center_out", "bars": 1}), L("pulse", {"depth": 0.35})],
        [L("spread", {"beats": 4}), L("pulse", {"depth": 0.3}), L("breathe", {"bars": 2, "depth": 0.3, "part": "b"})],
        [L("cycle", {"beats": 4}), L("comet", {"pattern": "center_out", "beats": 1, "floor": 0.25}),
         L("pulse", {"depth": 0.5})],
        [L("color_chase", {"pattern": "outside_in", "beats": 0.5}), L("downbeat", {"low": 0.5}),
         L("pulse", {"every": 0.5, "depth": 0.4})],
        [L("gradient", {"bars": 2}), L("downbeat", {"low": 0.6}), L("pulse", {"depth": 0.3})],
    ],
    "break": [
        [L("snap"), L("wash", {"bars": 4}), L("wave", {"pattern": "center_out", "bars": 4}),
         L("energy", {"floor": 0.25})],
        [L("snap"), L("spread", {"beats": 16}), L("breathe", {"bars": 4, "depth": 0.7})],
        [L("wash", {"bars": 8}), L("sparkle", {"rate": 1.0, "density": 0.25, "base": 0.2})],
        [L("snap"), L("wash", {"bars": 4}), L("sparkle", {"rate": 1.0, "density": 0.3, "base": 0.05, "part": "a"}),
         L("breathe", {"bars": 4, "depth": 0.5, "part": "b"})],
        [L("gradient", {"bars": 8}), L("bounce", {"beats": 16, "width": 0.4, "floor": 0.15})],
        [L("fire_color"), L("fire", {"floor": 0.1}), L("energy", {"floor": 0.5})],
    ],
    "outro": [
        [L("wash", {"bars": 4}), L("fade_out"), L("breathe", {"bars": 2, "depth": 0.4})],
        [L("spread", {"beats": 8}), L("sparkle", {"rate": 0.5, "density": 0.3}), L("fade_out")],
    ],
    "idle": [
        [L("wash", {"bars": 8}), L("breathe", {"bars": 4, "depth": 0.5})],
    ],
}
# How harsh each recipe is (0 soft .. 1 harsh), in RECIPES order. Scene choice prefers
# recipes near the track's intensity; sections not listed pick from all of theirs.
HARDNESS: Dict[str, List[float]] = {
    "groove": [0.45, 0.6, 0.5, 0.35, 0.7, 0.5, 0.55, 0.4, 0.45, 0.55, 0.35],
    "drop": [0.6, 0.75, 0.8, 0.7, 0.9, 0.7, 0.65, 0.75, 0.8, 0.25, 0.3, 0.7, 0.65, 0.35],
}
NEAR = 0.3                  # how far from the track's intensity a recipe may be
# Intensity a track needs (in Auto) before builds strobe, and before drops get the extra strobe.
BUILD_STROBE_FROM = 0.45
PEAK_FROM = 0.65
UNSURE_SECTION = 0.5           # section confidence below this (room audio guessing) ...
UNSURE_LEVEL = 0.35            # ... caps the look's intensity: no strobes in Auto, softer recipes
# Laid over the running scene during a rekordbox drum fill. Into a drop it gets harder.
FILL = [L("chase", {"pattern": "random", "beats": 0.25, "floor": 0.3, "tail": 0.0})]
FILL_INTO_DROP = [L("chase", {"pattern": "left_to_right", "beats": 0.25, "floor": 0.2}),
                  L("strobe", {"per_beat": 2})]
# Higher energy modes reach for strobes in drops; chill leaves them out.
PEAK_EXTRAS: Dict[str, List[Layer]] = {
    "drop": [L("random_strobe", {"per_beat": 2, "density": 0.6, "for_beats": 16})],   # first 4 bars of a drop
}


@dataclass
class Scene:
    section: str
    layers: List[Layer]
    seed: int
    beat0: float
    accent: str = ""          # "uv" or "amber" accent for fixtures that have it
    intensity: float = 0.5    # the track's intensity when the scene was chosen
    transition: str = ""      # how this scene came in: "" cut, "fade", "wipe:<pattern>" or "dip"
    transition_beats: float = 0.0
    name: str = ""            # the user effect this scene runs, if it's one of yours
    movers: str = ""          # the position your effect points the moving heads at ("" = with the music)
    beam: Dict[str, str] = field(default_factory=dict)    # its gobo, spin and prism settings


# Gobos and prisms on spots that have them. Intros, outros and idle stay open; the rest
# pick a new gobo every phrase, drops add the prism, breakdowns turn the gobo slowly.
GOBO_COUNT = 6            # wraps round a smaller wheel
PHRASE_BEATS = 32         # 8 bars
SPIN = {"still": 0.0, "slow": 0.15, "fast": 0.6}
OPEN_SECTIONS = ("idle", "intro", "outro")


def beam_look(section: str, beat: float, seed: int, beam: Dict[str, str]) -> Tuple[int, float, bool]:
    """(gobo, spin, prism) for this moment: 0 is the open wheel."""
    gobo = beam.get("gobo") or ("open" if section in OPEN_SECTIONS else "change")
    spin = beam.get("gobo_spin") or ("slow" if section == "break" else "still")
    prism = beam.get("prism") or ("on" if section == "drop" else "off")
    k = 0 if gobo == "open" else 1 + (seed + int(beat // PHRASE_BEATS)) % GOBO_COUNT
    return k, SPIN[spin] if k else 0.0, prism == "on"


def xy_pan_tilt(xy) -> Optional[Tuple[float, float]]:
    """The console XY pad's (across, up), 0..1, as pan and tilt. Up runs from the tilt floor
    to straight out, so the pad can't point beams lower than the music's shapes do."""
    if xy is None:
        return None
    x, y = (max(0.0, min(1.0, float(v))) for v in xy)
    return x, TILT_MIN + (1.0 - TILT_MIN) * y


@dataclass
class Settings:
    look: str = "Deep ocean"
    energy: str = "auto"
    hold: bool = False
    strobe: bool = False
    blackout: bool = False
    flash: bool = False       # momentary: everything full white while held
    speed: float = 1.0        # 0.5 half time, 1 normal, 2 double time
    tap_bpm: float = 0.0      # tapped tempo (TAP_MIN..TAP_MAX) the effects follow instead of the music's; 0 = follow the music. Never saved
    music: str = "auto"       # auto | audio | xdj | sim | file
    fills: bool = True        # react to rekordbox drum fills
    fog: bool = False         # fog armed; never saved, so every launch starts disarmed
    haze: bool = False        # hazers on (a thin steady haze); never saved, every launch starts off
    haze_level: float = 0.3   # how hard a hazer runs while on, 0..1; saved
    laser: bool = False       # lasers armed (after a confirmation); never saved, lapses after 6 h
    color: str = ""           # colour override (#rrggbb) over the look; "" follows the look. Never saved
    groups: Dict[str, float] = field(default_factory=dict)   # per fixture group level 0..1 (missing = full). Never saved
    flash_groups: List[str] = field(default_factory=list)    # groups flashed full white while held
    xy: Optional[Tuple[float, float]] = None  # the console's XY pad while a finger is on it: (across, up) 0..1. Never saved

    # Only the choices that should survive a restart. hold/strobe/blackout/flash are momentary.
    SAVED = ("look", "energy", "music", "fills", "haze_level")

    def save(self, path) -> None:
        data = {k: getattr(self, k) for k in self.SAVED}
        if data["music"] == "recording":       # a replay never survives a restart: the next gig hears real music
            data["music"] = "auto"
        save_json(path, data)

    @classmethod
    def load(cls, path) -> "Settings":
        from pathlib import Path
        st = cls()
        try:
            data = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            return st
        if data.get("look") in LOOKS or data.get("look") == KEY_LOOK:
            st.look = data["look"]
        if data.get("energy") in ENERGY_MODES:
            st.energy = data["energy"]
        if isinstance(data.get("music"), str):
            st.music = data["music"]
        if isinstance(data.get("fills"), bool):
            st.fills = data["fills"]
        if isinstance(data.get("haze_level"), (int, float)) and not isinstance(data["haze_level"], bool):
            st.haze_level = max(0.0, min(1.0, float(data["haze_level"])))
        return st


class LiveEngine(Source):
    name = "live"

    def __init__(self, music_sources: Dict[str, MusicSource], settings: Optional[Settings] = None,
                 seed: Optional[int] = None, settings_path=None) -> None:
        self.music_sources = music_sources
        self.settings_path = settings_path
        self.settings = settings or (Settings.load(settings_path) if settings_path else Settings())
        self.guard = StrobeGuard()
        self.fog = FogGuard()
        self.lasers = LaserGuard()
        self.laser_on = False
        self._fog_now = False
        self._repick = False        # the energy knob moved: pick a fresh scene (with a transition) on the next frame
        self._fog_drop_seen: Optional[float] = None
        self.strobe_allowed = True
        self._flash_since = 0.0
        self.fade_from: Optional[Scene] = None
        self._pal_target: Optional[list] = None
        self._pal_from: Optional[list] = None
        self._pal_shown: Optional[list] = None
        self._pal_t0 = 0.0
        self._groups_seen: list = []
        self._parts: dict = {}
        self.part_names: Dict[str, str] = {}
        self._pos: Dict[str, tuple] = {}
        self._last_move = 0.0
        self._aim_patch = None
        self._aim_heads: Dict[str, tuple] = {}     # moving heads: id -> (profile shape, has a laser)
        self.rng = random.Random(seed)
        self.scene: Optional[Scene] = None
        self._pixel_patch = None
        self._pixel_points: List[Any] = []
        self.last_out: Dict[str, LightState] = {}   # the last frame's states, for the console's meters
        self.music = MusicState()
        self.active_music = "none"
        self._last_recipe: Dict[str, tuple] = {}
        self.manual: Optional[CueEngine] = None          # cues.CueEngine: manual playbacks laid over this output
        self.user_effects: Optional[UserEffectStore] = None    # user_effects.UserEffectStore: your effects, picked like recipes
        self.preview: Optional[dict] = None   # an effect editor preview running instead of the scene
        self.recorder: Optional[ShowRecorder] = None        # recorder.ShowRecorder: writes the music and scene choices while on
        self._lock = threading.Lock()

    def save_settings(self) -> None:
        if self.settings_path:
            try:
                self.settings.save(self.settings_path)
            except OSError as e:
                log.warning("Could not save settings: %s", e)

    # ------------------------------------------------------------------ music
    def pick_music(self, now: float) -> MusicState:
        m = self._pick_music(now)
        self._blend_audio(m, now)
        return m

    def _blend_audio(self, m: MusicState, now: float) -> None:
        """With the XDJ (or a file) setting the beat and structure, let a live sound input add
        the real punch: loudness and kick come from what the room is actually hearing."""
        if self.active_music == "audio" or not m.playing:
            return
        src = self.music_sources.get("audio")
        if src is None:
            return
        try:
            a = src.state(now)
        except Exception:
            return
        if not a.playing:
            return
        m.live_audio = True
        m.energy = 0.5 * m.energy + 0.5 * a.energy
        m.kick = a.kick
        if not m.phrases and a.section in ("build", "drop", "break"):
            # Track without rekordbox phrase analysis: take breaks, builds and drops from
            # what the room hears, timed in the XDJ's beats.
            m.section = a.section
            m.section_start = float(int(m.beat - (a.beat - a.section_start)))
            m.section_beats = 0.0
            m.section_confidence = a.section_confidence

    def _pick_music(self, now: float) -> MusicState:
        want = self.settings.music
        order = [want] if want != "auto" else ["xdj", "rekordbox", "audio", "file", "sim"]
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
    def _scene_rng(self, section: str, beat: float) -> random.Random:
        """With a known track, scenes come from the track and its position, so a track looks
        the same every time it's played (like a scripted show) but tracks differ."""
        t = self.music.track if self.music.playing else None
        if t and t.title:
            return random.Random(zlib.crc32(f"{t.title}|{t.artist}|{section}|{int(beat)}".encode()))
        return self.rng

    def intensity(self, m: Optional[MusicState] = None) -> float:
        """How hard the playing track should be lit, 0..1 (see engine.intensity). Tracks
        from the XDJ come scored from their analysis; anything else is scored from what is
        known (mood, BPM)."""
        m = m or self.music
        if not m.playing:
            return 0.5
        t = m.track
        if t.intensity is not None:
            return t.intensity
        return intensity_score(t.mood, t.bpm or m.bpm, t.genre).score

    def _choose(self, section: str, beat: float) -> Scene:
        options = RECIPES.get(section) or RECIPES["groove"]
        level = self.intensity()
        if self.music.section_confidence < UNSURE_SECTION:
            # Room audio guessing the section: a softer look, so a wrong guess doesn't hit hard.
            level = min(level, UNSURE_LEVEL)
        hard = HARDNESS.get(section)
        idxs = list(range(len(options)))
        if hard and len(hard) == len(options):
            near = [i for i in idxs if abs(hard[i] - level) <= NEAR]
            idxs = near if len(near) >= 2 else sorted(idxs, key=lambda i: abs(hard[i] - level))[:2]
        # Your effects tagged for this section and this intensity join the near recipes.
        pool = [("recipe", i) for i in idxs] + [("user", e["id"]) for e in self._user_candidates(section, level)]
        last = self._last_recipe.get(section)
        pool = [k for k in pool if k != last] or pool
        rng = self._scene_rng(section, beat)
        pick = rng.choice(pool)
        self._last_recipe[section] = pick
        name = movers = ""
        beam: Dict[str, str] = {}
        if pick[0] == "user":
            assert self.user_effects is not None      # user picks only exist with a store
            eff = self.user_effects.get(pick[1])
            layers, name, movers = compile_user_effect(eff), eff["name"], eff.get("movers", "")
            beam = {k: eff[k] for k in BEAM if k in eff}
        else:
            layers = list(options[pick[1]])
        mode = self.settings.energy
        # Strobes follow the energy knob first, then the track: Peak always, Chill never,
        # Auto (and Groove, a notch stricter) only for tracks hard enough to take them.
        if mode == "peak" or (mode == "auto" and level >= PEAK_FROM):
            layers += PEAK_EXTRAS.get(section, [])
        build_from = {"auto": BUILD_STROBE_FROM, "groove": 0.6, "peak": 0.0}.get(mode, 2.0)
        if level < build_from:
            layers = [ly for ly in layers if ly.effect not in STROBE_EFFECTS]
        accent = "uv" if section == "break" else ("amber" if section == "intro" else "")
        return Scene(section, layers, rng.randrange(1 << 30), float(int(beat)), accent, level, name=name,
                     movers=movers, beam=beam)

    def _user_candidates(self, section: str, level: float) -> List[dict]:
        if self.user_effects is None:
            return []
        try:
            return self.user_effects.candidates(section, level)
        except Exception as e:          # a bad effect file must never stop scene changes
            log.error("Skipped your effects for this scene: %s", e)
            return []

    # ------------------------------------------------------------------ editor preview
    def set_preview(self, layers: Optional[List[Layer]], now: float, name: str = "", movers: str = "",
                    beam: Optional[Dict[str, str]] = None) -> None:
        """Run ``layers`` instead of the scene for PREVIEW_S seconds (the effect editor
        renews it while open), or stop with None. It goes through the same frame as a
        scene: strobe budget and caps, flash, group levels, fog and laser rules, blackout,
        master and Kill all apply."""
        with self._lock:
            if layers is None:
                self.preview = None
                return
            m = self.music
            beat = m.beat if m.playing else now * PREVIEW_BPM / 60
            self.preview = {"layers": list(layers), "until": now + PREVIEW_S, "name": name, "movers": movers,
                            "beam": dict(beam or {}),
                            "seed": self.rng.randrange(1 << 30), "beat0": float(int(beat))}

    def _maybe_new_scene(self, m: MusicState, section: str) -> None:
        if self.settings.hold and self.scene:
            return
        s = self.scene
        if self._repick:
            self._repick = False
            if s is not None and s.section == section:
                self._set_scene(self._choose(section, m.beat))
                return
        if s is None or s.section != section:
            # Start on the bar line so chases line up with the music.
            self._set_scene(self._choose(section, m.section_start if m.playing else m.beat))
            return
        # Change every 8 bars inside a section, on a bar line.
        if section not in ("build", "break") and m.beat - s.beat0 >= 32 and m.beat_in_bar == 0:
            self._set_scene(self._choose(section, m.beat))

    def _set_scene(self, new: Scene) -> None:
        """Hard cut into drops, builds and breaks (that's the moment). Other changes, and
        new scenes inside a drop, come in with a transition (fade, wipe or dip) on the beat."""
        old = self.scene
        entering = old is None or old.section != new.section
        hard = new.section in HARD_CUT and (entering or new.section != "drop")
        if old is None or hard or old.section == "build" or self.settings.hold:
            self.fade_from = None
        else:
            options = TRANSITIONS.get(new.section) or [("fade", FADE_BEATS)]
            kind, beats = random.Random(new.seed).choice(options)
            if kind == "cut":
                self.fade_from = None
            else:
                self.fade_from = old
                new.transition, new.transition_beats = kind, beats
        self.scene = new

    # ------------------------------------------------------------------ output
    def states(self, show, now: float):
        with self._lock:
            m = self.pick_music(now)
            self.music = m
            section = m.section if m.playing else "idle"
            self._maybe_new_scene(m, section)
            if self.recorder is not None and self.active_music != "recording":
                try:
                    self.recorder.tick(now, m, self.active_music, self.scene)
                except Exception as e:          # a full disk must never stop the show
                    log.error("Recording stopped: %s", e)
                    self.recorder.stop()
            order = show.patch.ordered()
            n = len(order)
            if not n or self.scene is None:
                return {}
            pv = self.preview
            if pv is not None and now >= pv["until"]:
                self.preview = pv = None
            palette = self._glide(self.palette(m), now)
            if not m.playing:   # idle: keep time ourselves so the slow wash still moves
                m = (MusicState(beat=now * PREVIEW_BPM / 60, bpm=PREVIEW_BPM) if pv
                     else MusicState(beat=now * 0.5, bpm=30))
            beat0 = pv["beat0"] if pv else self.scene.beat0
            fx_music = m
            speed = self.settings.speed if self.settings.speed in SPEEDS else 1.0
            tap = self.settings.tap_bpm
            if tap and m.playing and m.bpm > 0:
                speed *= max(0.25, min(4.0, tap / m.bpm))     # follow the tapped tempo, not the music's
            if speed != 1.0:
                # Effects see a faster or slower beat clock; scene boundaries stay on the real one.
                fx_music = MusicState(**{**vars(m), "beat": beat0 + (m.beat - beat0) * speed,
                                         "bpm": m.bpm * speed})
            groups = [f.groups for f in order]
            if groups != self._groups_seen:
                self._groups_seen = groups
                self._parts, self.part_names = split_parts(groups), part_names(groups)
            ctx = Ctx(n=n, xs=[f.x for f in order], groups=groups, music=fx_music, palette=palette,
                      seed=pv["seed"] if pv else self.scene.seed, beat0=beat0, parts=self._parts,
                      ys=[f.y for f in order])
            # Strobe safety: cap how long the room strobes, and let go of a stuck button.
            if self.guard.manual_expired(now, self.settings.strobe):
                self.settings.strobe = False
            layers = list(pv["layers"]) if pv else list(self.scene.layers) + self._fill_layers(m, section)
            if self.settings.energy == "chill" and not pv:      # Chill never strobes, even in a scene picked before it
                layers = [ly for ly in layers if ly.effect not in STROBE_EFFECTS]
            cues = self._cue_frame(show, order, now)
            strobing = self.settings.strobe or bool(cues and cues.strobing) or any(
                ly.effect in STROBE_EFFECTS and strobe_active(ly, ctx) for ly in layers)
            self.strobe_allowed = self.guard.tick(now, strobing)
            if not self.strobe_allowed:
                layers = [ly for ly in layers if ly.effect not in STROBE_EFFECTS]
            colors, levels = apply_layers(ctx, layers)
            if not pv:
                colors, levels = self._crossfade(ctx, m, colors, levels)

            # Drop hit: a white flash on the first beat of a drop (a colour hit on soft tracks).
            if section == "drop" and 0 <= m.beat - m.section_start < 1 and not self.settings.hold and not pv:
                k = 1 - (m.beat - m.section_start)
                soft = self.scene.intensity < SOFT_BELOW
                colors = [palette[0] if soft else (1.0, 1.0, 1.0)] * n
                levels = [max(lv, k * (0.8 if soft else 1.0)) for lv in levels]

            mode = self.settings.energy
            scale = {"chill": 0.6, "groove": 0.85, "peak": 1.0, "auto": 0.8 + 0.2 * self.scene.intensity}[mode]
            out = {}
            for f, c, lv in zip(order, colors, levels):
                st = LightState(intensity=max(0.0, min(1.0, lv * scale)), color=c)
                if self.scene.accent == "uv":
                    st.uv = 0.6 * st.intensity
                elif self.scene.accent == "amber":
                    st.amber = 0.4 * st.intensity
                out[f.id] = st

            self._move(order, m, section, now, out, show, pv["movers"] if pv else self.scene.movers)
            gobo, spin, prism = beam_look(section, m.beat, ctx.seed, pv["beam"] if pv else self.scene.beam)
            for st in out.values():
                st.gobo, st.gobo_spin, st.prism = gobo, spin, prism
            if self._pixel_patch is not show.patch:
                self._pixel_patch = show.patch
                self._pixel_points = stage_pixels(show.patch, show.library)
            # An editor preview shows only the effect being edited, so no pixel look over it.
            if m.playing and not pv and not (
                    section == "drop" and not self.settings.hold and 0 <= m.beat - m.section_start < 1):
                apply_pixel_look(out, self._pixel_points, ctx, section, self.scene.intensity,
                                 m.section_progress, bool(self.settings.color))
            if cues is not None:
                # Manual cues go over the engine here, so the flash and strobe keys, group
                # levels, fog, lasers, blackout and the strobe budget below all still apply.
                try:
                    cues.apply(out, self.strobe_allowed, now)
                except Exception as e:
                    log.error("Cue playback skipped a frame: %s", e)
            if self.settings.xy is not None:     # the XY pad wins over cues too, while a finger is on it
                for fid, (pan, tilt) in self._pos.items():
                    held = out.get(fid)
                    if held is not None:
                        held.pan, held.tilt = pan, tilt

            if self.settings.flash:
                self._flash_since = self._flash_since or now
                if now - self._flash_since > 5.0:      # a held flash is a hit, not a state
                    self.settings.flash = False
            else:
                self._flash_since = 0.0
            if self.settings.flash:
                for st in out.values():
                    st.color, st.intensity, st.uv, st.amber = (1.0, 1.0, 1.0), 1.0, 0.0, 0.0
                    st.pixels = ()
            if self.settings.strobe and self.strobe_allowed:
                on = (m.beat * max_per_beat(m.bpm, 4) if m.bpm else now * 8) % 1.0 < 0.35
                for st in out.values():
                    st.color, st.intensity, st.uv, st.amber = (1.0, 1.0, 1.0), (1.0 if on else 0.0), 0.0, 0.0
                    st.pixels = ()
                    st.extra[STROBE_GATE] = 1.0      # strobe panels on multi-part bars join in
            self._groups(order, out)
            fog = self._fog(m, section, now)
            self.laser_on = self._laser(m, section, now)
            haze = self._haze()
            for st in out.values():
                st.fog = fog
                st.haze = haze
                if self.laser_on:
                    st.extra["laser"] = 1.0
            if self.settings.blackout:
                for st in out.values():
                    st.intensity = 0.0
            self.last_out = out
            return out

    def _cue_frame(self, show, order, now: float):
        if self.manual is None:
            return None
        try:
            self.manual.timeline_tick(self.music, now, bool(getattr(show, "killed", False)))
        except Exception as e:      # a timeline bug must not stop the cues or the show
            log.error("Cue timeline skipped a frame: %s", e)
        try:
            return self.manual.frame(show, order, now)
        except Exception as e:      # a cue bug must never take the auto show down
            log.error("Cue playback skipped a frame: %s", e)
            return None

    def _groups(self, order, out) -> None:
        """Group faders scale their fixtures (a fixture in several groups takes the lowest),
        and a held group flash puts that group at full white over everything else."""
        levels, flashing = self.settings.groups, set(self.settings.flash_groups)
        if not levels and not flashing:
            return
        for f in order:
            st = out.get(f.id)
            if st is None:
                continue
            if flashing.intersection(f.groups):
                st.color, st.intensity, st.uv, st.amber = (1.0, 1.0, 1.0), 1.0, 0.0, 0.0
                st.pixels = ()
                continue
            k = min((levels.get(g, 1.0) for g in f.groups), default=1.0)
            if k < 1.0:
                st.intensity *= k
                st.uv *= k
                st.amber *= k

    def _laser(self, m: MusicState, section: str, now: float) -> bool:
        """Lasers run (their own sound show) only during drops, only when armed, never in
        Chill or a blackout, and only on tracks hard enough to strobe."""
        if (self.lasers.armed_at is not None) != self.settings.laser:
            self.lasers.arm(self.settings.laser, now)
        if not self.lasers.armed(now):
            self.settings.laser = False      # lapsed
            return False
        if self.settings.blackout or not m.playing or section != "drop" or self.settings.energy == "chill":
            return False
        level = self.scene.intensity if self.scene else self.intensity(m)
        return self.settings.energy == "peak" or level >= BUILD_STROBE_FROM

    def energy_changed(self) -> None:
        """The energy knob moved: the running scene was picked under the old setting, so replace it."""
        self._repick = True

    def fog_now(self) -> bool:
        """The Fog button: one burst on the next frame (still needs arming and the hourly cap)."""
        self._fog_now = True
        return self.fog.armed

    def _fog(self, m: MusicState, section: str, now: float) -> float:
        """Fog pump level. Bursts at the start of a drop on tracks hard enough to strobe,
        never in Chill, never during a blackout. The guard enforces arming, burst length,
        cooldown and the hourly cap."""
        if self.fog.armed != self.settings.fog:
            self.fog.arm(self.settings.fog, now)
        if self.settings.blackout:
            self.fog.stop(now)
            self._fog_now = False
            return 0.0
        if self._fog_now:
            self._fog_now = False
            self.fog.request(now, manual=True)
        if m.playing and section == "drop" and 0 <= m.beat - m.section_start < 2:
            if self._fog_drop_seen != m.section_start:
                self._fog_drop_seen = m.section_start
                level = self.scene.intensity if self.scene else self.intensity(m)
                if self.settings.energy != "chill" and (self.settings.energy == "peak" or level >= BUILD_STROBE_FROM):
                    self.fog.request(now)
        return self.fog.level(now)

    def _haze(self) -> float:
        """Hazer level: a steady low output while switched on, 0 when off. No bursts and no
        cooldown (a hazer runs all night), but it is never on at launch, and Kill and
        blackout zero every frame like they do for fog."""
        return max(0.0, min(1.0, self.settings.haze_level)) if self.settings.haze else 0.0

    def _heads(self, show) -> Dict[str, tuple]:
        """The moving heads in the patch that can be pointed at things (aim.py)."""
        if self._aim_patch is not show.patch:
            self._aim_patch, heads = show.patch, {}
            for f in show.patch.fixtures:
                try:
                    prof = show.library.get(f.profile)
                except KeyError:
                    continue
                if prof.kind == "moving_head":
                    heads[f.id] = (prof.shape(), prof.laser_part or prof.hazard == "laser")
            self._aim_heads = heads
        return self._aim_heads

    def _move(self, order, m: MusicState, section: str, now: float, out, show=None, movers: str = "") -> None:
        """Pan and tilt for moving heads (ignored by fixtures without them). Shapes follow the
        section and the beat; each head is offset by its stage position so they fan out.
        Positions are smoothed so a section change swings the heads instead of snapping.
        A head pointed somewhere on the Stage view, or by the effect that's running, aims
        there instead; one with a laser never aims into the room unless lasers are armed."""
        _, bars, pw, tw = MOVES.get(section, MOVES["groove"])
        options = SECTION_SHAPES.get(section, SECTION_SHAPES["groove"])
        seed = self.scene.seed if self.scene is not None else 0
        shape = shape_of(movers) or options[seed % len(options)]
        heads = self._heads(show) if show is not None else {}
        stage = show.patch.stage if show is not None else {}
        positions = show.patch.positions if show is not None else []
        scene_aim = resolve_aim(movers, positions) if heads else None
        t = (m.beat / (bars * 4.0)) * 2 * math.pi
        dt = min(0.2, max(0.0, now - self._last_move)) if self._last_move else 0.0
        self._last_move = now
        k = 1 - math.exp(-dt / 0.25) if dt else 1.0
        pad = xy_pan_tilt(self.settings.xy)
        n = len(order)
        for i, f in enumerate(order):
            x = f.x - 0.5
            if shape in SPREAD_SHAPES:
                dx, dy = offset(shape, t + phase(i, n))
                pan, tilt = 0.5 + pw * dx, 0.6 + tw * dy
            elif shape == "circle":
                pan, tilt = 0.5 + pw * math.cos(t + x * 2), 0.6 + tw * math.sin(t + x * 2)
            elif shape == "figure8":
                pan, tilt = 0.5 + pw * math.sin(t + x), 0.6 + tw * math.sin(2 * (t + x))
            elif shape == "sweep":
                pan, tilt = 0.5 + pw * math.sin(t), 0.55 + 0.2 * m.section_progress + tw * math.sin(2 * t)
            else:   # fan: heads spread out across the room and snap in on the beat
                spread = 0.5 + 0.5 * math.cos(math.pi * m.phase)
                pan, tilt = 0.5 + x * 2 * pw * spread + 0.05 * math.sin(t), 0.65 + tw * math.sin(t)
            tilt = max(TILT_MIN, min(1.0, tilt))
            pan = max(0.0, min(1.0, pan))
            head = heads.get(f.id)
            if head is not None:
                aim = resolve_aim(f.point_at, positions) or scene_aim
                if aim is not None and head[1] and not self.settings.laser and aims_audience(aim, f, stage):
                    aim = None           # a head with a laser: not at the crowd unless lasers are armed
                if aim is not None:
                    pan, tilt = pan_tilt(f, head[0], stage, aim_point(aim, f, stage, m.beat), self._pos.get(f.id))
            if pad is not None and not (head is not None and head[1] and not self.settings.laser):
                pan, tilt = pad       # a head with a laser ignores the pad (it could reach the crowd) until lasers are armed
            prev = self._pos.get(f.id, (pan, tilt))
            pan, tilt = prev[0] + (pan - prev[0]) * k, prev[1] + (tilt - prev[1]) * k
            self._pos[f.id] = (pan, tilt)
            st = out.get(f.id)
            if st is not None:
                st.pan, st.tilt = pan, tilt

    def _crossfade(self, ctx: Ctx, m: MusicState, colors, levels):
        f, sc = self.fade_from, self.scene
        if f is None or sc is None:
            return colors, levels
        beats = sc.transition_beats or FADE_BEATS
        t = (m.beat - sc.beat0) / beats
        if t >= 1 or t < 0:
            self.fade_from = None
            return colors, levels
        old_ctx = Ctx(n=ctx.n, xs=ctx.xs, groups=ctx.groups, music=ctx.music, palette=ctx.palette,
                      seed=f.seed, beat0=f.beat0, parts=ctx.parts, ys=ctx.ys)
        oc, ol = apply_layers(old_ctx, [ly for ly in f.layers if ly.effect not in STROBE_EFFECTS])
        kind = sc.transition or "fade"
        if kind == "dip":
            # Old scene dims to 20% over the first half, new one rises out of it.
            if t < 0.5:
                return oc, [lv * (1 - 1.6 * t) for lv in ol]
            return colors, [lv * (0.2 + 1.6 * (t - 0.5)) for lv in levels]
        if kind.startswith("wipe:"):
            places = order_along(ctx, kind[5:])
            ts = [max(0.0, min(1.0, (t * (1 + WIPE_EDGE) - pos) / WIPE_EDGE)) for pos in places]
        else:
            e = t * t * (3 - 2 * t)                     # eased fade
            ts = [e] * len(colors)
        colors = [tuple(a[k] + (b[k] - a[k]) * w for k in range(3)) for a, b, w in zip(oc, colors, ts)]
        levels = [a + (b - a) * w for a, b, w in zip(ol, levels, ts)]
        return colors, levels

    def _glide(self, target, now: float):
        """Glide into a new palette (look, key or colour change) instead of jumping."""
        target = [tuple(c) for c in target]
        if self._pal_target is None:
            self._pal_target, self._pal_from, self._pal_t0 = target, target, now
        elif target != self._pal_target:
            self._pal_from = self._pal_shown or self._pal_target
            self._pal_target, self._pal_t0 = target, now
        k = (now - self._pal_t0) / PALETTE_GLIDE_S
        start = self._pal_from or target
        if k >= 1 or len(start) != len(target):
            shown = target
        else:
            k = k * k * (3 - 2 * k)
            shown = [tuple(a[i] + (b[i] - a[i]) * k for i in range(3)) for a, b in zip(start, target)]
        self._pal_shown = shown
        return shown

    def _describe_layer(self, ly: Layer) -> dict:
        d = ly.describe()
        part = ly.params.get("part")
        if part:
            d["summary"] = f"{d['summary']} · {self.part_names.get(part, part)}"
        return d

    def palette(self, m: MusicState):
        if self.settings.color:
            try:
                c = hex_rgb(self.settings.color)
            except ValueError:
                c = None
            if c:
                # One colour everywhere; a darker shade keeps two-colour effects readable.
                return [c, tuple(v * 0.55 for v in c), c]
        if self.settings.look == KEY_LOOK:
            pal = key_palette(m.track.key) if m.playing else None
            if pal:
                return pal
            return [hex_rgb(h) for h in LOOKS["Deep ocean"]]
        return [hex_rgb(h) for h in LOOKS.get(self.settings.look, LOOKS["Deep ocean"])]

    def _fill_layers(self, m: MusicState, section: str) -> List[Layer]:
        if not (self.settings.fills and m.playing and m.in_fill) or self.settings.hold:
            return []
        if section == "build" or self.settings.energy == "chill":
            return []           # builds already climb; chill stays calm
        level = self.scene.intensity if self.scene is not None else self.intensity(m)
        hard = self.settings.energy == "peak" or level >= BUILD_STROBE_FROM
        return FILL_INTO_DROP if m.next_section == "drop" and hard else FILL

    def describe(self) -> dict:
        m = self.music
        s = self.scene
        return {
            "name": self.name,
            "music": m.to_dict(),
            "music_source": self.active_music,
            "music_sources": {k: v.describe() for k, v in self.music_sources.items()},
            "scene": {"section": s.section, "layers": [self._describe_layer(ly) for ly in s.layers], "accent": s.accent,
                      "since_beat": s.beat0, "name": s.name} if s else None,
            "preview": {"name": self.preview["name"],
                        "seconds_left": round(max(0.0, self.preview["until"] - time.monotonic()), 1)}
                       if self.preview else None,
            "palette": ["#%02x%02x%02x" % tuple(int(round(c * 255)) for c in rgb) for rgb in self.palette(m)],
            "settings": vars(self.settings),
            "safety": self.guard.describe(time.monotonic()),
            "fog": self.fog.describe(time.monotonic()),
            "haze": {"on": bool(self.settings.haze), "level": self.settings.haze_level},
            "laser": {**self.lasers.describe(time.monotonic()), "on": self.laser_on},
            "intensity": self._describe_intensity(m),
        }

    def _describe_intensity(self, m: MusicState) -> dict:
        level = self.intensity(m)
        why = list(m.track.intensity_why) if m.playing and m.track.intensity is not None else []
        if m.playing and not why:
            why = [w for w in (f"rekordbox mood {m.track.mood}" if m.track.mood else "",
                               f"{(m.track.bpm or m.bpm):.0f} BPM" if (m.track.bpm or m.bpm) else "") if w]
        mode = self.settings.energy
        strobes = mode == "peak" or (mode == "auto" and level >= BUILD_STROBE_FROM) or (mode == "groove" and level >= 0.6)
        return {"score": round(level, 2), "label": intensity_label(level), "why": why,
                "strobes": strobes, "drop_strobe": mode == "peak" or (mode == "auto" and level >= PEAK_FROM)}

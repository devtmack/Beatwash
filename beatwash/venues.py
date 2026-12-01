# SPDX-License-Identifier: GPL-3.0-or-later
"""Venue profiles: the whole rig for one gig, saved under a name and loaded in one go.

A venue holds the patch (fixtures, addresses, groups, 3D stage positions and room), the
engine defaults that suit the room (look, energy, speed, fills, group levels), which
MIDI preset each controller port uses, and the manual cues, playbacks and group modes. It never holds anything momentary or safety
related: fog and laser arming, strobe, blackout, flash, kill, master and the colour
override always start from their safe defaults, whatever a venue file says. Cues never carry fog
or laser values, and loading a venue stops every running playback.

Venues live as one JSON file each in ``<data dir>/venues``. Export adds the JSON of any
fixture profile that isn't built in, so a venue moves to another laptop whole.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from .patch import Patch

FORMAT = "beatwash-venue"
VERSION = 1
ENGINE_KEYS = ("look", "energy", "speed", "fills")
_SLUG = re.compile(r"[^a-z0-9]+")
_KEY = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


def slug(name: str) -> str:
    return _SLUG.sub("-", name.strip().lower()).strip("-")[:48] or "venue"


def _clean_name(name) -> str:
    name = " ".join(str(name or "").split())[:60]
    if not name:
        raise ValueError("Give the venue a name")
    return name


def clean_engine(data) -> dict:
    """Keep only the saved engine defaults, checked against what the engine accepts."""
    from .engine import ENERGY_MODES, KEY_LOOK, LOOKS, SPEEDS
    data = data if isinstance(data, dict) else {}
    out: dict = {}
    if data.get("look") in LOOKS or data.get("look") == KEY_LOOK:
        out["look"] = data["look"]
    if data.get("energy") in ENERGY_MODES:
        out["energy"] = data["energy"]
    try:
        if float(data.get("speed")) in SPEEDS:
            out["speed"] = float(data["speed"])
    except (TypeError, ValueError):
        pass
    if isinstance(data.get("fills"), bool):
        out["fills"] = data["fills"]
    groups = data.get("groups")
    if isinstance(groups, dict):
        levels = {}
        for g, v in groups.items():
            try:
                v = max(0.0, min(1.0, float(v)))
            except (TypeError, ValueError):
                continue
            if v < 1.0:
                levels[str(g)[:60]] = round(v, 3)
        out["groups"] = levels
    return out


def clean_midi(data) -> Dict[str, str]:
    data = data if isinstance(data, dict) else {}
    presets = data.get("presets") if isinstance(data.get("presets"), dict) else {}
    return {str(port)[:120]: str(p)[:60] for port, p in presets.items() if p}


class VenueStore:
    def __init__(self, folder: Path, show, engine=None, midi=None,
                 user_profile_dir: Optional[Path] = None) -> None:
        self.folder = Path(folder)
        self.show = show
        self.engine = engine
        self.midi = midi
        self.user_profile_dir = user_profile_dir
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ files
    def _path(self, vid: str) -> Path:
        if not vid or slug(vid) != vid:
            raise KeyError(vid)
        return self.folder / f"{vid}.json"

    def _read(self, vid: str) -> dict:
        path = self._path(vid)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise KeyError(vid) from None
        except (OSError, ValueError) as e:
            raise ValueError(f"Couldn't read that venue: {e}") from e
        return data

    def _write(self, vid: str, data: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self._path(vid)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _free_id(self, name: str) -> str:
        base = slug(name)
        vid, n = base, 2
        while (self.folder / f"{vid}.json").exists():
            vid, n = f"{base}-{n}", n + 1
        return vid

    def _state_path(self) -> Path:
        return self.folder / "current.txt"

    @property
    def current(self) -> str:
        try:
            vid = self._state_path().read_text(encoding="utf-8").strip()
        except OSError:
            return ""
        return vid if vid and (self.folder / f"{vid}.json").exists() else ""

    def _set_current(self, vid: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self._state_path().write_text(vid, encoding="utf-8")

    # ------------------------------------------------------------------ capture / apply
    def capture(self, name: str) -> dict:
        """The rig as it is right now, as a venue document."""
        data = {"format": FORMAT, "version": VERSION, "name": _clean_name(name),
                "saved": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "patch": self.show.patch.to_dict()}
        if self.engine is not None:
            st = self.engine.settings
            data["engine"] = clean_engine({**{k: getattr(st, k) for k in ENGINE_KEYS},
                                           "groups": dict(st.groups)})
        if self.midi is not None:
            data["midi"] = {"presets": dict(self.midi.selected)}
        cues = self._cues()
        if cues is not None:
            data["cues"] = cues.to_dict()
        mine = self._effects()
        if mine is not None:
            data["effects"] = mine.venue_effects()
        return data

    def _cues(self):
        return getattr(self.engine, "manual", None) if self.engine is not None else None

    def _effects(self):
        return getattr(self.engine, "user_effects", None) if self.engine is not None else None

    def check(self, data: dict) -> Patch:
        """Raise ValueError if ``data`` isn't a venue this library can load."""
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            raise ValueError("That isn't a Beatwash venue file")
        if int(data.get("version", 0)) > VERSION:
            raise ValueError("That venue was saved by a newer Beatwash; update first")
        _clean_name(data.get("name"))
        try:
            patch = Patch.from_dict(data.get("patch") or {})
        except (TypeError, ValueError, KeyError) as e:
            raise ValueError(f"Bad fixture data in the venue: {e}") from e
        issues = patch.validate(self.show.library)
        if issues:
            raise ValueError("The venue's patch has problems: " +
                             "; ".join(i.message for i in issues[:3]))
        if "cues" in data:
            from .cues import clean as clean_cues
            try:
                clean_cues(data["cues"])
            except (TypeError, ValueError, AttributeError) as e:
                raise ValueError(f"Bad cues in the venue: {e}") from e
        if "effects" in data:
            from .engine.user_effects import clean_venue_effects
            try:
                clean_venue_effects(data["effects"])
            except (TypeError, ValueError, AttributeError) as e:
                raise ValueError(f"Bad effects in the venue: {e}") from e
        return patch

    def apply(self, data: dict) -> None:
        patch = self.check(data)
        self.show.set_patch(patch)
        if self.engine is not None:
            from .controls import change_engine
            eng = clean_engine(data.get("engine"))
            levels = {g: 1.0 for g in self.engine.settings.groups}   # back to full, then the venue's
            levels.update(eng.pop("groups", {}))
            change_engine(self.engine, {**eng, "groups": levels})
        if self.midi is not None and hasattr(self.midi, "apply_presets"):
            self.midi.apply_presets(clean_midi(data.get("midi")))
        cues = self._cues()
        if cues is not None:
            if "cues" in data:
                cues.load_dict(data["cues"])     # stops every playback, then replaces the cues
            else:
                cues.release_all()               # a venue saved before cues keeps today's cues
        mine = self._effects()
        if mine is not None and "effects" in data:
            mine.load_venue(data["effects"])     # global effects stay; venue effects swap

    # ------------------------------------------------------------------ API
    def summary(self, vid: str, data: dict) -> dict:
        patch = data.get("patch") or {}
        fixtures = patch.get("fixtures") or []
        return {"id": vid, "name": data.get("name", vid), "saved": data.get("saved", ""),
                "fixtures": len(fixtures),
                "groups": sorted({g for f in fixtures for g in (f.get("groups") or [])}),
                "cues": len((data.get("cues") or {}).get("cues") or []) if isinstance(data.get("cues"), dict) else 0,
                "effects": len(data.get("effects") or []) if isinstance(data.get("effects"), list) else 0,
                "current": vid == self.current}

    def list(self) -> List[dict]:
        out = []
        if self.folder.is_dir():
            for path in sorted(self.folder.glob("*.json")):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(data, dict) and data.get("format") == FORMAT:
                    out.append(self.summary(path.stem, data))
        out.sort(key=lambda v: v["name"].lower())
        return out

    def describe(self) -> dict:
        return {"venues": self.list(), "current": self.current}

    def save_current(self, name: str, vid: str = "") -> str:
        """Save the rig as it is now: over venue ``vid``, or as a new venue."""
        with self._lock:
            data = self.capture(name)
            if vid:
                self._read(vid)          # must exist
            else:
                vid = self._free_id(name)
            self._write(vid, data)
            self._set_current(vid)
            return vid

    def load(self, vid: str) -> None:
        with self._lock:
            self.apply(self._read(vid))
            self._set_current(vid)

    def rename(self, vid: str, name: str) -> None:
        with self._lock:
            data = self._read(vid)
            data["name"] = _clean_name(name)
            self._write(vid, data)

    def duplicate(self, vid: str, name: str = "") -> str:
        with self._lock:
            data = self._read(vid)
            data["name"] = _clean_name(name or f"{data.get('name', vid)} copy")
            new = self._free_id(data["name"])
            self._write(new, data)
            return new

    def delete(self, vid: str) -> None:
        with self._lock:
            path = self._path(vid)
            if not path.exists():
                raise KeyError(vid)
            path.unlink()
            if self.current == "" and self._state_path().exists():
                self._state_path().unlink()

    def export(self, vid: str) -> dict:
        data = self._read(vid)
        profiles = {}
        if self.user_profile_dir is not None:
            for f in (data.get("patch") or {}).get("fixtures") or []:
                key = f.get("profile", "")
                path = self.user_profile_dir / f"{key}.json"
                if _KEY.fullmatch(key or "") and key not in profiles and path.is_file():
                    try:
                        profiles[key] = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        pass
        if profiles:
            data["profiles"] = profiles
        return data

    def import_(self, data: dict) -> str:
        """Add a venue from an exported file. Installs any fixture profiles it carries."""
        with self._lock:
            if not isinstance(data, dict) or data.get("format") != FORMAT:
                raise ValueError("That isn't a Beatwash venue file")
            profiles = data.pop("profiles", None) or {}
            if not isinstance(profiles, dict):
                raise ValueError("Bad fixture profiles in the venue file")
            lib = self.show.library
            for key, prof in profiles.items():
                if key in lib.profiles:
                    continue
                if not _KEY.fullmatch(str(key)) or self.user_profile_dir is None:
                    raise ValueError(f"Bad fixture profile name {key!r}")
                try:
                    lib.add(key, prof, self.user_profile_dir)
                except Exception as e:
                    raise ValueError(f"Fixture profile {key!r} didn't load: {e}") from e
            self.check(data)
            name = _clean_name(data["name"])
            clean = {"format": FORMAT, "version": VERSION, "name": name,
                     "saved": str(data.get("saved", ""))[:32],
                     "patch": Patch.from_dict(data["patch"]).to_dict(),
                     "engine": clean_engine(data.get("engine")),
                     "midi": {"presets": clean_midi(data.get("midi"))}}
            if "cues" in data:
                from .cues import clean_doc
                clean["cues"] = clean_doc(data["cues"])
            if "effects" in data:
                from .engine.user_effects import clean_venue_effects
                clean["effects"] = clean_venue_effects(data["effects"])
            vid = self._free_id(name)
            self._write(vid, clean)
            return vid

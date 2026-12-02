# SPDX-License-Identifier: GPL-3.0-or-later
"""Changes to the live engine's settings, shared by the web page and MIDI controllers."""

from __future__ import annotations


def change_engine(engine, data: dict) -> dict:
    """Apply a settings change. Raises ValueError with a readable message on bad input."""
    from .engine import ENERGY_MODES, KEY_LOOK, LOOKS, SPEEDS
    st = engine.settings
    if "look" in data:
        if data["look"] not in LOOKS and data["look"] != KEY_LOOK:
            raise ValueError(f"Unknown look {data['look']!r}")
        st.look = data["look"]
    if "energy" in data:
        if data["energy"] not in ENERGY_MODES:
            raise ValueError(f"Unknown energy mode {data['energy']!r}")
        if st.energy != data["energy"]:
            st.energy = data["energy"]
            engine.energy_changed()
    if "speed" in data:
        if float(data["speed"]) not in SPEEDS:
            raise ValueError(f"Speed must be one of {list(SPEEDS)}")
        st.speed = float(data["speed"])
    if "tap_bpm" in data:      # 0 goes back to following the music
        from .engine.core import TAP_MAX, TAP_MIN
        v = float(data["tap_bpm"])
        if v and not TAP_MIN <= v <= TAP_MAX:
            raise ValueError(f"Tapped tempo must be {TAP_MIN:.0f} to {TAP_MAX:.0f} BPM")
        st.tap_bpm = round(v, 1)
    for k in ("hold", "strobe", "blackout", "flash", "fills", "fog", "haze"):
        if k in data:
            setattr(st, k, bool(data[k]))
    if "haze_level" in data:
        st.haze_level = round(max(0.0, min(1.0, float(data["haze_level"]))), 3)
    if "music" in data:
        st.music = str(data["music"])
    if "laser" in data:
        if data["laser"] and not data.get("confirm_above_heads"):
            raise ValueError("Confirm the lasers are mounted above head height first")
        st.laser = bool(data["laser"])
    if "color" in data:
        st.color = _color(data["color"])
    if "groups" in data:
        if not isinstance(data["groups"], dict):
            raise ValueError("groups must map a group name to a level")
        levels = dict(st.groups)
        for g, v in data["groups"].items():
            v = max(0.0, min(1.0, float(v)))
            if v >= 1.0:
                levels.pop(str(g), None)
            else:
                levels[str(g)] = round(v, 3)
        st.groups = levels
    if "flash_groups" in data:
        st.flash_groups = [str(g) for g in (data["flash_groups"] or [])]
    if data.get("fog_now"):
        engine.fog_now()
    if data.get("next_scene") and engine.scene:
        engine.scene = None     # the next tick picks a fresh scene
    engine.save_settings()
    return vars(st)


def _color(v) -> str:
    """A colour override: "" (follow the look) or #rrggbb."""
    v = (v or "").strip().lower()
    if not v:
        return ""
    if len(v) == 7 and v[0] == "#":
        try:
            int(v[1:], 16)
            return v
        except ValueError:
            pass
    raise ValueError(f"Colour must look like #ff2200, not {v!r}")

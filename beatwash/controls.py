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
        st.energy = data["energy"]
    if "speed" in data:
        if float(data["speed"]) not in SPEEDS:
            raise ValueError(f"Speed must be one of {list(SPEEDS)}")
        st.speed = float(data["speed"])
    for k in ("hold", "strobe", "blackout", "flash", "fills", "fog"):
        if k in data:
            setattr(st, k, bool(data[k]))
    if "music" in data:
        st.music = str(data["music"])
    if "laser" in data:
        if data["laser"] and not data.get("confirm_above_heads"):
            raise ValueError("Confirm the lasers are mounted above head height first")
        st.laser = bool(data["laser"])
    if data.get("fog_now"):
        engine.fog_now()
    if data.get("next_scene") and engine.scene:
        engine.scene = None     # the next tick picks a fresh scene
    engine.save_settings()
    return vars(st)

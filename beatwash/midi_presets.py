# SPDX-License-Identifier: GPL-3.0-or-later
"""Built-in MIDI layouts and their controller-specific feedback messages."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

PRESET_DIR = Path(__file__).parent / "presets" / "midi"
KEY = re.compile(r"(note|cc):([1-9]|1[0-6]):([0-9]|[1-9][0-9]|1[01][0-9]|12[0-7])")


@dataclass(frozen=True)
class Binding:
    action: str
    level: float | None = None


@dataclass(frozen=True)
class Preset:
    label: str
    help: str
    controls: dict[str, Binding]
    shifted: dict[str, Binding]
    shift: str | None
    leds: dict[str, tuple[int, int]]
    setup: tuple[int, ...]
    reset: tuple[int, ...]


def load_presets(actions: dict) -> dict[str, Preset]:
    from .engine import ENERGY_MODES, KEY_LOOK, LOOKS, SPEEDS

    required = {"kill", "blackout", "flash", "strobe", "hold", "next_scene",
                "master", "group:PARs", "group:Bars"}
    required.update(f"look:{name}" for name in (*LOOKS, KEY_LOOK))
    required.update(f"energy:{name}" for name in ENERGY_MODES)
    required.update(f"speed:{rate:g}" for rate in SPEEDS)

    # Cue playbacks are optional extras: a preset may map some, all or none of them.
    optional = {a for a in actions if a.startswith("pb:")}

    def bindings(entries):
        out = {}
        for key, value in entries.items():
            binding = Binding(value) if isinstance(value, str) else Binding(**value)
            if not KEY.fullmatch(key) or binding.action not in required | optional:
                raise ValueError(f"Invalid preset binding {key}: {binding.action}")
            if binding.level is not None and (not key.startswith("note:") or
                    actions[binding.action].kind != "fader" or not 0 <= binding.level <= 1):
                raise ValueError(f"Invalid stepped fader {key}")
            out[key] = binding
        return out

    out = {}
    for path in sorted(PRESET_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        main = bindings(data["controls"])
        shifted = bindings(data.get("shifted", {}))
        shift = data.get("shift")
        if shifted and (not shift or not KEY.fullmatch(shift) or shift in main or shift in shifted):
            raise ValueError(f"Invalid shift key in {path.name}")
        if {b.action for b in (*main.values(), *shifted.values())} - optional != required:
            raise ValueError(f"Missing controls in {path.name}")
        leds = {}
        for key, (channel, velocity) in data.get("leds", {}).items():
            if key not in main or not 1 <= channel <= 16 or not 1 <= velocity <= 127:
                raise ValueError(f"Invalid feedback for {key} in {path.name}")
            leds[key] = (channel, velocity)
        setup, reset = (tuple(data.get(name, [])) for name in ("setup", "reset"))
        if any(not isinstance(byte, int) or not 0 <= byte <= 127 for byte in (*setup, *reset)):
            raise ValueError(f"Invalid mode message in {path.name}")
        out[path.stem] = Preset(data["label"], data["help"], main, shifted, shift, leds, setup, reset)
    return out


def led_message(key: str, channel: int, value: int):
    from mido import Message

    kind, _, number = key.split(":")
    if kind == "cc":
        return Message("control_change", channel=channel - 1, control=int(number), value=value)
    return Message("note_on", channel=channel - 1, note=int(number), velocity=value)

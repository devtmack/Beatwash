# SPDX-License-Identifier: GPL-3.0-or-later
"""MIDI controllers: any USB pad or fader box (APC mini, Launchpad, a DJ controller...).

Plug it into the laptop, open the Live page, pick an action and press "Learn", then
touch the pad or move the fader. Mappings are saved. Controllers can be plugged in or
pulled out while the show runs.

Pads can flash, strobe, black out, hold the look, pick a look, energy or speed, trigger
a new scene or a fog burst, kill, and GO, back, pause or release a cue playback. A fader
can drive the master, a group or a playback. Arming fog or lasers
is deliberately not available on MIDI: that takes the screen.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .controls import change_engine
from .midi_presets import Binding, led_message, load_presets

log = logging.getLogger(__name__)

LEARN_TIMEOUT_S = 15.0


@dataclass
class Action:
    id: str
    label: str
    kind: str            # "momentary" | "toggle" | "trigger" | "select" | "fader"


def actions() -> List[Action]:
    from .engine import ENERGY_MODES, KEY_LOOK, LOOKS, SPEEDS
    out = [
        Action("flash", "Flash (hold)", "momentary"),
        Action("strobe", "Strobe (hold)", "momentary"),
        Action("blackout", "Blackout", "toggle"),
        Action("hold", "Hold look", "toggle"),
        Action("next_scene", "New scene", "trigger"),
        Action("fog_now", "Fog now (when armed)", "trigger"),
        Action("kill", "Kill all", "toggle"),
        Action("master", "Master fader", "fader"),
        Action("group:PARs", "PARs fader", "fader"),
        Action("group:Bars", "Bars fader", "fader"),
    ]
    out += [Action(f"energy:{e}", f"Energy: {e}", "select") for e in ENERGY_MODES]
    out += [Action(f"speed:{v:g}", {0.5: "Half time", 1.0: "Normal speed", 2.0: "Double time"}.get(v, f"Speed {v:g}x"), "select")
            for v in SPEEDS]
    out += [Action(f"look:{k}", f"Look: {k}", "select") for k in list(LOOKS) + [KEY_LOOK]]
    out += playback_actions()
    return out


def playback_actions() -> List[Action]:
    """Manual cue playbacks: GO, BACK, pause, release and a fader for each."""
    from .cues import PLAYBACKS
    out = []
    for n in range(1, PLAYBACKS + 1):
        out += [Action(f"pb:{n}:go", f"Playback {n}: GO", "trigger"),
                Action(f"pb:{n}:back", f"Playback {n}: back", "trigger"),
                Action(f"pb:{n}:pause", f"Playback {n}: pause", "trigger"),
                Action(f"pb:{n}:release", f"Playback {n}: release", "trigger"),
                Action(f"pb:{n}:fader", f"Playback {n}: fader", "fader")]
    return out


@dataclass
class Event:
    key: str             # "note:1:36" or "cc:1:48" (channel 1-16)
    value: float         # 0..1
    press: Optional[bool]   # True press, False release, None for a fader move


def to_event(msg) -> Optional[Event]:
    t = getattr(msg, "type", "")
    ch = getattr(msg, "channel", 0) + 1
    if t == "note_on":
        v = msg.velocity / 127.0
        return Event(f"note:{ch}:{msg.note}", v, msg.velocity > 0)
    if t == "note_off":
        return Event(f"note:{ch}:{msg.note}", 0.0, False)
    if t == "control_change":
        v = msg.value / 127.0
        return Event(f"cc:{ch}:{msg.control}", v, None)
    return None


class MidoBackend:
    """Real ports through mido + python-rtmidi."""

    def __init__(self) -> None:
        import mido  # noqa: F401  (raises if missing)
        self.mido = mido
        self.mido.get_input_names()      # raises if no rtmidi backend

    def names(self) -> List[str]:
        return list(self.mido.get_input_names())

    def open(self, name: str):
        return self.mido.open_input(name)

    def open_feedback(self, name: str):
        names = self.mido.get_output_names()
        if name in names:
            return self.mido.open_output(name)

        def identity(port):
            port = re.sub(r"^midi(?:in|out)(\d+)", r"midi\1", port.lower())
            return re.sub(r" \d+$", "", port)

        matches = [output for output in names if identity(output) == identity(name)]
        return self.mido.open_output(matches[0]) if len(matches) == 1 else None


class Midi:
    def __init__(self, show, engine, path: Optional[Path] = None, backend=None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.show = show
        self.engine = engine
        self.path = path
        self.clock = clock
        self.mapping: Dict[str, str] = {}          # message key -> action id
        self.ports: Dict[str, Any] = {}          # mido input ports
        self.error = ""
        self.learning: Optional[str] = None
        self._learn_since = 0.0
        self.last: Optional[dict] = None
        self._actions = {a.id: a for a in actions()}
        self.presets = load_presets(self._actions)
        self.selected: dict[str, str] = {}
        self._shifted: set[str] = set()
        self._held: dict[tuple[str, str], str] = {}
        self._outputs: dict[str, Any] = {}        # mido output ports
        self._feedback: dict[str, dict[str, int]] = {}
        self._next_feedback = 0.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        if path and path.exists():
            try:
                stored = json.loads(path.read_text(encoding="utf-8"))
                self.mapping = {k: v for k, v in stored.get("mapping", {}).items()
                                if v in self._actions}
                self.selected = {name: preset for name, preset in stored.get("presets", {}).items()
                                 if preset in self.presets}
            except Exception as e:
                log.warning("Couldn't read MIDI mappings: %s", e)
        if backend is None:
            try:
                backend = MidoBackend()
            except Exception as e:
                self.error = "MIDI isn't available on this computer (needs python-rtmidi)."
                log.info("MIDI unavailable: %s", e)
        self.backend = backend

    # ------------------------------------------------------------------ ports
    def start(self) -> None:
        if self.backend is None or self._thread:
            return
        self._thread = threading.Thread(target=self._run, name="midi", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        for name in list(self.ports):
            self._disconnect(name)

    def scan(self) -> None:
        """Open controllers that appeared, drop ones that were pulled out."""
        try:
            names = [n for n in self.backend.names() if "through" not in n.lower()]
        except Exception as e:
            self.error = f"Couldn't list MIDI devices: {e}"
            return
        self.error = ""
        for n in list(self.ports):
            if n not in names:
                self._disconnect(n)
                log.info("MIDI controller gone: %s", n)
        for n in names:
            if n not in self.ports:
                try:
                    self.ports[n] = self.backend.open(n)
                    log.info("MIDI controller connected: %s", n)
                except Exception as e:
                    log.warning("Couldn't open MIDI %s: %s", n, e)
            with self._lock:
                self._open_feedback(n)

    def _disconnect(self, name: str) -> None:
        with self._lock:
            self._release_port(name)
            self._close_feedback(name)
            port = self.ports.pop(name, None)
            if port is not None:
                try:
                    port.close()
                except Exception as e:
                    log.debug("Couldn't close MIDI input %s: %s", name, e)

    def poll(self) -> None:
        for name, port in list(self.ports.items()):
            try:
                for msg in port.iter_pending():
                    ev = to_event(msg)
                    if ev:
                        self.handle(ev, name)
            except Exception as e:           # a yanked cable shows up here
                log.warning("MIDI %s: %s", name, e)
                self._disconnect(name)
        now = self.clock()
        if now >= self._next_feedback:
            self._next_feedback = now + 0.05
            with self._lock:
                for name in list(self._outputs):
                    self._send_feedback(name)

    def _run(self) -> None:
        next_scan = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= next_scan:
                self.scan()
                next_scan = now + 2.0
            self.poll()
            time.sleep(0.004)

    # ------------------------------------------------------------------ mapping
    def learn(self, action: Optional[str]) -> None:
        if action is not None and action not in self._actions:
            raise ValueError(f"Unknown action {action!r}")
        with self._lock:
            self.learning = action
            self._learn_since = self.clock()

    def set_preset(self, port: str, preset_id: str) -> None:
        with self._lock:
            if port not in self.ports:
                raise ValueError("Select a connected MIDI input")
            if preset_id and preset_id not in self.presets:
                raise ValueError(f"Unknown MIDI preset {preset_id!r}")
            if self.selected.get(port, "") == preset_id:
                return
            self._release_port(port)
            self._close_feedback(port)
            if preset_id:
                self.selected[port] = preset_id
            else:
                self.selected.pop(port, None)
            self._save()
            self._open_feedback(port)

    def apply_presets(self, presets: dict) -> None:
        """Replace every port's preset choice (a venue load). Ports needn't be plugged in;
        unknown preset ids are skipped."""
        with self._lock:
            wanted = {str(port): str(p) for port, p in (presets or {}).items() if p in self.presets}
            if wanted == self.selected:
                return
            for port in set(self.selected) | set(wanted):
                if self.selected.get(port, "") != wanted.get(port, "") and port in self.ports:
                    self._release_port(port)
                    self._close_feedback(port)
            self.selected = wanted
            self._save()
            for port in wanted:
                self._open_feedback(port)

    def unmap(self, key: str) -> None:
        with self._lock:
            self.mapping.pop(key, None)
            self._save()

    def clear(self) -> None:
        with self._lock:
            self.mapping.clear()
            self._save()

    def _save(self) -> None:
        if not self.path:
            return
        try:
            data = {"mapping": self.mapping, "presets": self.selected}
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            temp.replace(self.path)
        except OSError as e:
            log.warning("Couldn't save MIDI mappings: %s", e)

    def handle(self, ev: Event, port: str = "") -> None:
        with self._lock:
            self._handle(ev, port)

    def _handle(self, ev: Event, port: str) -> None:
        preset = self.presets.get(self.selected.get(port, ""))
        learned = self.mapping.get(ev.key)
        preset_binding = None
        if preset:
            if port in self._shifted:
                preset_binding = preset.shifted.get(ev.key)
            preset_binding = preset_binding or preset.controls.get(ev.key)
        preset_kill = preset_binding is not None and preset_binding.action == "kill"
        binding = Binding(learned) if learned and not preset_kill else preset_binding
        self.last = {"key": ev.key, "name": key_name(ev.key), "value": round(ev.value, 2),
                     "port": port, "action": binding.action if binding else ""}
        press = ev.press if ev.press is not None else ev.value >= 0.5
        held_key = (port, ev.key)
        if not press:
            self._release(held_key)
        if preset and ev.key == preset.shift:
            if press:
                self._shifted.add(port)
            else:
                self._shifted.discard(port)
            return
        if preset_kill:
            if press:
                self.show.killed = True
            return
        if self.learning and self.clock() - self._learn_since > LEARN_TIMEOUT_S:
            self.learning = None
        if self.learning and (ev.press is not False):
            act = self._actions[self.learning]
            # a pad needs a press; a fader takes any move
            if act.kind == "fader" or ev.press or ev.key.startswith("cc:"):
                self.mapping[ev.key] = act.id
                self.learning = None
                self.last["action"] = act.id
                self._save()
                return
        if binding is None:
            return
        act = self._actions[binding.action]
        if act.kind == "momentary":
            if press and self.engine is not None and held_key not in self._held:
                self._held[held_key] = act.id
                change_engine(self.engine, {act.id: True})
            return
        if binding.level is not None:
            if not press:
                return
            ev = Event(ev.key, binding.level, True)
        self._do(act, ev)

    def _release(self, key: tuple[str, str]) -> None:
        action = self._held.pop(key, None)
        if action and action not in self._held.values():
            change_engine(self.engine, {action: False})

    def _release_port(self, port: str) -> None:
        self._shifted.discard(port)
        for key in list(self._held):
            if key[0] == port:
                self._release(key)

    def _do(self, act: Action, ev: Event) -> None:
        press = ev.press if ev.press is not None else ev.value >= 0.5   # buttons that send CC
        if act.id.startswith("pb:"):
            self._playback(act, ev, press)
            return
        if act.kind == "fader":
            if act.id == "master":
                self.show.master = max(0.0, min(1.0, ev.value))
            elif self.engine is not None:
                group = act.id.split(":", 1)[1]
                change_engine(self.engine, {"groups": {group: ev.value}})
            return
        if self.engine is None and act.id != "kill":
            return
        if not press:
            return
        if act.id == "kill":
            self.show.killed = not self.show.killed
        elif act.kind == "toggle":
            change_engine(self.engine, {act.id: not getattr(self.engine.settings, act.id)})
        elif act.kind == "trigger":
            change_engine(self.engine, {act.id: True})
        elif act.kind == "select":
            what, val = act.id.split(":", 1)
            change_engine(self.engine, {what: float(val) if what == "speed" else val})

    def _playback(self, act: Action, ev: Event, press: bool) -> None:
        cues = getattr(self.engine, "manual", None)
        if cues is None:
            return
        _, n, what = act.id.split(":")
        try:
            if what == "fader":
                cues.set_fader(n, ev.value)
            elif press:
                getattr(cues, what)(n)
        except (KeyError, ValueError) as e:      # an empty playback: nothing to do
            log.debug("MIDI %s: %s", act.id, e)

    def _open_feedback(self, port: str) -> None:
        preset = self.presets.get(self.selected.get(port, ""))
        opener = getattr(self.backend, "open_feedback", None)
        if port not in self.ports or port in self._outputs or not preset or not opener:
            return
        if not (preset.leds or preset.setup):
            return
        try:
            output = opener(port)
            if output is None:
                return
            self._outputs[port] = output
            self._feedback[port] = {}
            if preset.setup:
                from mido import Message
                output.send(Message("sysex", data=preset.setup))
        except Exception as e:
            log.warning("Couldn't start MIDI feedback on %s: %s", port, e)
            self._close_feedback(port)

    def _close_feedback(self, port: str) -> None:
        output = self._outputs.pop(port, None)
        previous = self._feedback.pop(port, {})
        if output is None:
            return
        preset = self.presets[self.selected[port]]
        try:
            for key, value in previous.items():
                if value:
                    output.send(led_message(key, preset.leds[key][0], 0))
            if preset.reset:
                from mido import Message
                output.send(Message("sysex", data=preset.reset))
        except Exception as e:
            log.debug("Couldn't clear MIDI feedback on %s: %s", port, e)
        finally:
            try:
                output.close()
            except Exception as e:
                log.debug("Couldn't close MIDI output %s: %s", port, e)

    def _is_active(self, binding: Binding) -> bool:
        action = binding.action
        if action == "kill":
            return self.show.killed
        if action == "master":
            return binding.level is not None and abs(self.show.master - binding.level) < 0.01
        if self.engine is None:
            return False
        settings = self.engine.settings
        kind, _, value = action.partition(":")
        if kind == "pb":
            cues = getattr(self.engine, "manual", None)
            n, _, what = value.partition(":")
            return what == "go" and cues is not None and cues.is_active(n)
        if kind == "group":
            return binding.level is not None and abs(settings.groups.get(value, 1.0) - binding.level) < 0.01
        if kind in {"look", "energy", "speed"}:
            return getattr(settings, kind) == (float(value) if kind == "speed" else value)
        return kind in {"blackout", "hold", "flash", "strobe"} and getattr(settings, kind)

    def _send_feedback(self, port: str) -> None:
        preset = self.presets[self.selected[port]]
        previous = self._feedback[port]
        try:
            for key, (channel, on) in preset.leds.items():
                learned = self.mapping.get(key)
                binding = preset.controls[key]
                if learned and binding.action != "kill":
                    binding = Binding(learned)
                value = on if self._is_active(binding) else 0
                if previous.get(key) != value:
                    self._outputs[port].send(led_message(key, channel, value))
                    previous[key] = value
        except Exception as e:
            log.warning("MIDI feedback %s: %s", port, e)
            self._close_feedback(port)

    def describe(self) -> dict:
        with self._lock:
            return self._describe()

    def _describe(self) -> dict:
        if self.learning and self.clock() - self._learn_since > LEARN_TIMEOUT_S:
            self.learning = None
        return {"available": self.backend is not None, "error": self.error, "ports": sorted(self.ports),
                "presets": [{"id": key, "label": p.label, "help": p.help} for key, p in self.presets.items()],
                "selected_presets": dict(self.selected), "feedback_ports": sorted(self._outputs),
                "mapping": [{"key": k, "action": v, "label": self._actions[v].label, "name": key_name(k)}
                            for k, v in sorted(self.mapping.items(), key=lambda kv: list(self._actions).index(kv[1]))],
                "learning": self.learning, "last": self.last,
                "actions": [{"id": a.id, "label": a.label, "kind": a.kind} for a in self._actions.values()]}


def key_name(key: str) -> str:
    kind, ch, num = key.split(":")
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    if kind == "note":
        n = int(num)
        return f"Pad {names[n % 12]}{n // 12 - 1} (note {n}, ch {ch})"
    return f"Control {num} (ch {ch})"

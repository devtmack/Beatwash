"""MIDI controllers: any USB pad or fader box (APC mini, Launchpad, a DJ controller...).

Plug it into the laptop, open the Live page, pick an action and press "Learn", then
touch the pad or move the fader. Mappings are saved. Controllers can be plugged in or
pulled out while the show runs.

Pads can flash, strobe, black out, hold the look, pick a look, energy or speed, trigger
a new scene or a fog burst, and kill. A fader can drive the master. Arming fog or lasers
is deliberately not available on MIDI: that takes the screen.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .controls import change_engine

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
    ]
    out += [Action(f"energy:{e}", f"Energy: {e}", "select") for e in ENERGY_MODES]
    out += [Action(f"speed:{v:g}", {0.5: "Half time", 1.0: "Normal speed", 2.0: "Double time"}.get(v, f"Speed {v:g}x"), "select")
            for v in SPEEDS]
    out += [Action(f"look:{k}", f"Look: {k}", "select") for k in list(LOOKS) + [KEY_LOOK]]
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


class Midi:
    def __init__(self, show, engine, path: Optional[Path] = None, backend=None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.show = show
        self.engine = engine
        self.path = path
        self.clock = clock
        self.mapping: Dict[str, str] = {}          # message key -> action id
        self.ports: Dict[str, object] = {}
        self.error = ""
        self.learning: Optional[str] = None
        self._learn_since = 0.0
        self.last: Optional[dict] = None
        self._actions = {a.id: a for a in actions()}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        if path and path.exists():
            try:
                self.mapping = {k: v for k, v in json.loads(path.read_text(encoding="utf-8")).get("mapping", {}).items()
                                if v in self._actions}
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
        for p in list(self.ports.values()):
            try:
                p.close()
            except Exception:
                pass
        self.ports.clear()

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
                try:
                    self.ports.pop(n).close()
                except Exception:
                    pass
                log.info("MIDI controller gone: %s", n)
        for n in names:
            if n not in self.ports:
                try:
                    self.ports[n] = self.backend.open(n)
                    log.info("MIDI controller connected: %s", n)
                except Exception as e:
                    log.warning("Couldn't open MIDI %s: %s", n, e)

    def poll(self) -> None:
        for name, port in list(self.ports.items()):
            try:
                for msg in port.iter_pending():
                    ev = to_event(msg)
                    if ev:
                        self.handle(ev, name)
            except Exception as e:           # a yanked cable shows up here
                log.warning("MIDI %s: %s", name, e)
                try:
                    self.ports.pop(name).close()
                except Exception:
                    pass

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
        self.learning = action
        self._learn_since = self.clock()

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
            self.path.write_text(json.dumps({"mapping": self.mapping}, indent=2), encoding="utf-8")
        except OSError as e:
            log.warning("Couldn't save MIDI mappings: %s", e)

    def handle(self, ev: Event, port: str = "") -> None:
        self.last = {"key": ev.key, "name": key_name(ev.key), "value": round(ev.value, 2), "port": port,
                     "action": self.mapping.get(ev.key, "")}
        if self.learning and self.clock() - self._learn_since > LEARN_TIMEOUT_S:
            self.learning = None
        if self.learning and (ev.press is not False):
            act = self._actions[self.learning]
            # a pad needs a press; a fader takes any move
            if act.kind == "fader" or ev.press or ev.key.startswith("cc:"):
                with self._lock:
                    self.mapping[ev.key] = act.id
                self.learning = None
                self.last["action"] = act.id
                self._save()
                return
        aid = self.mapping.get(ev.key)
        if aid:
            self._do(self._actions[aid], ev)

    def _do(self, act: Action, ev: Event) -> None:
        press = ev.press if ev.press is not None else ev.value >= 0.5   # buttons that send CC
        if act.kind == "fader":
            self.show.master = max(0.0, min(1.0, ev.value))
            return
        if self.engine is None and act.id != "kill":
            return
        if act.kind == "momentary":
            change_engine(self.engine, {act.id: press})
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

    def describe(self) -> dict:
        if self.learning and self.clock() - self._learn_since > LEARN_TIMEOUT_S:
            self.learning = None
        return {"available": self.backend is not None, "error": self.error, "ports": sorted(self.ports),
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

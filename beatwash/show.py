"""The show loop: ask the active source for light states, render, send to outputs."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .fixtures import ProfileLibrary
from .outputs.base import Output
from .patch import Patch
from .render import BLACK, LightState, render_mode

States = Dict[str, LightState]


class Source:
    """Something that decides what the lights do: test pattern, live engine, ..."""

    name = "source"

    def states(self, show: "Show", now: float) -> States:
        raise NotImplementedError

    def describe(self) -> dict:
        return {"name": self.name}


class Idle(Source):
    name = "idle"

    def states(self, show, now):
        return {}


class TestPattern(Source):
    """Each fixture in turn, left to right: red, green, blue, white. Then all at half white."""

    name = "test pattern"
    STEP = 1.0
    COLORS = [("red", (1, 0, 0)), ("green", (0, 1, 0)), ("blue", (0, 0, 1)), ("white", (1, 1, 1))]

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.step_text = ""

    def states(self, show, now):
        order = show.patch.ordered()
        per_fixture = len(self.COLORS) * self.STEP
        cycle = per_fixture * len(order) + 3.0
        t = (now - self.started) % cycle if order else 0
        out: States = {}
        if t >= per_fixture * len(order):
            self.step_text = "All fixtures, half white"
            for f in order:
                out[f.id] = LightState(intensity=0.5, color=(1, 1, 1))
            return out
        idx = int(t // per_fixture)
        color_name, rgb = self.COLORS[int((t % per_fixture) // self.STEP)]
        f = order[idx]
        self.step_text = f"{f.name} {color_name}"
        out[f.id] = LightState(intensity=1.0, color=rgb)
        return out

    def describe(self):
        return {"name": self.name, "step": self.step_text}


class Show:
    def __init__(self, patch: Patch, library: ProfileLibrary, outputs: List[Output],
                 rate_hz: float = 40.0, show_path: Optional[Path] = None) -> None:
        self.patch = patch
        self.library = library
        self.outputs = outputs
        self.rate_hz = rate_hz
        self.show_path = show_path
        self.source: Source = Idle()
        self.killed = False
        self.master = 1.0
        self.identify: Optional[str] = None      # fixture id to flash
        self.frames: Dict[int, bytes] = {}
        self.states: States = {}
        self.listeners: List[Callable[[], None]] = []
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ control
    def set_source(self, source: Source) -> None:
        with self._lock:
            self.source = source

    def set_patch(self, patch: Patch) -> None:
        with self._lock:
            self.patch = patch
            if self.show_path:
                patch.save(self.show_path)

    # ------------------------------------------------------------------ loop
    def compute(self, now: Optional[float] = None) -> Dict[int, bytes]:
        now = time.monotonic() if now is None else now
        with self._lock:
            states = {} if self.killed else self.source.states(self, now)
            if self.identify and not self.killed:
                on = int(now * 4) % 2 == 0
                states[self.identify] = LightState(intensity=1.0 if on else 0.0, color=(1, 1, 1))
            values = {}
            for f in self.patch.fixtures:
                try:
                    mode = f.channels(self.library)
                except KeyError:
                    continue
                st = states.get(f.id)
                if st is not None and self.master < 1.0:
                    st = st.copy()
                    st.intensity *= self.master
                values[f.id] = render_mode(mode, st or BLACK)
            frames = self.patch.place(self.library, values)
            for u in self.patch.universes():
                frames.setdefault(u, bytearray(512))
            self.states = states
            self.frames = {u: bytes(fr) for u, fr in frames.items()}
            return self.frames

    def tick(self) -> None:
        frames = self.compute()
        for out in self.outputs:
            try:
                out.send(frames)
            except Exception as e:
                out.stats.errors += 1
                out.stats.last_error = str(e)
        for cb in list(self.listeners):
            try:
                cb()
            except Exception:
                pass

    def start(self) -> None:
        for out in self.outputs:
            out.start()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="show", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        # Leave the rig dark on the way out.
        self.killed = True
        try:
            frames = self.compute()
            for out in self.outputs:
                out.send(frames)
            time.sleep(0.1)
        finally:
            for out in self.outputs:
                out.stop()

    def _run(self) -> None:
        period = 1.0 / self.rate_hz
        next_t = time.monotonic()
        while not self._stop.is_set():
            self.tick()
            next_t += period
            delay = next_t - time.monotonic()
            if delay < -0.5:          # fell far behind (laptop slept): resync
                next_t = time.monotonic()
            elif delay > 0:
                self._stop.wait(delay)

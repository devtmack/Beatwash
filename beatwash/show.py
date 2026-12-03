# SPDX-License-Identifier: GPL-3.0-or-later
"""The show loop: ask the active source for light states, render, send to outputs."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .agent import AgentControl
from .fixtures import ProfileLibrary
from .outputs.base import Output
from .outputs.routing import RoutingOutput
from .patch import Patch, UNIVERSE_SIZE
from .laser import laser_values
from .render import BLACK, LASER_ON, LightState, apply_curve, render_mode

States = Dict[str, LightState]
log = logging.getLogger(__name__)

# What the rig shows if the active source breaks: a calm warm wash, so the room never
# goes dark or freezes on a strobe because of a bug.
SAFE_LOOK = LightState(intensity=0.45, color=(1.0, 0.55, 0.25))


class Source:
    """Something that decides what the lights do: test pattern, live engine, ..."""

    name = "source"
    fail_dark = False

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
                 rate_hz: float = 40.0, show_path: Optional[Path] = None,
                 blackout: Optional[Callable[[], bool]] = None) -> None:
        self.patch = patch
        self.library = library
        self.outputs = outputs
        self.routing = next((out for out in outputs if isinstance(out, RoutingOutput)), None)
        self.rate_hz = rate_hz
        self.show_path = show_path
        self.source: Source = Idle()
        self._killed = False
        self._preview_only = False
        self._blackout = blackout
        self.master = 1.0
        self.identify: Optional[str] = None      # fixture id to flash
        self.agent = AgentControl()              # an AI agent's hold (agent.py): replaces the source while on
        self.frames: Dict[int, bytes] = {}
        self.frame_no = 0                        # counts published frames, so a caller can wait for its change
        self.states: States = {}
        self.listeners: List[Callable[[], None]] = []
        self.source_errors = 0
        # Frame loop timing over the last second, for health() and tools/bench.py.
        self._loop = {"n": 0, "busy": 0.0, "worst": 0.0, "since": time.perf_counter()}
        self.loop_stats = {"fps": 0.0, "frame_ms": 0.0, "worst_ms": 0.0}
        self.last_error = ""
        self._last_logged = 0.0
        self._lock = threading.RLock()
        self._publish_lock = threading.Lock()
        self._patch_edit = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ control
    @property
    def killed(self) -> bool:
        return self._killed

    @killed.setter
    def killed(self, value: bool) -> None:
        with self._publish_lock:
            self._killed = bool(value)
            if self._killed:
                self._publish(self._zero_frames())

    @property
    def preview_only(self) -> bool:
        """Run the show on screen only: the engine, Live view and stage preview keep going
        from the real music, but USB, Art-Net and sACN get zeros. Never saved, so the
        lights always come back on at the next start."""
        return self._preview_only

    @preview_only.setter
    def preview_only(self, value: bool) -> None:
        with self._publish_lock:
            self._preview_only = bool(value)
            self._publish(self.frames)

    def blackout(self) -> bool:
        if self._blackout is not None:
            return self._blackout()
        return bool(getattr(getattr(self.source, "settings", None), "blackout", False))

    def describe_outputs(self) -> list[dict]:
        result: list[dict] = []
        for out in self.outputs:
            status = out.describe()
            if status["kind"] == "routing":
                result.extend(route for route in status["routes"] if route["active"])
                if status["legacy_artnet"]:
                    result.append(status["legacy_artnet"])
            else:
                result.append(status)
        return result

    def set_source(self, source: Source) -> None:
        with self._lock:
            self.source = source

    def set_patch(self, patch: Patch, *, preserve_routing: bool = False) -> None:
        with self._patch_edit:
            if preserve_routing:
                patch.output_routing = self.patch.output_routing
            routing = self.routing if patch.output_routing != self.patch.output_routing else None
            if routing:
                routing.mute()
            try:
                with self._lock:
                    if self.show_path:
                        patch.save(self.show_path)
                    self.patch = patch
                if routing:
                    routing.configure(patch.output_routing)
            finally:
                if routing:
                    routing.resume()

    def save_routing(self, data: dict | None) -> None:
        with self._patch_edit:
            patch = Patch(self.patch.fixtures, self.patch.name, self.patch.stage, data, self.patch.positions)
            self.set_patch(patch)

    # ------------------------------------------------------------------ loop
    def compute(self, now: Optional[float] = None) -> Dict[int, bytes]:
        now = time.monotonic() if now is None else now
        with self._lock:
            if self.killed:
                with self._publish_lock:
                    return self._zero_frames()
            held = self.agent.states(self.patch, now)
            states = held if held is not None else self._source_states(now)
            if states is None or self.blackout():
                with self._publish_lock:
                    return self._zero_frames()
            if self.identify:
                on = int(now * 4) % 2 == 0
                states[self.identify] = LightState(intensity=1.0 if on else 0.0, color=(1, 1, 1))
            values = {}
            for f in self.patch.fixtures:
                try:
                    mode = f.channels(self.library)
                    st = states.get(f.id)
                    prof = self.library.get(f.profile)
                    if prof.laser_part and not prof.part_mode_safe(mode):
                        # A GigBAR-style bar in an auto-show mode would run its own laser.
                        values[f.id] = bytes(mode.footprint)
                        continue
                    if prof.laser_part:
                        # Its built-in laser: a steady colour only when the engine (armed, in a
                        # drop) asks and the master is up, the same rule as any laser. See render.py.
                        on = bool(st and st.extra.get("laser", 0) >= 0.5 and self.master >= 0.05)
                        st = (st or BLACK).copy()
                        st.extra[LASER_ON] = 1.0 if on else 0.0
                    if prof.hazard == "laser":
                        # Only ever switched between off and the laser's own sound show,
                        # and only when the engine (armed, in a drop) asks. See laser.py.
                        on = bool(st and st.extra.get("laser", 0) >= 0.5 and self.master >= 0.05)
                        values[f.id] = laser_values(mode, on)
                        continue
                    if st is not None and self.master < 1.0:
                        st = st.copy()
                        st.intensity *= self.master
                    if st is not None and f.curve != "linear":
                        st = apply_curve(st, f.curve)
                    out = render_mode(mode, st or BLACK)
                    raw = self.agent.raw_for(f.id) if held is not None else None
                    if raw:
                        out = self._raw(mode, out, raw)
                    values[f.id] = out
                except KeyError:
                    continue
                except Exception as e:      # one bad fixture must not take the rest down
                    self._note_error(f"Fixture {f.id}: {e}", now)
            frames = self.patch.place(self.library, values)
            for u in self.patch.universes():
                frames.setdefault(u, bytearray(512))
            with self._publish_lock:
                if self.killed or self.blackout():
                    return self._zero_frames()
                self.states = states
                self.frames = {u: bytes(fr) for u, fr in frames.items()}
                return self.frames

    def _raw(self, mode, out: bytes, raw: Dict[int, int]) -> bytes:
        """An agent's exact channel values (checked in agent.py), with the master over dimmers."""
        buf = bytearray(out)
        for i, v in raw.items():
            if i < len(buf):
                buf[i] = int(round(v * self.master)) if mode.channels[i].role == "intensity" else v
        return bytes(buf)

    def _zero_frames(self) -> Dict[int, bytes]:
        self.states = {}
        self.frames = dict.fromkeys(self.patch.universes(), bytes(UNIVERSE_SIZE))
        return self.frames

    def _source_states(self, now: float) -> Optional[States]:
        try:
            return self.source.states(self, now)
        except Exception as e:
            self._note_error(f"{self.source.name}: {type(e).__name__}: {e}", now, exc=True)
            if self.source.fail_dark:
                return None
            return {f.id: SAFE_LOOK.copy() for f in self.patch.fixtures}

    def _note_error(self, msg: str, now: float, exc: bool = False) -> None:
        self.source_errors += 1
        self.last_error = msg
        if now - self._last_logged > 5.0:      # at most one log line every 5 s
            self._last_logged = now
            log.error("Show kept running after an error (%d so far): %s", self.source_errors, msg,
                      exc_info=exc)

    def health(self) -> dict:
        return {"errors": self.source_errors, "last_error": self.last_error, "loop": dict(self.loop_stats)}

    def _time_frame(self, start: float, end: float) -> None:
        lp = self._loop
        lp["n"] += 1
        lp["busy"] += end - start
        lp["worst"] = max(lp["worst"], end - start)
        span = end - lp["since"]
        if span >= 1.0:
            self.loop_stats = {"fps": round(lp["n"] / span, 1), "frame_ms": round(lp["busy"] / lp["n"] * 1000, 2),
                               "worst_ms": round(lp["worst"] * 1000, 2)}
            self._loop = {"n": 0, "busy": 0.0, "worst": 0.0, "since": end}

    def tick(self) -> None:
        try:
            frames = self.compute()
        except Exception as e:
            self._note_error(f"frame: {e}", time.monotonic(), exc=True)
            frames = None
        with self._publish_lock:
            if frames is None or self.killed or self.blackout():
                frames = self._zero_frames()
            self._publish(frames)
        for cb in list(self.listeners):
            try:
                cb()
            except Exception:
                pass

    def wait_frame(self, timeout: float = 0.25) -> None:
        """Wait until two more frames have gone out (the first may have been computed before
        the caller's change), so a readback shows what the rig really gets. No-op when the loop
        isn't running (tests compute frames themselves)."""
        if not (self._thread and self._thread.is_alive()):
            return
        want, end = self.frame_no + 2, time.monotonic() + timeout
        while self.frame_no < want and time.monotonic() < end:
            time.sleep(0.005)

    def _publish(self, frames: Dict[int, bytes]) -> None:
        self.frame_no += 1
        dark = None
        for out in self.outputs:
            try:
                if self._preview_only and out.kind != "simulated":
                    if dark is None:
                        dark = {u: bytes(UNIVERSE_SIZE) for u in frames}
                    out.send(dark)
                else:
                    out.send(frames)
            except Exception as e:
                out.stats.errors += 1
                out.stats.last_error = str(e)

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
        try:
            self.killed = True
        finally:
            for out in self.outputs:
                try:
                    out.stop()
                except Exception as e:
                    out.stats.errors += 1
                    out.stats.last_error = str(e)

    def _run(self) -> None:
        period = 1.0 / self.rate_hz
        next_t = time.monotonic()
        try:
            while not self._stop.is_set():
                start = time.perf_counter()     # monotonic ticks in ~15 ms steps on Windows
                self.tick()
                self._time_frame(start, time.perf_counter())
                next_t += period
                delay = next_t - time.monotonic()
                if delay < -0.5:          # fell far behind (laptop slept): resync
                    next_t = time.monotonic()
                elif delay > 0:
                    self._stop.wait(delay)
        finally:
            if not self._stop.is_set():
                self.killed = True

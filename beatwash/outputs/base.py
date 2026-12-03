# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from typing import Dict, Optional


def windows_fine_timer(enable: bool) -> None:
    """Ask Windows for 1 ms timing and the best thread priority for a running DMX worker.

    Windows 11 stops honouring timeBeginPeriod for processes it thinks are in the
    background (a minimised or hidden window), which stretches every sleep to ~15 ms or
    worse, so also opt this process out of that timer throttling."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        winmm = ctypes.WinDLL("winmm")
        (winmm.timeBeginPeriod if enable else winmm.timeEndPeriod)(1)
    except Exception:
        pass
    if not enable:
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class _Throttle(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

        # ProcessPowerThrottling = 4; ignore-timer-resolution bit = 0x4; state 0 = never throttle
        st = _Throttle(1, 0x4, 0)
        k32.SetProcessInformation(k32.GetCurrentProcess(), 4, ctypes.byref(st), ctypes.sizeof(st))
    except Exception:
        pass


def raise_thread_priority() -> None:
    """Call from inside the DMX thread: make Windows schedule it ahead of normal threads."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32")
        k32.SetThreadPriority(k32.GetCurrentThread(), 2)      # THREAD_PRIORITY_HIGHEST
    except Exception:
        pass


class Pacer:
    """Fixed-rate schedule on absolute deadlines, so a slow frame is followed by a short
    wait instead of pushing every later frame back. Sleeps coarsely, then spins for the
    last ``spin_s`` because Windows sleeps can overshoot by several milliseconds."""

    def __init__(self, period: float, clock=time.perf_counter, wait=None, spin_s: float = 0.002, stopped=lambda: False) -> None:
        self.period = period
        self._clock = clock
        self._wait = wait or time.sleep
        self._spin = spin_s
        self._stopped = stopped
        self._next: Optional[float] = None

    def reset(self) -> None:
        self._next = None

    def wait(self) -> float:
        """Block until the next frame is due. Returns the frame's scheduled start time."""
        now = self._clock()
        if self._next is None:
            self._next = now
        due: float = self._next
        # more than one whole period behind: drop the backlog, don't fire a burst of frames
        self._next = due + self.period if now - due < self.period else now + self.period
        while True:
            left = due - self._clock()
            if left <= 0 or self._stopped():
                return due
            if left > self._spin:
                self._wait(left - self._spin)


@dataclass
class FrameStats:
    frames: int = 0
    errors: int = 0
    last_error: str = ""
    _times: list = field(default_factory=list)

    def mark(self) -> None:
        self.frames += 1
        now = time.monotonic()
        self._times.append(now)
        cutoff = now - 2.0
        while self._times and self._times[0] < cutoff:
            self._times.pop(0)

    @property
    def fps(self) -> float:
        cutoff = time.monotonic() - 2.0
        times = [t for t in self._times if t >= cutoff]
        if len(times) < 2:
            return 0.0
        span = times[-1] - times[0]
        return (len(times) - 1) / span if span > 0 else 0.0


class Output:
    """Base class. ``send`` is called from the show loop with the latest frames."""

    kind = "base"

    def __init__(self) -> None:
        self.stats = FrameStats()

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def send(self, frames: Dict[int, bytes]) -> None:
        raise NotImplementedError

    def describe(self) -> dict:
        return {"kind": self.kind, "fps": round(self.stats.fps, 1), "frames": self.stats.frames,
                "errors": self.stats.errors, "last_error": self.stats.last_error}

"""Guardrails for running with nobody at the desk.

- Flashes never go faster than ``MAX_FLASH_HZ``, whatever the tempo or effect asks for.
- Strobing (effects or the manual button) gets a budget: at most ``BUDGET_S`` seconds of
  strobe in any ``WINDOW_S`` window. Past that, strobes are held off until the window
  clears, and the show keeps running without them.
- The manual strobe button lets go by itself after ``MANUAL_MAX_S`` seconds, so a stuck
  button or a forgotten phone can't leave the room strobing.
"""

from __future__ import annotations

import math
from collections import deque
from typing import Deque, Tuple

MAX_FLASH_HZ = 10.0
MANUAL_MAX_S = 10.0
WINDOW_S = 120.0
BUDGET_S = 40.0


def max_per_beat(bpm: float, wanted: float) -> float:
    """Flashes per beat, lowered so the flash rate stays at or under MAX_FLASH_HZ.
    Keeps whole-number subdivisions so flashes still land on the beat grid."""
    if bpm <= 0:
        return wanted
    limit = MAX_FLASH_HZ * 60.0 / bpm
    if wanted <= limit:
        return wanted
    return max(1.0, float(math.floor(limit)))


class StrobeGuard:
    def __init__(self, window_s: float = WINDOW_S, budget_s: float = BUDGET_S,
                 manual_max_s: float = MANUAL_MAX_S) -> None:
        self.window_s = window_s
        self.budget_s = budget_s
        self.manual_max_s = manual_max_s
        self._spans: Deque[Tuple[float, float]] = deque()   # (start, end) of strobe time
        self._last: float = 0.0
        self.resting = False          # True while strobes are held off
        self.manual_since: float = 0.0

    def used(self, now: float) -> float:
        cutoff = now - self.window_s
        while self._spans and self._spans[0][1] < cutoff:
            self._spans.popleft()
        return sum(min(e, now) - max(s, cutoff) for s, e in self._spans if e > cutoff)

    def tick(self, now: float, strobing: bool) -> bool:
        """Record this frame. Returns whether strobing is allowed right now."""
        dt = min(0.25, max(0.0, now - self._last)) if self._last else 0.0
        self._last = now
        if strobing and not self.resting and dt > 0:
            if self._spans and abs(self._spans[-1][1] - (now - dt)) < 1e-6:
                s, _ = self._spans[-1]
                self._spans[-1] = (s, now)
            else:
                self._spans.append((now - dt, now))
        used = self.used(now)
        if self.resting:
            # Come back once there is a decent chunk of budget again, not on the edge.
            if used <= self.budget_s * 0.5:
                self.resting = False
        elif used >= self.budget_s:
            self.resting = True
        return not self.resting

    def manual_expired(self, now: float, on: bool) -> bool:
        """Call every frame with the manual strobe button state. True means switch it off."""
        if not on:
            self.manual_since = 0.0
            return False
        if not self.manual_since:
            self.manual_since = now
        return now - self.manual_since >= self.manual_max_s

    def describe(self, now: float) -> dict:
        return {"resting": self.resting, "used_s": round(self.used(now), 1), "budget_s": self.budget_s,
                "window_s": self.window_s, "max_flash_hz": MAX_FLASH_HZ, "manual_max_s": self.manual_max_s}

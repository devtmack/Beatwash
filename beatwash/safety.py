# SPDX-License-Identifier: GPL-3.0-or-later
"""Guardrails for running with nobody at the desk.

- Flashes never go faster than ``MAX_FLASH_HZ``, whatever the tempo or effect asks for.
- Strobing (effects or the manual button) gets a budget: at most ``BUDGET_S`` seconds of
  strobe in any ``WINDOW_S`` window. Past that, strobes are held off until the window
  clears, and the show keeps running without them.
- The manual strobe button lets go by itself after ``MANUAL_MAX_S`` seconds, so a stuck
  button or a forgotten phone can't leave the room strobing.
- Fog only runs when someone has armed it this session (arming is never saved, so a
  restart comes back disarmed). It comes in bursts of at most ``FOG_MAX_BURST_S``, with
  ``FOG_COOLDOWN_S`` between automatic bursts and ``FOG_HOUR_CAP_S`` of fog in any hour, so
  a stuck show can't fill the room or set off a smoke detector.
- Lasers only run after someone arms them and confirms they are mounted above head
  height. Arming is never saved and lapses after ``LASER_ARM_MAX_S``. Even armed, a
  laser is only switched into its own sound-active show during drops (see laser.py).
"""

from __future__ import annotations

import math
from collections import deque
from typing import Deque, Optional, Tuple

MAX_FLASH_HZ = 10.0
MANUAL_MAX_S = 10.0
WINDOW_S = 120.0
BUDGET_S = 40.0

FOG_BURST_S = 4.0
FOG_MAX_BURST_S = 10.0
FOG_COOLDOWN_S = 90.0
FOG_HOUR_CAP_S = 120.0
FOG_LEVEL = 0.8

LASER_ARM_MAX_S = 6 * 3600.0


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


class FogGuard:
    """Decides when the fog pump runs. ``request`` asks for a burst; ``level`` is what the
    fog channel should be right now (0 unless armed and inside a burst)."""

    def __init__(self, burst_s: float = FOG_BURST_S, cooldown_s: float = FOG_COOLDOWN_S,
                 hour_cap_s: float = FOG_HOUR_CAP_S, fog_level: float = FOG_LEVEL) -> None:
        self.burst_s = burst_s
        self.cooldown_s = cooldown_s
        self.hour_cap_s = hour_cap_s
        self.fog_level = fog_level
        self.armed = False
        self._bursts: Deque[Tuple[float, float]] = deque()   # (start, planned end)
        self.last_refused = ""

    def arm(self, on: bool, now: float) -> None:
        self.armed = bool(on)
        if not on:
            self.stop(now)

    def stop(self, now: float) -> None:
        if self._bursts and self._bursts[-1][1] > now:
            s, _ = self._bursts[-1]
            self._bursts[-1] = (s, max(s, now))

    def used(self, now: float) -> float:
        cutoff = now - 3600.0
        while self._bursts and self._bursts[0][1] < cutoff:
            self._bursts.popleft()
        return sum(min(e, now) - max(s, cutoff) for s, e in self._bursts if e > cutoff)

    def active(self, now: float) -> bool:
        return bool(self.armed and self._bursts and self._bursts[-1][0] <= now < self._bursts[-1][1])

    def request(self, now: float, seconds: Optional[float] = None, manual: bool = False) -> bool:
        """Start a burst if the limits allow. Automatic bursts respect the cooldown; a manual
        one (someone pressed the button) skips it but still counts toward the hourly cap."""
        seconds = min(FOG_MAX_BURST_S, max(0.5, seconds or self.burst_s))
        if not self.armed:
            self.last_refused = "not armed"
            return False
        if self.active(now):
            return False
        if not manual and self._bursts and now - self._bursts[-1][1] < self.cooldown_s:
            self.last_refused = "cooling down"
            return False
        left = self.hour_cap_s - self.used(now)
        if left < 0.5:
            self.last_refused = "hourly limit reached"
            return False
        self._bursts.append((now, now + min(seconds, left)))
        self.last_refused = ""
        return True

    def level(self, now: float) -> float:
        return self.fog_level if self.active(now) else 0.0

    def describe(self, now: float) -> dict:
        cool = 0.0
        if self._bursts and not self.active(now):
            cool = max(0.0, self.cooldown_s - (now - self._bursts[-1][1]))
        return {"armed": self.armed, "on": self.active(now), "used_s": round(self.used(now), 1),
                "hour_cap_s": self.hour_cap_s, "cooldown_s": round(cool, 1), "burst_s": self.burst_s,
                "refused": self.last_refused}


class LaserGuard:
    def __init__(self, max_s: float = LASER_ARM_MAX_S) -> None:
        self.max_s = max_s
        self.armed_at: Optional[float] = None

    def arm(self, on: bool, now: float) -> None:
        self.armed_at = now if on else None

    def armed(self, now: float) -> bool:
        if self.armed_at is not None and now - self.armed_at >= self.max_s:
            self.armed_at = None
        return self.armed_at is not None

    def describe(self, now: float) -> dict:
        armed = self.armed(now)
        left = round(self.max_s - (now - self.armed_at)) if armed and self.armed_at is not None else 0
        return {"armed": armed, "left_s": left,
                "max_s": self.max_s}

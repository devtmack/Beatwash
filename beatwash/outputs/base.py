from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict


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
        if len(self._times) < 2:
            return 0.0
        span = self._times[-1] - self._times[0]
        return (len(self._times) - 1) / span if span > 0 else 0.0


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

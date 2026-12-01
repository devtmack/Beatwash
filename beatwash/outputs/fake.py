# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

from typing import Dict

from .base import Output


class FakeOutput(Output):
    """Keeps the last frame per universe. Used for simulation and tests."""

    kind = "simulated"

    def __init__(self) -> None:
        super().__init__()
        self.last: Dict[int, bytes] = {}

    def send(self, frames: Dict[int, bytes]) -> None:
        self.last = {u: bytes(f) for u, f in frames.items()}
        self.stats.mark()

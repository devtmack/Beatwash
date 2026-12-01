# SPDX-License-Identifier: GPL-3.0-or-later
"""The iPad console's link to the engine: one WebSocket per tablet, intents in, state out.

How it works, and why:

- The laptop renders every DMX frame itself. A tablet only sends intents ("look Acid",
  "PARs at 60 %", "flash held"), so a Wi-Fi hiccup can never freeze or garble the lights;
  at worst a touch arrives late.
- State is pushed to every connected tablet 20 times a second, so two iPads (or an iPad
  and the laptop page) always show the same latched keys. Last touch wins, as on a
  multi-user lighting desk.
- Momentary keys (flash, strobe, group flash) are holds owned by the tablet that pressed
  them. If that tablet disconnects, or goes silent for HOLD_TIMEOUT_S (a socket a dead
  Wi-Fi link hasn't closed yet), its holds are let go. A dropped iPad can't leave the room
  strobing.
- Tablets ping once a second; the round trip is shown on the console so the performer
  can see the link is healthy (like the latency bar on pro desk remotes).
"""

from __future__ import annotations

import itertools
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional, Set

HOLD_TIMEOUT_S = 2.5
HOLD_KEYS = ("flash", "strobe")       # plus "group:<name>"
# Colour override keys, in the order a desk's colour palette would show them.
COLOURS = [
    {"name": "Red", "hex": "#ff0000"}, {"name": "Orange", "hex": "#ff5a00"},
    {"name": "Amber", "hex": "#ffa000"}, {"name": "Yellow", "hex": "#ffe600"},
    {"name": "Green", "hex": "#00ff30"}, {"name": "Cyan", "hex": "#00e5ff"},
    {"name": "Blue", "hex": "#0030ff"}, {"name": "Violet", "hex": "#7a00ff"},
    {"name": "Magenta", "hex": "#ff00c8"}, {"name": "Pink", "hex": "#ff5a8c"},
    {"name": "White", "hex": "#ffffff"},
]


@dataclass
class Client:
    id: int
    name: str
    last_seen: float
    holds: Set[str] = field(default_factory=set)
    rtt_ms: Optional[float] = None


class ConsoleHub:
    def __init__(self, engine=None) -> None:
        self.engine = engine
        self.clients: Dict[int, Client] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ clients
    def join(self, name: str = "", now: Optional[float] = None) -> Client:
        now = time.monotonic() if now is None else now
        with self._lock:
            c = Client(next(self._ids), name or "Tablet", now)
            self.clients[c.id] = c
            return c

    def leave(self, cid: int) -> None:
        with self._lock:
            c = self.clients.pop(cid, None)
            if c and c.holds:
                self._apply(set(c.holds))

    def seen(self, cid: int, now: Optional[float] = None) -> None:
        c = self.clients.get(cid)
        if c:
            c.last_seen = time.monotonic() if now is None else now

    def sweep(self, now: Optional[float] = None) -> None:
        """Let go of holds from tablets that have gone quiet."""
        now = time.monotonic() if now is None else now
        with self._lock:
            for c in self.clients.values():
                if c.holds and now - c.last_seen > HOLD_TIMEOUT_S:
                    keys, c.holds = set(c.holds), set()
                    self._apply(keys)

    # ------------------------------------------------------------------ holds
    def hold(self, cid: int, key: str, on: bool) -> None:
        if key not in HOLD_KEYS and not key.startswith("group:"):
            raise ValueError(f"Unknown key to hold: {key!r}")
        with self._lock:
            c = self.clients.get(cid)
            if c is None:
                return
            (c.holds.add if on else c.holds.discard)(key)
            self._apply({key})

    def held(self, key: str) -> bool:
        return any(key in c.holds for c in self.clients.values())

    def _apply(self, keys: Set[str]) -> None:
        """Push the union of every tablet's holds into the engine, for the keys that changed.
        A key is on while any tablet holds it; it goes off when the last one lets go."""
        st = self.engine.settings if self.engine is not None else None
        if st is None:
            return
        for key in keys:
            on = self.held(key)
            if key in HOLD_KEYS:
                setattr(st, key, on)
            else:
                g = key[len("group:"):]
                groups = [x for x in st.flash_groups if x != g]
                st.flash_groups = groups + [g] if on else groups

    # ------------------------------------------------------------------ state
    def describe(self, cid: Optional[int] = None) -> dict:
        return {"count": len(self.clients), "you": cid,
                "holds": sorted(self.clients[cid].holds) if cid in self.clients else []}

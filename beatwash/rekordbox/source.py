# SPDX-License-Identifier: GPL-3.0-or-later
"""rekordbox desktop as a Beatwash music source (key ``"rekordbox"`` in the engine's
music sources). Off until the user turns it on; the choice is saved in
``<data dir>/rekordbox.json``."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Optional

from ..engine.music import MusicSource, MusicState
from ..xdj.decks import DeckFollower, deck_to_music
from .reader import NOTICE, RekordboxReader

log = logging.getLogger("beatwash.rekordbox")

STATUS_TEXT = {
    "off": "Off. Turn on in settings to follow rekordbox on this computer.",
    "waiting_for_rekordbox": "Waiting for rekordbox to start",
    "learning": "Learning this rekordbox version",
    "reading": "Reading rekordbox",
    "stopped": "Stopped",
}


class RekordboxMusic(MusicSource):
    name = "rekordbox"

    def __init__(self, data_dir: Path, reader: Optional[RekordboxReader] = None):
        self.config_path = Path(data_dir) / "rekordbox.json"
        self.reader = reader or RekordboxReader(data_dir, enabled=self._load_enabled())
        self.follower = DeckFollower()
        self._lock = threading.Lock()
        self._started = False

    # ------------------------------------------------------------------ settings
    def _load_enabled(self) -> bool:
        try:
            return bool(json.loads(self.config_path.read_text(encoding="utf-8")).get("enabled"))
        except (OSError, ValueError, AttributeError):
            return False

    def set_enabled(self, on: bool) -> None:
        self.reader.set_enabled(on)
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            self.config_path.write_text(json.dumps({"enabled": bool(on)}), encoding="utf-8")
        except OSError as e:
            log.warning("could not save the rekordbox setting: %s", e)
        if on and self._started:
            self.reader.start()

    # ------------------------------------------------------------------ MusicSource
    def start(self) -> None:
        self._started = True
        self.reader.start()

    def stop(self) -> None:
        self._started = False
        self.reader.stop()

    @property
    def connected(self) -> bool:
        return self.reader.state == "reading"

    def status_text(self) -> str:
        st = self.reader.status()
        text = STATUS_TEXT.get(st["state"], st["state"])
        if st["state"] in ("waiting_for_rekordbox", "off", "stopped"):
            return text
        bits = [f"rekordbox {st['version']}" if st["version"] else "rekordbox"]
        if st["state"] == "learning":
            bits.append(f"learning: {st['detail']}" if st["detail"] else "learning this version")
        else:
            o = st["offsets"] or {}
            bits.append("checked" if o.get("confirmed") else "checking")
            m = self.reader.master_reading()
            if m and m.loaded:
                bits.append(f"master deck {m.deck}")
        return ", ".join(bits)

    def describe(self) -> dict:
        return {"name": self.name, "status": self.status_text(), "connected": self.connected,
                "enabled": self.reader.enabled, "reader": self.reader.status(),
                "decks": [r.to_dict() for r in self.reader.readings()], "notice": NOTICE}

    def state(self, now: Optional[float] = None) -> MusicState:
        if not self.connected:
            return MusicState(source=self.name)
        with self._lock:
            decks = self.reader.xdj_decks()
            return deck_to_music(self.follower.pick(decks), source=self.name)

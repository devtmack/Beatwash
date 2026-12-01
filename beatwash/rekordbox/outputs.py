# SPDX-License-Identifier: GPL-3.0-or-later
"""Send what the reader sees to other apps: OSC (rkbx_link's message layout, so tools
built for rkbx_link work unchanged) and Ableton Link (tempo and beat phase).

OSC is encoded here with the standard library. Ableton Link needs the optional ``aalink``
package (GPL-3.0, like Beatwash); without it the Link output just reports that it's off.
"""

from __future__ import annotations

import logging
import socket
import struct
from typing import Dict, List, Optional, Sequence

from .reader import DeckReading, RekordboxReader

log = logging.getLogger("beatwash.rekordbox")

PHRASE_NAMES = {"intro": "Intro", "groove": "Verse 1", "build": "Up 1", "drop": "Chorus",
                "break": "Down", "outro": "Outro"}
PHRASE_INDEX = {"Intro": 1, "Verse 1": 2, "Up 1": 2, "Chorus": 3, "Down": 4, "Outro": 5}


# --------------------------------------------------------------------------- OSC encoding
def _pad(b: bytes) -> bytes:
    return b + b"\x00" * (4 - len(b) % 4)


def osc_message(address: str, *args) -> bytes:
    tags, payload = ",", b""
    for a in args:
        if isinstance(a, bool) or isinstance(a, int):
            tags += "i"
            payload += struct.pack(">i", int(a))
        elif isinstance(a, float):
            tags += "f"
            payload += struct.pack(">f", a)
        else:
            tags += "s"
            payload += _pad(str(a).encode("utf-8"))
    return _pad(address.encode("ascii")) + _pad(tags.encode("ascii")) + payload


def parse_osc(data: bytes):
    """(address, [args]) — for tests and for anyone checking the output."""
    def string(pos):
        end = data.index(b"\x00", pos)
        return data[pos:end].decode("utf-8"), (end // 4 + 1) * 4
    addr, pos = string(0)
    tags, pos = string(pos)
    args = []
    for t in tags[1:]:
        if t == "f":
            args.append(struct.unpack(">f", data[pos:pos + 4])[0]); pos += 4
        elif t == "i":
            args.append(struct.unpack(">i", data[pos:pos + 4])[0]); pos += 4
        elif t == "s":
            s, pos = string(pos)
            args.append(s)
    return addr, args


class OscOutput:
    """Messages per deck (``/0/...`` is deck 1, as in rkbx_link) and for the master deck:
    ``bpm/current``, ``bpm/original``, ``beat/subdiv/<d>`` (0..1 through each d-beat span),
    ``beat/trigger/<d>`` (1 on each d-beat boundary), ``time``, ``track/title|artist|album``
    and ``phrase/current|next|countin``."""

    def __init__(self, host: str = "127.0.0.1", port: int = 4460, subdivs: Sequence[float] = (1, 4),
                 triggers: Sequence[float] = (1,), per_deck: bool = True, phrase_as_number: bool = False):
        self.target = (host, int(port))
        self.subdivs, self.triggers = list(subdivs), list(triggers)
        self.per_deck = per_deck
        self.phrase_as_number = phrase_as_number
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._last: Dict[str, object] = {}
        self._last_beat: Dict[str, float] = {}
        self.sent = 0

    def close(self) -> None:
        self.sock.close()

    def _send(self, address: str, value, always: bool = False) -> None:
        if not always and self._last.get(address) == value:
            return
        self._last[address] = value
        try:
            self.sock.sendto(osc_message(address, value), self.target)
            self.sent += 1
        except OSError as e:          # a missing listener must never stop the reader
            log.debug("osc send failed: %s", e)

    def __call__(self, reader: RekordboxReader) -> None:
        self.update(reader.readings())

    def update(self, readings: List[DeckReading]) -> None:
        for r in readings:
            if self.per_deck:
                self._deck(f"/{r.deck - 1}", r)
            if r.master:
                self._deck("/master", r)

    def _deck(self, prefix: str, r: DeckReading) -> None:
        self._send(f"{prefix}/bpm/current", float(r.bpm))
        self._send(f"{prefix}/bpm/original", float(r.original_bpm))
        self._send(f"{prefix}/time", float(round(r.seconds, 3)))
        beat = r.bar_beat
        for d in self.subdivs:
            self._send(f"{prefix}/beat/subdiv/{_num(d)}", float((beat % d) / d))
        last = self._last_beat.get(prefix)
        for d in self.triggers:
            if last is not None and beat % d < last % d:
                self._send(f"{prefix}/beat/trigger/{_num(d)}", 1.0, always=True)
        self._last_beat[prefix] = beat
        self._send(f"{prefix}/track/title", r.title)
        self._send(f"{prefix}/track/artist", r.artist)
        self._send(f"{prefix}/track/album", r.album)
        cur, nxt = PHRASE_NAMES.get(r.phrase, ""), PHRASE_NAMES.get(r.next_phrase, "")
        if self.phrase_as_number:
            self._send(f"{prefix}/phrase/current", float(PHRASE_INDEX.get(cur, 0)))
            self._send(f"{prefix}/phrase/next", float(PHRASE_INDEX.get(nxt, 0)))
        else:
            self._send(f"{prefix}/phrase/current", cur)
            self._send(f"{prefix}/phrase/next", nxt)
        if r.beats_to_next is not None:
            self._send(f"{prefix}/phrase/countin", float(int(r.beats_to_next)))


def _num(d: float) -> str:
    return str(int(d)) if float(d).is_integer() else str(d)


class LinkOutput:
    """Ableton Link: follows the master deck's tempo and keeps the Link beat on its bar."""

    def __init__(self, quantum: float = 4.0):
        self.quantum = quantum
        self.link = None
        self.error = ""
        try:
            import aalink   # optional, GPL-3.0
            self._aalink = aalink
        except ImportError:
            self.error = "Ableton Link needs the aalink package (pip install aalink)"
            return
        try:
            import asyncio
            self._loop = asyncio.new_event_loop()
            self.link = aalink.Link(120.0, self._loop)
            self.link.enabled = True
        except Exception as e:      # pragma: no cover - depends on the platform's network
            self.error = f"Ableton Link failed to start: {e}"
            self.link = None

    @property
    def active(self) -> bool:
        return self.link is not None

    def __call__(self, reader: RekordboxReader) -> None:
        m = reader.master_reading()
        if m is None or self.link is None or not m.bpm:
            return
        try:
            if abs(self.link.tempo - m.bpm) > 0.005:
                self.link.tempo = float(m.bpm)
            if m.playing:
                phase = self.link.phase % self.quantum if hasattr(self.link, "phase") else None
                if phase is not None and abs(((m.bar_beat - phase + 2) % 4) - 2) > 0.1:
                    self.link.request_beat_at_time(m.bar_beat, self.link.time(), self.quantum)
        except Exception as e:      # pragma: no cover
            log.debug("link update failed: %s", e)

# SPDX-License-Identifier: GPL-3.0-or-later
"""sACN data packets for zero-start-code DMX512."""

from __future__ import annotations

import struct
import uuid

from .datagram import DatagramOutput, ZERO

SACN_PORT = 5568
ACN_ID = b"ASC-E1.17\x00\x00\x00"
STREAM_TERMINATED = 0x40


def multicast_host(universe: int) -> str:
    if not 1 <= universe <= 63999:
        raise ValueError("sACN universe must be in 1–63999")
    return f"239.255.{universe >> 8}.{universe & 255}"


def sacn_packet(universe: int, data: bytes, cid: uuid.UUID, source_name: str = "Beatwash",
                priority: int = 100, sequence: int = 0, terminated: bool = False) -> bytes:
    if not 1 <= universe <= 63999 or not 0 <= priority <= 200 or len(data) > 512:
        raise ValueError("Invalid sACN universe, priority, or slot count")
    name = source_name.encode("utf-8")[:63].decode("utf-8", "ignore").encode("utf-8")
    if b"\x00" in name:
        raise ValueError("sACN source name cannot contain a null byte")
    slots = b"\x00" + data
    dmp = struct.pack(">HBBHHH", 0x7000 | (10 + len(slots)), 2, 0xa1, 0, 1, len(slots)) + slots
    options = STREAM_TERMINATED if terminated else 0
    frame = struct.pack(">HI64sBHBBH", 0x7000 | (77 + len(dmp)), 2, name, priority, 0,
                        sequence & 255, options, universe) + dmp
    return struct.pack(">HH12sHI16s", 16, 0, ACN_ID, 0x7000 | (22 + len(frame)), 4, cid.bytes) + frame


class SacnOutput(DatagramOutput):
    kind = "sacn"

    def __init__(self, universe: int, target: int, host: str = "", priority: int = 100,
                 source_name: str = "Beatwash", cid: uuid.UUID | None = None, **kwargs):
        super().__init__(host or multicast_host(target), SACN_PORT, **kwargs)
        self.universe, self.target = universe, target
        self.priority, self.source_name = priority, source_name
        self.cid = cid or uuid.uuid4()
        self._sequence = 0
        self._last = None
        self._repeats = 0
        self._last_send = 0.0

    def packets(self, frames, now):
        data = frames.get(self.universe, ZERO)
        if data != self._last:
            self._last = data
            self._repeats = 0
        if self._repeats < 3 or now - self._last_send >= 0.8:
            self._repeats += 1
            self._last_send = now
            yield self._packet(data)

    def _packet(self, data, terminated=False):
        payload = sacn_packet(self.target, data, self.cid, self.source_name, self.priority,
                              self._sequence, terminated)
        self._sequence = (self._sequence + 1) % 256
        return self.target, payload, self.host

    def final_packets(self):
        for _ in range(3):
            yield self._packet(ZERO, terminated=True)

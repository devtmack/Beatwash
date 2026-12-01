"""Art-Net output, for network DMX nodes and for free visualizers on the same laptop."""

from __future__ import annotations

import socket
from typing import Dict

from .base import Output

ARTNET_PORT = 6454


def artdmx_packet(universe_index: int, data: bytes, sequence: int = 0) -> bytes:
    """ArtDmx packet. ``universe_index`` is Art-Net's 0-based port address."""
    length = len(data) + (len(data) % 2)   # must be even
    return (b"Art-Net\x00" + (0x5000).to_bytes(2, "little") + (14).to_bytes(2, "big")
            + bytes([sequence & 0xFF, 0])
            + universe_index.to_bytes(2, "little")
            + length.to_bytes(2, "big") + bytes(data).ljust(length, b"\x00"))


class ArtNetOutput(Output):
    kind = "art-net"

    def __init__(self, host: str = "127.0.0.1", universe_offset: int = -1) -> None:
        """Beatwash universe 1 goes to Art-Net universe 0 by default."""
        super().__init__()
        self.host = host
        self.universe_offset = universe_offset
        self._seq = 0
        self._sock = None

    def start(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

    def stop(self) -> None:
        if self._sock:
            self._sock.close()
        self._sock = None

    def send(self, frames: Dict[int, bytes]) -> None:
        if not self._sock:
            self.start()
        self._seq = self._seq % 255 + 1
        for u, data in frames.items():
            try:
                self._sock.sendto(artdmx_packet(u + self.universe_offset, data, self._seq),
                                  (self.host, ARTNET_PORT))
            except OSError as e:
                self.stats.errors += 1
                self.stats.last_error = str(e)
                return
        self.stats.mark()

    def describe(self) -> dict:
        d = super().describe()
        d["host"] = self.host
        return d

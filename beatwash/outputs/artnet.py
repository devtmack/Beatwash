# SPDX-License-Identifier: GPL-3.0-or-later
"""Art-Net 4 ArtDmx and ArtPoll. Art-Net™ Designed by and Copyright Artistic Licence."""

from __future__ import annotations

import ipaddress
import socket
import struct
import threading
import time

from .datagram import DatagramOutput, ZERO

ARTNET_PORT = 6454
ARTNET_ID = b"Art-Net\x00"
POLL = ARTNET_ID + struct.pack("<H", 0x2000) + struct.pack(">HBBHH", 14, 0, 0, 0, 0)


def artdmx_packet(universe_index: int, data: bytes, sequence: int = 0) -> bytes:
    """Encode one Art-Net Port-Address (0–32767). The payload omits the start code."""
    if not 0 <= universe_index <= 32767 or len(data) > 512:
        raise ValueError("Art-Net requires a Port-Address in 0–32767 and up to 512 slots")
    length = max(2, len(data) + len(data) % 2)
    return (ARTNET_ID + struct.pack("<H", 0x5000) + struct.pack(">HBB", 14, sequence & 0xff, 0)
            + struct.pack("<H", universe_index) + struct.pack(">H", length) + data.ljust(length, b"\x00"))


def artpoll_reply(packet: bytes, host: str) -> dict | None:
    if len(packet) < 194 or packet[:10] != ARTNET_ID + b"\x00\x21":
        return None
    high = ((packet[18] & 127) << 8) | ((packet[19] & 15) << 4)
    ports = min(4, int.from_bytes(packet[172:174], "big"))
    addresses = {high | (packet[offset + i] & 15)
                 for i, kind in enumerate(packet[174:174 + ports])
                 for mask, offset in ((0x80, 190), (0x40, 186)) if kind & mask}
    short = packet[26:44].split(b"\x00")[0].decode("utf-8", "replace").strip()
    long = packet[44:108].split(b"\x00")[0].decode("utf-8", "replace").strip()
    return {"host": host, "name": long or short or host, "universes": sorted(addresses),
            "bind_index": packet[211] if len(packet) > 211 else 0}


def broadcast_addresses() -> set[str]:
    import psutil

    addresses = set()
    for entries in psutil.net_if_addrs().values():
        for addr in entries:
            if addr.family == socket.AF_INET and addr.netmask:
                interface = ipaddress.IPv4Interface(f"{addr.address}/{addr.netmask}")
                if not interface.ip.is_loopback and interface.network.prefixlen < 31:
                    addresses.add(str(interface.network.broadcast_address))
    return addresses


class ArtNetDiscovery:
    """Discover on demand, and periodically while a configured Art-Net route is active."""

    def __init__(self):
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._poll_until = 0.0
        self.active = False
        self.error = ""
        self._nodes = {}

    def request(self):
        self._poll_until = time.monotonic() + 3

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="artpoll", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(1)

    def nodes(self):
        now = time.monotonic()
        with self._lock:
            self._nodes = {k: (t, node) for k, (t, node) in self._nodes.items() if now - t < 12}
            by_host = {}
            for _, node in self._nodes.values():
                item = by_host.setdefault(node["host"], {**node, "universes": set()})
                item["universes"].update(node["universes"])
            return [{"host": node["host"], "name": node["name"], "universes": sorted(node["universes"])}
                    for node in sorted(by_host.values(), key=lambda node: node["host"])]

    def _run(self):
        next_poll = 0.0
        while not self._stop.is_set():
            if not self.active and time.monotonic() >= self._poll_until:
                self._stop.wait(0.1)
                next_poll = 0.0
                continue
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    sock.bind(("", ARTNET_PORT))
                    sock.settimeout(0.15)
                    while not self._stop.is_set() and (self.active or time.monotonic() < self._poll_until):
                        now = time.monotonic()
                        if now >= next_poll:
                            for address in broadcast_addresses():
                                sock.sendto(POLL, (address, ARTNET_PORT))
                            self.error = ""
                            next_poll = now + 2.75
                        try:
                            data, (host, _) = sock.recvfrom(1024)
                        except socket.timeout:
                            continue
                        node = artpoll_reply(data, host)
                        if node:
                            with self._lock:
                                self._nodes[(host, node["bind_index"])] = (now, node)
            except OSError as exc:
                self.error = str(exc)
                self._stop.wait(0.5)


class ArtNetOutput(DatagramOutput):
    kind = "art-net"

    def __init__(self, host="127.0.0.1", universe_offset=-1, *, universe=None, port_address=None, **kwargs):
        super().__init__(host, ARTNET_PORT, **kwargs)
        self.universe_offset = universe_offset
        self.universe = universe
        self.port_address = port_address
        self._sequences = {}

    def packets(self, frames, now):
        if self.universe is None:
            active = {u + self.universe_offset: data for u, data in frames.items()
                      if 0 <= u + self.universe_offset <= 32767}
            for target in self._sent - active.keys():
                yield self._packet(target, ZERO)
                self._sent.discard(target)
        else:
            active = {self.port_address: frames.get(self.universe, ZERO)}
        for target, data in active.items():
            yield self._packet(target, data)

    def _packet(self, target, data):
        sequence = self._sequences.get(target, 0) % 255 + 1
        self._sequences[target] = sequence
        return target, artdmx_packet(target, data, sequence), self.host

    def final_packets(self):
        targets = self._sent if self.universe is None else {self.port_address}
        for target in tuple(targets):
            yield self._packet(target, ZERO)

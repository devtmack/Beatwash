# SPDX-License-Identifier: GPL-3.0-or-later
"""Latest-frame transport for network DMX. Socket I/O stays off the show thread."""

import socket
import threading
import time

from .base import Output, windows_fine_timer

ZERO = bytes(512)


class DatagramOutput(Output):
    def __init__(self, host, port, rate_hz=40.0, socket_factory=socket.socket):
        super().__init__()
        self.host, self.port = host, port
        self.period = 1.0 / rate_hz
        self._socket_factory = socket_factory
        self._latest = (0.0, {})
        self._stop = threading.Event()
        self._thread = None
        self._sent = set()

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=self.kind, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(1)

    def send(self, frames):
        self._latest = (time.monotonic(), frames)  # Published frames are immutable.

    def describe(self):
        return {**super().describe(), "host": self.host}

    def _send_packets(self, sock, packets):
        for key, payload, host in packets:
            try:
                sock.sendto(payload, (host, self.port))
                self._sent.add(key)
                self.stats.mark()
                self.stats.last_error = ""
            except OSError as exc:
                self.stats.errors += 1
                self.stats.last_error = str(exc)

    def _run(self):
        windows_fine_timer(True)
        try:
            while not self._stop.is_set():
                try:
                    with self._socket_factory(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                        sock.settimeout(0.05)
                        self._stream(sock)
                except OSError as exc:
                    self.stats.errors += 1
                    self.stats.last_error = str(exc)
                    self._stop.wait(1)
        finally:
            windows_fine_timer(False)

    def _stream(self, sock):
        deadline = time.perf_counter()
        try:
            while not self._stop.is_set():
                started = time.monotonic()
                received, frames = self._latest
                if started - received > 0.5:
                    frames = dict.fromkeys(frames, ZERO)  # A stalled show must not leave stale output on air.
                self._send_packets(sock, self.packets(frames, started))
                deadline += self.period
                remaining = deadline - time.perf_counter()
                if remaining < -self.period:
                    deadline -= remaining
                self._stop.wait(max(0, remaining))
        finally:
            self._send_packets(sock, self.final_packets())

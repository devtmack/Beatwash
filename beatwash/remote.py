# SPDX-License-Identifier: GPL-3.0-or-later
"""Tablets and phones: letting other devices on the network run the control page.

The server always listens on the network, but answers only this laptop until someone
turns on "Allow tablets and phones" (saved). Then any device on the same Wi-Fi (a travel
router at a gig) can open the page, either by the laptop's address, by scanning the QR
code, or as http://beatwash.local:8765 where the device supports mDNS (iPads do).
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import threading
from pathlib import Path
from typing import Dict, List, Optional

log = logging.getLogger(__name__)

HOSTNAME = "beatwash"


def is_local(host: Optional[str]) -> bool:
    if not host:
        return False
    if host in ("localhost", "testclient"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def lan_addresses() -> List[Dict[str, str]]:
    """IPv4 addresses other devices could reach, private ones first."""
    out = []
    try:
        import psutil
        for iface, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                if a.family != socket.AF_INET:
                    continue
                ip = ipaddress.ip_address(a.address)
                if ip.is_loopback or ip.is_link_local:
                    continue
                out.append({"ip": a.address, "iface": iface, "private": ip.is_private})
    except Exception as e:                      # never let this break the page
        log.warning("Couldn't list network addresses: %s", e)
    out.sort(key=lambda a: (not a["private"], "virtual" in a["iface"].lower() or "vethernet" in a["iface"].lower(), a["ip"]))
    return out


def qr_svg(text: str) -> str:
    try:
        import segno
        return segno.make(text, error="m").svg_inline(scale=5, border=2, dark="#111", light="#fff")
    except Exception as e:
        log.warning("Couldn't draw a QR code: %s", e)
        return ""


class Announcer:
    """Answers mDNS for beatwash.local while tablets are allowed."""

    def __init__(self, port: int) -> None:
        self.port = port
        self._zc = None
        self._info = None
        self._lock = threading.Lock()

    def start(self, ips: List[str]) -> bool:
        with self._lock:
            if self._zc is not None or not ips:
                return self._zc is not None
            try:
                from zeroconf import ServiceInfo, Zeroconf
                info = ServiceInfo("_http._tcp.local.", "Beatwash._http._tcp.local.",
                                   addresses=[socket.inet_aton(ip) for ip in ips], port=self.port,
                                   properties={"path": "/"}, server=f"{HOSTNAME}.local.")
                zc = Zeroconf()
                zc.register_service(info, allow_name_change=True)
                self._zc, self._info = zc, info
                return True
            except Exception as e:
                log.warning("mDNS (beatwash.local) unavailable: %s", e)
                return False

    def stop(self) -> None:
        with self._lock:
            zc, info, self._zc, self._info = self._zc, self._info, None, None
        if zc is not None:
            try:
                zc.unregister_service(info)
                zc.close()
            except Exception:
                pass

    @property
    def running(self) -> bool:
        return self._zc is not None


class RemoteAccess:
    def __init__(self, path: Optional[Path] = None, port: int = 8765, listening_on_network: bool = True,
                 announce: bool = True) -> None:
        self.path = path
        self.port = port
        self.listening_on_network = listening_on_network
        self.allowed = False
        if path and path.exists():
            try:
                self.allowed = bool(json.loads(path.read_text(encoding="utf-8")).get("allowed"))
            except Exception:
                pass
        self.announcer = Announcer(port) if announce else None
        if self.allowed:
            self._announce()

    def permits(self, host: Optional[str]) -> bool:
        return is_local(host) or self.allowed

    def set_allowed(self, on: bool) -> None:
        self.allowed = bool(on)
        if self.path:
            try:
                self.path.write_text(json.dumps({"allowed": self.allowed}), encoding="utf-8")
            except OSError as e:
                log.warning("Couldn't save tablet access: %s", e)
        if self.allowed:
            self._announce()
        elif self.announcer:
            self.announcer.stop()

    def _announce(self) -> None:
        if self.announcer and self.listening_on_network:
            ips = [a["ip"] for a in lan_addresses() if a["private"]]
            threading.Thread(target=self.announcer.start, args=(ips,), name="mdns", daemon=True).start()

    def describe(self, with_qr: bool = True) -> dict:
        addrs = lan_addresses() if self.listening_on_network else []
        urls = [{"url": f"http://{a['ip']}:{self.port}/console", "iface": a["iface"]} for a in addrs if a["private"]]
        d = {"allowed": self.allowed, "network": self.listening_on_network, "urls": urls,
             "local_name": f"http://{HOSTNAME}.local:{self.port}/console" if self.announcer and self.announcer.running else "",
             "qr": ""}
        if with_qr and urls:
            d["qr"] = qr_svg(urls[0]["url"])
        return d

    def stop(self) -> None:
        if self.announcer:
            self.announcer.stop()

# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate, persist and apply per-universe output routes."""

from __future__ import annotations

import ipaddress
import re
import threading
import uuid
from dataclasses import asdict, dataclass

from .artnet import ArtNetDiscovery, ArtNetOutput
from .base import Output
from .opendmx import OpenDmxOutput
from .sacn import SacnOutput, multicast_host


@dataclass(frozen=True)
class Route:
    kind: str
    universe: int
    target: int | None = None
    host: str = ""
    port: str = ""
    priority: int = 100
    source_name: str = "Beatwash"

    def to_dict(self):
        fields = {"usb-dmx": ("port",), "art-net": ("target", "host"),
                  "sacn": ("target", "host", "priority", "source_name")}
        keys = ("kind", "universe", *fields[self.kind])
        return {k: v for k, v in asdict(self).items() if k in keys}


def _number(value, label, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} must be a whole number from {low} to {high}")
    return value


def _host(value, optional=False):
    if optional and value == "":
        return ""
    if not isinstance(value, str):
        raise ValueError("Enter an IPv4 address for the node")
    try:
        ip = ipaddress.IPv4Address(value.strip())
    except ValueError as exc:
        raise ValueError("Enter an IPv4 address for the node") from exc
    if ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        raise ValueError("Enter a unicast node address or leave sACN host blank for multicast")
    return str(ip)


def parse_routing(data: dict) -> tuple[Route, ...]:
    if not isinstance(data, dict) or not isinstance(data.get("routes"), list):
        raise ValueError("Routing must contain a list of routes")
    if len(data["routes"]) > 64:
        raise ValueError("A show supports up to 64 output routes")
    routes, endpoints = [], set()
    for item in data["routes"]:
        if not isinstance(item, dict):
            raise ValueError("Each output route must be an object")
        kind = item.get("kind")
        universe = _number(item.get("universe"), "Show universe", 1, 63999)
        if kind == "usb-dmx":
            port = item.get("port", "")
            if isinstance(port, str) and re.fullmatch(r"COM[1-9][0-9]*", port, re.I):
                port = port.upper()
            if not isinstance(port, str) or (port and not re.fullmatch(
                    r"COM[1-9][0-9]*|/dev/(?:tty[A-Za-z0-9._-]+|serial/by-id/[A-Za-z0-9._-]+)", port)):
                raise ValueError("Enter a COM port or a /dev serial device, or leave it blank for Auto")
            route = Route(kind, universe, port=port)
            endpoint: tuple = (kind,)   # Beatwash supports one wired USB cable per show.
        elif kind == "art-net":
            target = _number(item.get("target"), "Art-Net Port-Address", 0, 32767)
            route = Route(kind, universe, target=target, host=_host(item.get("host")))
            endpoint = (kind, route.host, target)
        elif kind == "sacn":
            target = _number(item.get("target"), "sACN universe", 1, 63999)
            priority = _number(item.get("priority", 100), "Priority", 0, 200)
            name = item.get("source_name", "Beatwash")
            if not isinstance(name, str) or not name.strip() or "\x00" in name or len(name.encode("utf-8")) > 63:
                raise ValueError("sACN source names must use 1–63 UTF-8 bytes")
            route = Route(kind, universe, target=target, host=_host(item.get("host", ""), optional=True),
                          priority=priority, source_name=name.strip())
            endpoint = (kind, route.host or multicast_host(target), target)
        else:
            raise ValueError("Choose USB DMX, Art-Net or sACN")
        if endpoint in endpoints:
            raise ValueError("A destination can only receive one show universe")
        endpoints.add(endpoint)
        routes.append(route)
    return tuple(routes)


class RoutingOutput(Output):
    """Swap physical routes without doing socket or serial work on the show thread."""

    kind = "routing"

    def __init__(self, data, *, sim=False, port=None, legacy_artnet=None):
        super().__init__()
        self.sim = sim
        self._usb_port = port
        self.defaults = () if sim else (Route("usb-dmx", 1, port=port or ""),)
        self.discovery = ArtNetDiscovery()
        self._legacy = ArtNetOutput(legacy_artnet) if legacy_artnet else None
        self._routes = {}
        self._configured = ()
        self._last_frames = {}
        self._lock = threading.Lock()
        self._edit = threading.Lock()
        self._running = False
        self._muted = False
        self._cid = uuid.uuid4()
        self.configure(data)

    def _make(self, route):
        if route.kind == "usb-dmx":
            return OpenDmxOutput(port=route.port or self._usb_port, universe=route.universe)
        if route.kind == "art-net":
            return ArtNetOutput(route.host, universe=route.universe, port_address=route.target)
        return SacnOutput(route.universe, route.target, route.host, route.priority, route.source_name, self._cid)

    def configure(self, data):
        configured = self.defaults if data is None else parse_routing(data)
        active = () if self.sim else configured
        with self._edit:
            with self._lock:
                removed = [out for route, out in self._routes.items() if route not in active]
                routes = {route: out for route, out in self._routes.items() if route in active}
                self._routes = routes
                self._configured = configured
            for out in removed:
                out.send({})
                if self._running:
                    out.stop()
            newcomers = {route: self._make(route) for route in active if route not in routes}
            with self._lock:
                self._routes = {**routes, **newcomers}
                for out in newcomers.values():
                    out.send(self._last_frames)
            if self._running:
                for out in newcomers.values():
                    out.start()
            self.discovery.active = any(route.kind == "art-net" for route in active)

    def start(self):
        with self._edit:
            self._running = True
            self.discovery.start()
            for out in self._routes.values():
                out.start()
            if self._legacy:
                self._legacy.start()

    def stop(self):
        with self._edit:
            self._running = False
            for out in self._routes.values():
                out.stop()
            if self._legacy:
                self._legacy.stop()
            self.discovery.stop()

    def send(self, frames):
        with self._lock:
            if self._muted:
                frames = {}
            self._last_frames = frames
            for out in self._routes.values():
                out.send(frames)
            if self._legacy:
                self._legacy.send(frames)

    def mute(self):
        with self._lock:
            self._muted = True
            self._last_frames = {}
            for out in self._routes.values():
                out.send({})
            if self._legacy:
                self._legacy.send({})

    def resume(self):
        with self._lock:
            self._muted = False

    def workers(self):
        """The running outputs behind the routes (the USB worker carries its frame timing)."""
        with self._lock:
            return list(self._routes.values())

    def describe(self):
        with self._lock:
            statuses = []
            for route in self._configured:
                out = self._routes.get(route)
                status = out.describe() if out else {"fps": 0, "frames": 0, "errors": 0, "last_error": ""}
                statuses.append({**status, **route.to_dict(), "active": bool(out)})
        return {"kind": self.kind, "routes": statuses,
                "legacy_artnet": self._legacy.describe() if self._legacy else None, "sim": self.sim}

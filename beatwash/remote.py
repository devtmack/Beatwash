# SPDX-License-Identifier: GPL-3.0-or-later
"""Tablets and phones: letting other devices on the network run the control page.

The server always listens on the network, but this laptop is the only device it trusts
until another one is paired. Pairing happens once per device: on the laptop, Live >
Tablets and phones > Pair a device shows a QR code and a 6-digit PIN for five minutes.
Scanning the code (or typing the PIN on http://<laptop>:8765/pair) gives the device a
long-lived token in a cookie, so it stays paired. Only the token's hash is saved.

Paired devices can run the show unless "Lock remote control" is on; then they can only
watch and hit Kill. A paired device can always Kill. Revoking a device cuts it off at
once, including any page it has open. The laptop itself never needs pairing.

While a device is paired or a pairing code is showing, the laptop also answers as
http://beatwash.local:8765 where the device supports mDNS (iPads do).
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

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
        self._zc: Any = None        # zeroconf.Zeroconf while announcing
        self._info: Any = None      # its ServiceInfo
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


TOKEN_COOKIE = "bw_device"
TOKEN_DAYS = 400                 # browsers cap cookie lifetimes at about 400 days
OFFER_SECONDS = 300              # a pairing code works for five minutes, once
PIN_TRIES = 5                    # wrong PINs before the code is thrown away
MAX_DEVICES = 32


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def device_name(user_agent: str) -> str:
    """A short, recognisable name for a device from its browser's user agent."""
    ua = user_agent or ""
    for key, name in (("iPad", "iPad"), ("iPhone", "iPhone"), ("Android", "Android"),
                      ("Macintosh", "Mac"), ("Windows", "Windows PC"), ("CrOS", "Chromebook"),
                      ("Linux", "Linux computer")):
        if key in ua:
            if name == "Mac" and "Mobile" in ua:      # iPadOS asks for desktop sites as a Mac
                return "iPad"
            return name
    return "Device"


class RemoteAccess:
    """Which devices other than this laptop may see and run the show."""

    def __init__(self, path: Optional[Path] = None, port: int = 8765, listening_on_network: bool = True,
                 announce: bool = True) -> None:
        self.path = path
        self.port = port
        self.listening_on_network = listening_on_network
        self.locked = False
        self.devices: List[Dict[str, Any]] = []       # {id, name, hash, paired}
        self.offer: Optional[Dict[str, Any]] = None   # {code, pin, until, tries}
        self._seen: Dict[str, float] = {}             # device id -> last request (not saved)
        self._lock = threading.Lock()
        if path and path.exists():
            try:
                d = json.loads(path.read_text(encoding="utf-8"))
                self.locked = bool(d.get("locked"))
                self.devices = [x for x in d.get("devices", [])
                                if isinstance(x, dict) and isinstance(x.get("hash"), str) and x.get("id")]
            except Exception as e:
                log.warning("Couldn't read paired devices: %s", e)
        self.announcer = Announcer(port) if announce else None
        self._update_announce()

    # ------------------------------------------------------------------ who's asking
    def device_for(self, token: Optional[str]) -> Optional[Dict[str, Any]]:
        if not token or len(token) > 200:
            return None
        h = _hash(token)
        for d in self.devices:
            if hmac.compare_digest(d["hash"], h):
                self._seen[d["id"]] = time.time()
                return d
        return None

    def permits(self, host: Optional[str], token: Optional[str] = None) -> bool:
        """May this client see the show at all?"""
        return is_local(host) or self.device_for(token) is not None

    def may_change(self, host: Optional[str], token: Optional[str] = None) -> bool:
        """May this client change anything other than hitting Kill?"""
        if is_local(host):
            return True
        return not self.locked and self.device_for(token) is not None

    # ------------------------------------------------------------------ pairing
    def start_pairing(self) -> Dict[str, Any]:
        with self._lock:
            self.offer = {"code": secrets.token_urlsafe(16), "pin": f"{secrets.randbelow(10**6):06d}",
                          "until": time.time() + OFFER_SECONDS, "tries": 0}
        self._update_announce()
        return self.offer

    def cancel_pairing(self) -> None:
        with self._lock:
            self.offer = None
        self._update_announce()

    def _live_offer(self) -> Optional[Dict[str, Any]]:
        if self.offer and time.time() > self.offer["until"]:
            self.offer = None
        return self.offer

    def pair(self, code: str = "", pin: str = "", name: str = "") -> Optional[str]:
        """Trade the one-time QR code or the PIN for a long-lived device token."""
        with self._lock:
            offer = self._live_offer()
            if offer is None:
                return None
            code, pin = str(code or "")[:64], "".join(ch for ch in str(pin or "") if ch.isdigit())[:6]
            ok = (bool(code) and hmac.compare_digest(code, offer["code"])) or \
                 (len(pin) == 6 and hmac.compare_digest(pin, offer["pin"]))
            if not ok:
                if pin:
                    offer["tries"] += 1
                    if offer["tries"] >= PIN_TRIES:
                        self.offer = None             # someone's guessing: make them start over
                return None
            self.offer = None                         # one device per code
            token = secrets.token_urlsafe(32)
            name = " ".join(str(name or "Device").split())[:40] or "Device"
            taken = {d["name"] for d in self.devices}
            base, n = name, 2
            while name in taken:
                name, n = f"{base} {n}", n + 1
            self.devices.append({"id": secrets.token_hex(4), "name": name, "hash": _hash(token),
                                 "paired": time.strftime("%Y-%m-%d %H:%M")})
            self.devices = self.devices[-MAX_DEVICES:]
            self._save()
        self._update_announce()
        return token

    def revoke(self, device_id: str) -> bool:
        with self._lock:
            before = len(self.devices)
            self.devices = [d for d in self.devices if d["id"] != device_id]
            self._seen.pop(device_id, None)
            changed = len(self.devices) != before
            if changed:
                self._save()
        self._update_announce()
        return changed

    def set_locked(self, on: bool) -> None:
        with self._lock:
            self.locked = bool(on)
            self._save()

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.write_text(json.dumps({"locked": self.locked, "devices": self.devices}, indent=1),
                                 encoding="utf-8")
        except OSError as e:
            log.warning("Couldn't save paired devices: %s", e)

    # ------------------------------------------------------------------ beatwash.local
    def _update_announce(self) -> None:
        if not self.announcer:
            return
        if self.devices or self.offer:
            if self.listening_on_network and not self.announcer.running:
                ips = [a["ip"] for a in lan_addresses() if a["private"]]
                threading.Thread(target=self.announcer.start, args=(ips,), name="mdns", daemon=True).start()
        else:
            self.announcer.stop()

    def describe(self, with_qr: bool = True, local: bool = True) -> dict:
        addrs = lan_addresses() if self.listening_on_network else []
        urls = [{"url": f"http://{a['ip']}:{self.port}/console", "iface": a["iface"]} for a in addrs if a["private"]]
        d: Dict[str, Any] = {
            "network": self.listening_on_network, "locked": self.locked, "urls": urls,
            "local_name": f"http://{HOSTNAME}.local:{self.port}/console" if self.announcer and self.announcer.running else "",
            "devices": [{"id": x["id"], "name": x["name"], "paired": x["paired"],
                         "seen": round(self._seen[x["id"]]) if x["id"] in self._seen else None}
                        for x in self.devices],
            "pairing": None}
        offer = self._live_offer()
        if local and offer and urls:
            link = f"http://{urls[0]['url'].split('/')[2]}/pair#{offer['code']}"
            d["pairing"] = {"pin": offer["pin"], "seconds": max(0, round(offer["until"] - time.time())),
                            "url": f"http://{urls[0]['url'].split('/')[2]}/pair",
                            "qr": qr_svg(link) if with_qr else ""}
        if not local:                    # a paired device sees only that it's paired
            d = {"locked": self.locked}
        return d

    def stop(self) -> None:
        if self.announcer:
            self.announcer.stop()

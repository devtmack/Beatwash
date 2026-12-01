# SPDX-License-Identifier: GPL-3.0-or-later
"""In-app updates: is there a newer Beatwash on GitHub Releases, and installing it.

On launch (unless switched off) Beatwash makes one HTTPS request to GitHub's "latest
release" API for this repository, sending nothing about the laptop or the show. If that
release is newer, Live shows "Beatwash X.Y available". On the Windows build one click
downloads the installer, checks it against the digest GitHub publishes, and runs it once
Beatwash has closed. It never closes a show by itself: while the lights are live it waits
for the DJ to confirm. Everywhere else (the macOS app, a source checkout) the notice links
to the download instead.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from . import __version__

REPO = "devtmack/Beatwash"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
MAX_INSTALLER = 400 * 1024 * 1024
log = logging.getLogger("beatwash.updater")


def parse_version(text: str) -> Optional[tuple]:
    m = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.(\d+))?", (text or "").strip())
    return tuple(int(x or 0) for x in m.groups()) if m else None


def lights_live(show) -> bool:
    """True while real lights are getting a show: a cable or network output is sending, and
    the show isn't killed, in Preview only, or idle. Closing then would drop the lights."""
    if show is None or show.killed or show.preview_only:
        return False
    if type(show.source).__name__ == "Idle":
        return False
    return any(o.get("kind") != "simulated" and (o.get("fps") or 0) > 0 for o in show.describe_outputs())


def _get_json(url: str, timeout: float = 6.0) -> dict:
    feed = Updater.feed_override()
    if feed:                                   # tests and screenshots: a release saved as JSON
        return json.loads(Path(feed).read_text(encoding="utf-8"))
    # A bare User-Agent (GitHub requires one) and nothing else: no version, no machine id.
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "Beatwash"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(1_000_000))


class Updater:
    def __init__(self, path: Path, *, enabled_here: bool = True, platform: str = sys.platform,
                 frozen: Optional[bool] = None, fetch: Callable[[str], dict] = _get_json,
                 download_dir: Optional[Path] = None) -> None:
        self.path = path
        self.enabled_here = enabled_here        # False in the simulator: it never phones out
        self.platform = platform
        self.frozen = getattr(sys, "frozen", False) if frozen is None else frozen
        self.fetch = fetch
        self.download_dir = download_dir or Path(tempfile.gettempdir()) / "beatwash-update"
        self._lock = threading.Lock()
        self.check_on_launch = self._load().get("check_on_launch", True)
        self.latest: Optional[dict] = None       # {"version", "page", "asset", "url", "digest", "size"}
        self.state = "idle"                       # idle, checking, ready, downloading, downloaded, error
        self.error = ""
        self.progress = 0.0
        self.installer: Optional[Path] = None
        self.request_exit: Callable[[], None] = lambda: None
        self.pending_install: Optional[Path] = None

    @staticmethod
    def feed_override() -> str:
        """``BEATWASH_UPDATE_FEED``: read "the latest release" from this JSON file instead of
        GitHub. For tests and screenshots only."""
        return os.environ.get("BEATWASH_UPDATE_FEED", "")

    # ------------------------------------------------------------------ settings
    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def set_check_on_launch(self, on: bool) -> None:
        self.check_on_launch = bool(on)
        try:
            self.path.write_text(json.dumps({"check_on_launch": self.check_on_launch}), encoding="utf-8")
        except OSError as e:
            log.warning("Couldn't save update settings: %s", e)

    @property
    def can_install(self) -> bool:
        """Only the Windows build installs itself; the Mac app and source checkouts get a link."""
        return self.platform == "win32" and bool(self.frozen)

    # ------------------------------------------------------------------ checking
    def start(self) -> None:
        if self.enabled_here and self.check_on_launch:
            threading.Thread(target=self.check, name="update-check", daemon=True).start()

    def check(self) -> None:
        with self._lock:
            if self.state in ("checking", "downloading"):
                return
            self.state, self.error = "checking", ""
        try:
            rel = self.fetch(LATEST_URL)
            self.latest = self._pick(rel)
            self.state = "ready" if self.available else "idle"
        except Exception as e:                    # offline at a gig is normal: stay quiet
            log.info("Update check failed: %s", e)
            self.latest, self.state = None, "idle"

    def _pick(self, rel: dict) -> Optional[dict]:
        version = parse_version(str(rel.get("tag_name", "")))
        if version is None or rel.get("draft") or rel.get("prerelease"):
            return None
        text = ".".join(str(v) for v in version)
        want = f"Beatwash-Setup-{text}.exe" if self.platform == "win32" else \
            f"Beatwash-{text}-mac.dmg" if self.platform == "darwin" else None
        asset = next((a for a in rel.get("assets") or [] if a.get("name") == want), None)
        url = str(asset.get("browser_download_url", "")) if asset else ""
        if asset and not url.startswith(DOWNLOAD_PREFIX):
            asset, url = None, ""
        digest = str((asset or {}).get("digest") or "")
        return {"version": text, "page": RELEASES_PAGE, "asset": want if asset else None, "url": url,
                "digest": digest[7:].lower() if digest.startswith("sha256:") else "",
                "size": int((asset or {}).get("size") or 0)}

    @property
    def available(self) -> bool:
        cur, new = parse_version(__version__), self.latest and parse_version(self.latest["version"])
        return bool(cur and new and new > cur)

    def describe(self) -> dict:
        avail = self.available
        return {"current": __version__, "check_on_launch": self.check_on_launch, "enabled_here": self.enabled_here,
                "state": self.state, "error": self.error, "progress": round(self.progress, 3),
                "available": avail, "version": self.latest["version"] if avail else None,
                "can_install": avail and self.can_install and bool(self.latest["url"]) and bool(self.latest["digest"]),
                "download_url": (self.latest["url"] or self.latest["page"]) if avail else None}

    # ------------------------------------------------------------------ installing (Windows build)
    def download(self) -> Path:
        """Fetch the installer and check it against the release's SHA-256 before it can run."""
        info = self.latest
        if not (self.available and self.can_install and info and info["url"] and info["digest"]):
            raise ValueError("No installer to download")
        with self._lock:
            if self.state == "downloading":
                raise ValueError("Already downloading")
            self.state, self.error, self.progress = "downloading", "", 0.0
        try:
            self.download_dir.mkdir(parents=True, exist_ok=True)
            dest = self.download_dir / info["asset"]
            part = dest.with_suffix(".part")
            h = hashlib.sha256()
            req = urllib.request.Request(info["url"], headers={"User-Agent": "Beatwash"})
            with urllib.request.urlopen(req, timeout=30) as r, open(part, "wb") as f:
                total = info["size"] or int(r.headers.get("Content-Length") or 0)
                got = 0
                while chunk := r.read(1 << 16):
                    got += len(chunk)
                    if got > MAX_INSTALLER:
                        raise ValueError("The download is far bigger than an installer")
                    h.update(chunk)
                    f.write(chunk)
                    self.progress = got / total if total else 0.0
            if h.hexdigest() != info["digest"]:
                part.unlink(missing_ok=True)
                raise ValueError("The download doesn't match the release, so it wasn't kept")
            os.replace(part, dest)
            self.installer, self.state, self.progress = dest, "downloaded", 1.0
            return dest
        except Exception as e:
            self.state, self.error = "error", str(e)
            raise

    def install_after_exit(self) -> None:
        """Close Beatwash; once it has gone, the downloaded installer starts."""
        if self.installer is None or not self.installer.is_file():
            raise ValueError("Download the update first")
        self.pending_install = self.installer
        self.request_exit()

    def launch_pending(self) -> bool:
        """Called as Beatwash exits: start a hidden helper that waits for this process and the
        Beatwash.exe launcher above it to end, then opens the installer. Windows only."""
        path = self.pending_install
        if path is None or self.platform != "win32":
            return False
        launcher = os.environ.get("BEATWASH_LAUNCHER_PID", "")
        pids = ",".join(dict.fromkeys([str(os.getpid())] + ([launcher] if launcher.isdigit() else [])))
        quoted = str(path).replace("'", "''")
        script = (f"Wait-Process -Id {pids} -ErrorAction SilentlyContinue; "
                  f"Start-Process -FilePath '{quoted}'")
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                          "-Command", script], creationflags=flags, close_fds=True)
        log.info("Installer %s starts once Beatwash has closed", path.name)
        return True

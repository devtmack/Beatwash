# SPDX-License-Identifier: GPL-3.0-or-later
"""Things the laptop has to get right for an unattended gig: a log file, not sleeping,
not starting twice, and saves that survive the power going out."""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def save_json(path: Path, data, indent: int = 2) -> None:
    """Write JSON beside the file, then swap it in: a crash mid-save leaves the old file whole."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=indent), encoding="utf-8")
    tmp.replace(path)


def setup_logging(folder: Path) -> Path:
    path = folder / "beatwash.log"
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setLevel(logging.WARNING)
    sh.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    root.addHandler(sh)
    return path


def app_data_base() -> Path:
    """Where Beatwash keeps its settings: %APPDATA% on Windows (or wherever APPDATA points,
    which tests use), ~/Library/Application Support on macOS, ~/.config elsewhere."""
    if os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"])
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path.home() / ".config"


_caffeinate = None


def keep_awake(on: bool = True) -> bool:
    """Stop the laptop from sleeping or blanking the screen while the show runs: Windows'
    execution state, macOS's ``caffeinate`` (tied to this process, so it ends with us).
    Returns False where this isn't supported (other platforms)."""
    global _caffeinate
    if sys.platform == "darwin":
        if _caffeinate is not None:
            _caffeinate.terminate()
            _caffeinate = None
        if not on:
            return True
        try:
            _caffeinate = subprocess.Popen(["caffeinate", "-dimsu", "-w", str(os.getpid())],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            return False
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if on else 0)
        return bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))
    except Exception:
        return False


def port_in_use(host: str, port: int) -> bool:
    probe = "127.0.0.1" if host in ("0.0.0.0", "") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((probe, port)) == 0

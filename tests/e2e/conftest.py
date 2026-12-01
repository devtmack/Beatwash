# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end UI tests: a real ``python -m beatwash --sim`` driven by headless Chromium.

They need the screenshots extra and a Chromium:

    pip install -e ".[dev,screenshots]"
    python -m playwright install chromium

Without them every test here is skipped, so the normal suite stays fast. CI's ``ui`` job
sets ``BEATWASH_E2E=1``, which turns a missing browser into a failure instead.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest

REQUIRED = os.environ.get("BEATWASH_E2E") == "1"


def _skip(why: str):
    if REQUIRED:
        pytest.fail(why)
    pytest.skip(why)


class Sim:
    """The running app: its base URL and a few direct API calls for setup and checks."""

    def __init__(self, base: str):
        self.base = base

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read() or b"{}")

    def state(self) -> dict:
        return self.call("GET", "/api/state")

    def wait(self, check, timeout: float = 5.0, what: str = "condition"):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            got = check()
            if got:
                return got
            time.sleep(0.1)
        raise AssertionError(f"timed out waiting for {what}")

    def dark_frame(self) -> bool:
        """True once the frame stream says killed and every channel of every universe is 0."""
        from websockets.sync.client import connect
        with connect(self.base.replace("http", "ws", 1) + "/ws", open_timeout=5) as ws:
            for _ in range(10):
                msg = json.loads(ws.recv(timeout=5))
                if msg.get("t") == "frame" and msg["killed"] and msg["frames"] and all(
                        not any(base64.b64decode(f)) for f in msg["frames"].values()):
                    return True
        return False


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def sim():
    """One simulated Beatwash on a throwaway data folder, so it never touches your own show."""
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="beatwash-e2e-") as data:
        env = {**os.environ, "APPDATA": data}
        proc = subprocess.Popen([sys.executable, "-m", "beatwash", "--sim", "--no-browser", "--no-audio",
                                 "--host", "127.0.0.1", "--http-port", str(port)], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            end = time.monotonic() + 40
            while True:
                if proc.poll() is not None:
                    pytest.fail("Beatwash exited before it came up")
                try:
                    urllib.request.urlopen(base + "/api/state", timeout=1)
                    break
                except OSError:
                    if time.monotonic() > end:
                        pytest.fail("Beatwash didn't come up in time")
                    time.sleep(0.3)
            yield Sim(base)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.fixture(scope="session")
def browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        _skip('Playwright is missing: pip install -e ".[screenshots]"')
    with sync_playwright() as p:
        try:
            exe = os.environ.get("BEATWASH_CHROMIUM") or None
            b = p.chromium.launch(executable_path=exe)
        except Exception as e:            # no browser downloaded
            _skip(f"No Chromium for Playwright ({e.__class__.__name__}): python -m playwright install chromium")
        yield b
        b.close()


@pytest.fixture
def page(browser, sim):
    """A fresh page that records console errors and uncaught exceptions in ``page.errors``."""
    sim.call("POST", "/api/kill", {"on": False})
    sim.call("POST", "/api/setup", {"action": "skip_all"})
    pg = browser.new_page(viewport={"width": 1440, "height": 900})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(f"pageerror: {e}"))
    pg.on("console", lambda m: m.type == "error" and pg.errors.append(f"console: {m.text}"))
    yield pg
    pg.close()
    sim.call("POST", "/api/kill", {"on": False})

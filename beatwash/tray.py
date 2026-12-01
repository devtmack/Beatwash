# SPDX-License-Identifier: GPL-3.0-or-later
"""Menu-bar (macOS) and system-tray (Windows) icon with "Open Beatwash" and "Quit Beatwash".

The packaged app has no window of its own, so this is how a DJ quits it. Quitting asks the
server to exit; ``__main__`` then blacks out the DMX output and stops everything in its
``finally``. On macOS the Dock's Quit and the Cmd-Q key are routed to the same place, so
nothing ends the process without the blackout. Needs ``pystray`` and Pillow (installed on
Windows and macOS only); without them ``create`` returns None and the app runs as before.
"""

from __future__ import annotations

import logging
import sys
import webbrowser
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("beatwash")
APP_NAME = "Beatwash"
ICON = Path(__file__).resolve().parent.parent / "web" / "icon-512.png"


def supported() -> bool:
    return sys.platform in ("win32", "darwin")


class Tray:
    def __init__(self, icon, on_quit: Callable[[], None]) -> None:
        self._icon = icon
        self._on_quit = on_quit

    def run(self) -> None:
        """Block on this thread (the main one, as macOS needs) until Quit or ``stop``."""
        self._icon.run()

    def stop(self) -> None:
        try:
            self._icon.stop()
        except Exception:
            log.debug("tray stop failed", exc_info=True)


def create(url: str, on_quit: Callable[[], None]) -> Optional[Tray]:
    """Make the tray icon, or None when this system can't show one."""
    if not supported():
        return None
    try:
        import pystray
        from PIL import Image
        image = Image.open(ICON).convert("RGBA").resize((64, 64))
        menu = pystray.Menu(
            pystray.MenuItem(f"Open {APP_NAME}", lambda *_: webbrowser.open(url), default=True),
            pystray.MenuItem(f"Quit {APP_NAME}", lambda *_: on_quit()),
        )
        icon = pystray.Icon(APP_NAME.lower(), image, APP_NAME, menu)
        if sys.platform == "darwin":
            _route_mac_quit(icon, on_quit)
        return Tray(icon, on_quit)
    except Exception:
        log.warning("No tray icon; Beatwash runs without one", exc_info=True)
        return None


def _route_mac_quit(icon, on_quit: Callable[[], None]) -> None:
    """Dock > Quit and Cmd-Q go through ``on_quit`` so the lights go dark first."""
    import AppKit

    class Delegate(AppKit.NSObject):
        def applicationShouldTerminate_(self, app):
            on_quit()
            return AppKit.NSTerminateCancel      # we stop the run loop ourselves, after the blackout

    app = icon._app
    delegate = Delegate.alloc().init()
    app.setDelegate_(delegate)
    icon._beatwash_delegate = delegate              # keep a reference; NSApp holds it weakly

    # A main menu with Quit and its Cmd-Q shortcut, shown while Beatwash is the front app.
    main = AppKit.NSMenu.alloc().init()
    item = AppKit.NSMenuItem.alloc().init()
    main.addItem_(item)
    sub = AppKit.NSMenu.alloc().init()
    sub.addItem_(AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        f"Quit {APP_NAME}", "terminate:", "q"))
    item.setSubmenu_(sub)
    app.setMainMenu_(main)


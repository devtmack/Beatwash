# SPDX-License-Identifier: GPL-3.0-or-later
"""Entry point of the Windows build (Beatwash.exe).

``Beatwash.exe`` runs the show and starts it again by itself if it ever crashes, the way
``run_beatwash.bat`` does for a source checkout. ``Beatwash.exe --check`` runs the
Thursday hardware check. Every other argument goes to ``python -m beatwash``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

CHILD = "--child"
STOP_CODES = (0, 3)          # 0 = closed normally, 3 = already running


def _check(args) -> int:
    from .check import main as check_main
    try:
        return check_main(args)
    finally:
        try:
            input("\nPress Enter to close.")
        except EOFError:
            pass


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--check"]:
        return _check(args[1:])
    # The Mac app runs in one process: its menu-bar icon, Dock Quit and Cmd-Q belong to the process
    # macOS launched, which a parent watching a child would leave out of reach.
    if CHILD in args or not getattr(sys, "frozen", False) or sys.platform == "darwin":
        from .__main__ import main as run
        return run([a for a in args if a != CHILD])
    extra: list = []
    while True:
        # The child learns this pid so an update can wait for both to close before installing.
        child = subprocess.Popen([sys.executable, CHILD, *extra, *args],
                                 env={**os.environ, "BEATWASH_LAUNCHER_PID": str(os.getpid())})
        try:
            code = child.wait()
        except KeyboardInterrupt:
            code = child.wait()
            return 0
        if code in STOP_CODES:
            return code
        print(f"Beatwash stopped unexpectedly (code {code}). Restarting in 3 seconds. "
              "Close this window to stop.")
        time.sleep(3)
        extra = ["--no-browser"]


if __name__ == "__main__":
    sys.exit(main())

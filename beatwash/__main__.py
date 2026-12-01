"""Run Beatwash: ``python -m beatwash`` (real cable) or ``python -m beatwash --sim``."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import threading
import webbrowser
from pathlib import Path

from . import __version__
from .fixtures import ProfileLibrary
from .outputs import ArtNetOutput, FakeOutput, OpenDmxOutput
from .patch import Patch

REPO_SHOWS = Path(__file__).resolve().parent.parent / "shows"


def data_dir() -> Path:
    base = os.environ.get("APPDATA") or os.path.join(Path.home(), ".config")
    d = Path(base) / "beatwash"
    d.mkdir(parents=True, exist_ok=True)
    return d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="beatwash", description="Live DMX light shows from the music.")
    ap.add_argument("--sim", action="store_true", help="no cable: simulated output only")
    ap.add_argument("--port", help="COM port of the USB-DMX cable (default: find it)")
    ap.add_argument("--artnet", metavar="HOST", help="also send Art-Net to this address")
    ap.add_argument("--show", type=Path, help="show file (default: your saved show)")
    ap.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to allow phones on the network")
    ap.add_argument("--http-port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    show_path = args.show or (data_dir() / "show.json")
    if not show_path.exists():
        shutil.copy(REPO_SHOWS / "tmack-rig.json", show_path)
    patch = Patch.load(show_path)
    user_profiles = data_dir() / "profiles"
    library = ProfileLibrary([user_profiles])

    outputs = [FakeOutput()]
    if not args.sim:
        outputs.append(OpenDmxOutput(port=args.port))
    if args.artnet:
        outputs.append(ArtNetOutput(args.artnet))

    from .show import Show
    from .server import create_app
    from .engine import sources as engine_sources

    show = Show(patch, library, outputs, show_path=show_path)
    app = create_app(show, user_profiles, engine_sources(show))
    show.start()

    url = f"http://{'127.0.0.1' if args.host == '0.0.0.0' else args.host}:{args.http_port}/"
    print(f"Beatwash {__version__}  show: {show_path}")
    print(f"Outputs: {', '.join(o.kind for o in outputs)}")
    print(f"Control page: {url}")
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    import uvicorn
    try:
        uvicorn.run(app, host=args.host, port=args.http_port, log_level="warning")
    finally:
        show.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())

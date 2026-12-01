# SPDX-License-Identifier: GPL-3.0-or-later
"""Run Beatwash: ``python -m beatwash`` (real cable) or ``python -m beatwash --sim``."""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any, Dict

from . import __version__
from .fixtures import ProfileLibrary
from .outputs import FakeOutput
from .outputs.routing import RoutingOutput
from .patch import Patch

REPO_SHOWS = Path(__file__).resolve().parent.parent / "shows"


def data_dir() -> Path:
    from .system import app_data_base
    d = app_data_base() / "beatwash"
    d.mkdir(parents=True, exist_ok=True)
    return d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="beatwash", description="Live DMX light shows from the music.")
    ap.add_argument("--sim", action="store_true", help="no cable: simulated output only")
    ap.add_argument("--pixel-demo", action="store_true", help="with --sim, add an eight-pixel bar to a separate demo rig")
    ap.add_argument("--port", help="COM port of the USB-DMX cable (default: find it)")
    ap.add_argument("--artnet", metavar="HOST", help="also send Art-Net to this address")
    ap.add_argument("--show", type=Path, help="show file (default: your saved show)")
    ap.add_argument("--host", default="0.0.0.0",
                    help="address to listen on (default: the network, but only this laptop is answered "
                         "until tablets are allowed on the Live page; 127.0.0.1 keeps it to this laptop)")
    ap.add_argument("--http-port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-tray", action="store_true",
                    help="no menu-bar / system-tray icon (the packaged app has one, with Quit)")
    ap.add_argument("--audio-device", help="sound input to listen to (name or number; default: system default)")
    ap.add_argument("--no-audio", action="store_true", help="don't open a sound input")
    ap.add_argument("--music-file", help="play a WAV file through the beat tracker instead of a live input")
    ap.add_argument("--no-xdj", action="store_true", help="don't look for an XDJ-XZ on the network")
    ap.add_argument("--rekordbox", action="store_true",
                    help="turn on following rekordbox desktop on this computer (saved; reads its memory, read-only)")
    ap.add_argument("--start", choices=["live", "test", "idle"], default="live",
                    help="what drives the lights at startup (default: live engine)")
    ap.add_argument("--no-update-check", action="store_true",
                    help="don't ask GitHub whether a newer Beatwash is out (also a switch on Live)")
    args = ap.parse_args(argv)
    if args.pixel_demo and (not args.sim or args.show or args.artnet):
        ap.error("--pixel-demo requires --sim without --show or --artnet")

    from .system import keep_awake, port_in_use, setup_logging
    log_path = setup_logging(data_dir())
    url = f"http://{'127.0.0.1' if args.host == '0.0.0.0' else args.host}:{args.http_port}/"
    if port_in_use(args.host, args.http_port):
        # Already running (double-clicked twice): show the running one instead of fighting it.
        print(f"Beatwash is already running. Control page: {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return 3

    show_path = args.show or (data_dir() / ("pixel-demo.json" if args.pixel_demo else "show.json"))
    new_show = not show_path.exists()
    fresh = new_show      # first launch: the setup wizard opens by itself
    if not show_path.exists():
        shutil.copy(REPO_SHOWS / "tmack-rig.json", show_path)
    patch = Patch.load(show_path)
    user_profiles = data_dir() / "profiles"
    library = ProfileLibrary([user_profiles])
    if args.pixel_demo:
        from .catalog import Catalog, profile_key
        from .fixtures import parse_profile
        from .patch import PatchedFixture
        demo_id = "ofl:american-dj/mega-bar-rgba"
        bar = parse_profile(profile_key(demo_id), Catalog().profile(demo_id))
        library.profiles[bar.key] = bar
        if new_show:
            patch.fixtures.append(PatchedFixture("pixel-demo-bar", "Mega Bar RGBA", bar.key, "34ch",
                                                 universe=1, address=57, x=0.5, y=0.3, groups=["Bars"]))
            patch.name = "Pixel mapping demo"
            patch.save(show_path)

    routing = RoutingOutput(patch.output_routing, sim=args.sim, port=args.port, legacy_artnet=args.artnet)
    outputs = [FakeOutput(), routing]

    from .show import Idle, Show, TestPattern
    from .server import WS_MAX_BYTES, create_app
    from .engine import build_engine, sources as engine_sources
    from .engine.music import SimMusic
    from .engine.audio import AudioInput, FileInput

    music: Dict[str, Any] = {}       # name -> music source (each has start() and stop())
    if args.sim:
        from .xdj.sim import XdjSim
        music["xdj"] = XdjSim(data_dir() / "xdj_sim")
        music["sim"] = SimMusic()
    elif not args.no_xdj:
        from .xdj.link import XdjLink
        music["xdj"] = XdjLink()
    if sys.platform != "darwin":
        # rekordbox desktop is read on Windows only; on a Mac the source (and its switch) is left out.
        from .rekordbox.source import RekordboxMusic
        music["rekordbox"] = RekordboxMusic(data_dir())      # idle until the user turns it on
        if args.rekordbox:
            music["rekordbox"].set_enabled(True)
    from .engine.recorder import RecordingMusic, ShowRecorder
    music["recording"] = RecordingMusic(data_dir() / "recordings")   # plays only when picked as "Music from"
    if args.music_file:
        music["file"] = FileInput(args.music_file)
    if not args.no_audio:
        dev = args.audio_device
        if dev is not None and dev.isdigit():
            dev = int(dev)
        music["audio"] = AudioInput(dev)
    for src in music.values():
        src.start()
    engine = build_engine(music, settings_path=data_dir() / "settings.json")
    from .cues import CueEngine
    engine.manual = CueEngine(data_dir() / "cues.json")
    from .engine.user_effects import UserEffectStore
    engine.user_effects = UserEffectStore(data_dir() / "effects.json")
    engine.recorder = ShowRecorder(data_dir() / "recordings")      # off until "Record this set"

    show = Show(patch, library, outputs, show_path=show_path, blackout=lambda: engine.settings.blackout)
    from .remote import RemoteAccess
    remote = RemoteAccess(data_dir() / "remote.json", port=args.http_port,
                          listening_on_network=args.host not in ("127.0.0.1", "localhost"))
    from .midi import Midi
    midi = Midi(show, engine, data_dir() / "midi.json")
    midi.start()
    from .venues import VenueStore
    venues = VenueStore(data_dir() / "venues", show, engine=engine, midi=midi, user_profile_dir=user_profiles)
    from .setup import SetupFlow
    setup = SetupFlow(data_dir() / "setup.json", fresh=fresh)
    from .updater import Updater
    # The simulator never phones out, unless a test points it at a fake release feed.
    updater = Updater(data_dir() / "updates.json",
                      enabled_here=not args.no_update_check and (not args.sim or bool(Updater.feed_override())))
    app = create_app(show, user_profiles, engine_sources(show), engine=engine, remote=remote, midi=midi,
                     venues=venues, setup=setup, updater=updater)
    show.set_source({"live": engine, "test": TestPattern(), "idle": Idle()}[args.start])
    show.start()

    awake = keep_awake(True)
    kinds = list(dict.fromkeys(o["kind"] for o in show.describe_outputs()))
    logging.getLogger("beatwash").info("Started %s, outputs %s, keep awake %s", __version__, kinds, awake)
    print(f"Beatwash {__version__}  show: {show_path}")
    print(f"Log: {log_path}")
    print(f"Outputs: {', '.join(kinds)}")
    print(f"Control page: {url}")
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    updater.start()

    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.http_port, log_level="warning",
                                           ws_max_size=WS_MAX_BYTES))
    updater.request_exit = lambda: setattr(server, "should_exit", True)
    from . import tray as tray_mod
    tray = None if args.no_tray else tray_mod.create(url, lambda: setattr(server, "should_exit", True))
    try:
        if tray is None:
            server.run()
        else:
            # The tray needs this (main) thread on macOS, so the server runs beside it. Quit sets
            # should_exit; the server's end, however it comes, closes the tray.
            import signal

            def serve():
                try:
                    server.run()
                finally:
                    tray.stop()
            runner = threading.Thread(target=serve, name="server")
            runner.start()
            signal.signal(signal.SIGTERM, lambda *_: setattr(server, "should_exit", True))
            try:
                tray.run()
            except KeyboardInterrupt:
                pass
            server.should_exit = True
            runner.join(timeout=10)
    finally:
        show.stop()                                # blacks out the rig, then stops the outputs
        for src in music.values():
            src.stop()
        keep_awake(False)
        remote.stop()
        midi.stop()
        updater.launch_pending()      # after an "install update": the installer opens once we've gone
    return 0


if __name__ == "__main__":
    sys.exit(main())

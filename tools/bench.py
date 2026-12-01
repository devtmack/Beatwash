# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure how hard Beatwash works: engine time per frame, then the whole app running.

    python tools/bench.py                          # 30 s, a 48-fixture rig, 3 pages open
    python tools/bench.py --seconds 7200           # the two-hour memory soak
    python tools/bench.py --check                  # exit 1 if a target is missed (CI)

Part one times ``Show.compute`` in this process. Part two starts ``python -m beatwash --sim``
on a throwaway data folder with the same rig, opens ``--clients`` Live pages (``/ws``) and
one iPad console (``/ws/console``), and samples once a second: the app's CPU, its memory,
the frame loop's rate and the DMX output's rate. It never touches your own show.

Targets (``--check``): DMX steady at 39 fps or more, the app under 15% of the machine's
CPU, and memory that doesn't keep growing (under ``--max-growth`` MB from the first
minute to the end, after a warm-up). ``tools/soak.py`` is the other soak: hours of
simulated time through the engine, checking the safety limits on every frame.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# The built-in profiles, as in shows/tmack-rig.json, repeated across universes.
RIG = (("shehds-par-7x18-rgbwauv", "10ch", 10), ("endyshow-bar-9x4-rgbw", "8ch", 8),
       ("generic-rgb", "3ch", 3), ("generic-dimmer", "1ch", 1))


def make_rig(n: int) -> dict:
    fixtures, universe, address = [], 1, 1
    for i in range(n):
        profile, mode, width = RIG[i % len(RIG)]
        if address + width - 1 > 512:
            universe, address = universe + 1, 1
        fixtures.append({"id": f"f{i + 1}", "name": f"Light {i + 1}", "profile": profile, "mode": mode,
                         "universe": universe, "address": address, "groups": [profile.split("-")[1].upper()],
                         "x": (i % 12) / 11, "y": (i // 12) / max(1, (n - 1) // 12)})
        address += width
    return {"name": f"Bench rig ({n} fixtures)", "fixtures": fixtures}


def bench_engine(rig: dict, frames: int) -> dict:
    from beatwash.engine import build_engine
    from beatwash.engine.music import SimMusic
    from beatwash.fixtures import ProfileLibrary
    from beatwash.outputs import FakeOutput
    from beatwash.patch import Patch
    from beatwash.show import Show
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "rig.json"
        path.write_text(json.dumps(rig))
        music = SimMusic()
        music.start()
        eng = build_engine({"sim": music}, settings_path=Path(tmp) / "settings.json")
        show = Show(Patch.load(path), ProfileLibrary(), [FakeOutput()], show_path=Path(tmp) / "show.json")
        show.set_source(eng)
        for _ in range(80):
            show.tick()
        times = []
        for _ in range(frames):
            t0 = time.perf_counter()
            show.tick()
            times.append((time.perf_counter() - t0) * 1000)
        music.stop()
    med = statistics.median(times)
    return {"frame_ms_median": round(med, 3), "frame_ms_p99": round(sorted(times)[int(len(times) * 0.99)], 3),
            "core_pct_at_40fps": round(med * 40 / 10, 1)}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.load(r)


def bench_app(rig: dict, seconds: float, clients: int, warmup: float) -> dict:
    import psutil
    from websockets.sync.client import connect

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="beatwash-bench-") as data:
        show_file = Path(data) / "rig.json"
        show_file.write_text(json.dumps(rig))
        env = {**os.environ, "APPDATA": data, "XDG_CONFIG_HOME": data, "HOME": data}
        proc = subprocess.Popen([sys.executable, "-m", "beatwash", "--sim", "--no-browser", "--no-audio",
                                 "--no-xdj", "--show", str(show_file), "--http-port", str(port)],
                                cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stop = threading.Event()
        received = {"/ws": [0, 0], "/ws/console": [0, 0]}

        def page(path: str) -> None:
            try:
                with connect(f"ws://127.0.0.1:{port}{path}", max_size=None) as ws:
                    while not stop.is_set():
                        msg = ws.recv(timeout=5)
                        received[path][0] += 1
                        received[path][1] += len(msg)
            except Exception:
                if not stop.is_set():
                    raise

        try:
            for _ in range(150):
                if proc.poll() is not None:
                    raise SystemExit("Beatwash exited before it came up")
                try:
                    get(base + "/api/state")
                    break
                except OSError:
                    time.sleep(0.2)
            else:
                raise SystemExit("Beatwash didn't come up in time")
            req = urllib.request.Request(base + "/api/setup", data=b'{"action":"skip_all"}', method="POST",
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).close()
            for path in ["/ws"] * clients + ["/ws/console"]:
                threading.Thread(target=page, args=(path,), daemon=True).start()
            app = psutil.Process(proc.pid)
            app.cpu_percent()
            time.sleep(warmup)
            for k in received:
                received[k] = [0, 0]
            samples = []
            t0 = time.monotonic()
            while time.monotonic() - t0 < seconds:
                time.sleep(1.0)
                st = get(base + "/api/state")
                loop = (st.get("health") or {}).get("loop", {})
                samples.append({"cpu": app.cpu_percent() / psutil.cpu_count(),
                                "rss": app.memory_info().rss / 1e6,
                                "dmx_fps": min((o.get("fps", 0) for o in st["outputs"]), default=0),
                                "loop_fps": loop.get("fps", 0), "frame_ms": loop.get("frame_ms", 0)})
            span = time.monotonic() - t0
        finally:
            stop.set()
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    head = [s["rss"] for s in samples[:max(1, min(60, len(samples) // 4))]]
    tail = [s["rss"] for s in samples[-max(1, min(60, len(samples) // 4)):]]
    return {
        "seconds": round(span), "cores": psutil.cpu_count(), "pages": clients, "consoles": 1,
        "cpu_pct_of_machine": round(statistics.mean(s["cpu"] for s in samples), 1),
        "cpu_pct_of_machine_p95": round(sorted(s["cpu"] for s in samples)[int(len(samples) * 0.95)], 1),
        "dmx_fps_min": round(min(s["dmx_fps"] for s in samples), 1),
        "loop_fps_min": round(min(s["loop_fps"] for s in samples), 1),
        "frame_ms_mean": round(statistics.mean(s["frame_ms"] for s in samples), 2),
        "rss_mb_start": round(statistics.median(head), 1), "rss_mb_end": round(statistics.median(tail), 1),
        "rss_growth_mb": round(statistics.median(tail) - statistics.median(head), 1),
        "ws_kib_per_s_per_page": round(received["/ws"][1] / span / 1024 / max(1, clients), 1),
        "console_kib_per_s": round(received["/ws/console"][1] / span / 1024, 1),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fixtures", type=int, default=48)
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--warmup", type=float, default=10)
    ap.add_argument("--clients", type=int, default=3, help="Live pages to keep open")
    ap.add_argument("--engine-frames", type=int, default=2000)
    ap.add_argument("--max-cpu", type=float, default=15.0, help="percent of the whole machine")
    ap.add_argument("--min-fps", type=float, default=39.0)
    ap.add_argument("--max-growth", type=float, default=15.0, help="MB of memory growth allowed")
    ap.add_argument("--check", action="store_true", help="exit 1 if a target is missed")
    ap.add_argument("--json", type=Path, help="also write the results here")
    args = ap.parse_args(argv)

    rig = make_rig(args.fixtures)
    engine = bench_engine(rig, args.engine_frames)
    print("engine:", json.dumps(engine))
    app = bench_app(rig, args.seconds, args.clients, args.warmup)
    print("app:   ", json.dumps(app))
    if args.json:
        args.json.write_text(json.dumps({"fixtures": args.fixtures, "engine": engine, "app": app}, indent=2))
    problems = []
    if app["dmx_fps_min"] < args.min_fps:
        problems.append(f"DMX dropped to {app['dmx_fps_min']} fps (target {args.min_fps})")
    if app["loop_fps_min"] < args.min_fps:
        problems.append(f"frame loop dropped to {app['loop_fps_min']} fps (target {args.min_fps})")
    if app["cpu_pct_of_machine"] > args.max_cpu:
        problems.append(f"app used {app['cpu_pct_of_machine']}% of the machine (target {args.max_cpu}%)")
    if app["rss_growth_mb"] > args.max_growth:
        problems.append(f"memory grew {app['rss_growth_mb']} MB (limit {args.max_growth} MB)")
    for p in problems:
        print("PROBLEM", p)
    return 1 if args.check and problems else 0


if __name__ == "__main__":
    sys.exit(main())

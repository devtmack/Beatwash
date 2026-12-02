# SPDX-License-Identifier: GPL-3.0-or-later
"""Screenshot every page of a simulated Beatwash at the four review sizes.

    pip install -e ".[screenshots]"
    python -m playwright install chromium     # skip if a Chromium is already provided
    python tools/screenshots.py --out shots
    python tools/screenshots.py --docs        # regenerate docs/screenshots/ (desktop, iPad landscape, phone)
    python tools/screenshots.py --pages effects --preview fire,aurora   # the editor previewing those bases
    python tools/screenshots.py --pages stage --aim     # moving heads pointed at the DJ and sweeping

It starts ``python -m beatwash --sim`` on a fresh, throwaway data folder (so it never
touches your own show), marks first-run setup as skipped except for the ``setup`` page,
and saves ``<out>/<page>-<size>.png``. It also reports any page that scrolls sideways or
logs a console error, and exits non-zero if one does. With ``--preview`` the effects page is
also shot once per editor base type, with an effect of that base open and previewing on the
3D stage, as ``<out>/effects-<base>-<size>.png``. With ``--aim`` the stage page is also shot
with two moving heads added, one on the DJ and one sweeping the dance floor, and the first
picked so its Point at panel shows, as ``<out>/stage-aim-<size>.png``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

SIZES = {"desktop": (1440, 900), "ipad-landscape": (1180, 820),
         "ipad-portrait": (820, 1180), "phone": (390, 844)}
PAGES = {"live": "/#live", "stage": "/#stage", "patch": "/#patch", "effects": "/#effects",
         "setup": "/#setup", "cues": "/cues", "venues": "/venues", "midi": "/midi",
         "outputs": "/outputs", "console": "/console", "pairing": "/#live", "pair": "/pair"}
IPAD_UA = "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"


def wait_up(base: str, proc: subprocess.Popen, timeout: float = 30.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise SystemExit("Beatwash exited before it came up")
        try:
            urllib.request.urlopen(base + "/api/state", timeout=1)
            return
        except OSError:
            time.sleep(0.3)
    raise SystemExit("Beatwash didn't come up in time")


def post(base: str, path: str, body: dict, headers: dict = None) -> dict:
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read() or b"{}")
    except (OSError, ValueError):
        return {}


def show_pairing(base: str, on: bool) -> None:
    """The "pairing" page shows Live with one iPad paired and a pairing code up."""
    if not on:
        post(base, "/api/remote/pairing", {"on": False})
        return
    r = post(base, "/api/remote", {})
    if not r.get("devices"):
        pin = (post(base, "/api/remote/pairing", {"on": True}).get("pairing") or {}).get("pin")
        if pin:
            post(base, "/api/pair", {"pin": pin}, {"User-Agent": IPAD_UA})
    post(base, "/api/remote/pairing", {"on": True})


def swap_shots(pg, size: str, out: Path) -> list:
    """Swap the first fixture on the Patch page for a 10-channel PAR: the swap bar and the
    library ready to swap, then what pressing Swap says (done, or the overlap warning)."""
    shots = []
    pg.locator("#patchrows button", has_text="Swap").first.click()
    pg.fill("#libq", "7x18")
    pg.wait_for_timeout(1500)
    pg.locator("#libres button.lr").first.click()
    pg.wait_for_timeout(1500)
    for step in ("ready", "done"):
        if step == "done":
            pg.locator("#libdet button", has_text="to this").first.click()
            pg.wait_for_timeout(1500)
        path = out / f"patch-swap-{step}-{size}.png"
        capture(pg, path)
        shots.append(path)
    return shots

def patch_movers(base: str) -> None:
    """Two moving heads on the truss, so the console shows its XY pad."""
    with urllib.request.urlopen(base + "/api/state", timeout=5) as r:
        st = json.loads(r.read())
    if not any(f["name"].startswith("XY head") for f in st["show"]["fixtures"]):
        for i in (1, 2):
            post(base, "/api/fixtures", {"catalog": "ofl:5star-systems/spica-250m", "name": f"XY head {i}"})


def hold_xy(pg) -> None:
    """Put a finger on the console's XY pad (up and to the right) and leave it there."""
    box = pg.locator("#xy").bounding_box()
    if box:
        pg.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        pg.mouse.down()
        pg.mouse.move(box["x"] + box["width"] * 0.72, box["y"] + box["height"] * 0.3, steps=8)
        pg.wait_for_timeout(1000)



def capture(pg, path: Path) -> None:
    """Save a full-page shot. Headless Chromium sometimes can't capture while software GL is
    busy with the 3D stage, so try a few times, then settle for the visible window."""
    for _ in range(3):
        try:
            pg.screenshot(path=str(path), full_page=True)
            return
        except Exception:
            pg.wait_for_timeout(1500)
    pg.screenshot(path=str(path))


MOVER = SPOT = "ofl:5star-systems/spica-250m"    # a moving head with a gobo wheel, gobo rotation and prism


def put(base: str, path: str, body: dict) -> dict:
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="PUT",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read() or b"{}")


def aim_shot(base: str, pg, size: str, out: Path) -> Path:
    """Two moving heads on the truss, one held on the DJ and one sweeping a saved position."""
    with urllib.request.urlopen(base + "/api/state", timeout=5) as r:
        st = json.loads(r.read())
    heads = [f for f in st["show"]["fixtures"] if f["name"].startswith("Aim head")]
    if not heads:
        for i in (1, 2):
            post(base, "/api/fixtures", {"catalog": MOVER, "name": f"Aim head {i}"})
        with urllib.request.urlopen(base + "/api/state", timeout=5) as r:
            st = json.loads(r.read())
        fixtures = st["show"]["fixtures"]
        for f in fixtures:
            if f["name"] == "Aim head 1":
                f.update(x=0.3, mount="truss", point_at="DJ")
            elif f["name"] == "Aim head 2":
                f.update(x=0.7, mount="truss", point_at="Floor sweep")
        put(base, "/api/patch", {"name": st["show"]["name"], "stage": st["show"]["stage"], "fixtures": fixtures,
                                 "positions": [{"name": "Floor sweep", "a": [0.2, -0.4, 0], "b": [0.8, -0.4, 0]}]})
    pg.reload()
    pg.wait_for_timeout(2500)
    pg.locator(".s3-rig button", has_text="Aim head 1").first.click()
    pg.wait_for_timeout(2500)
    path = out / f"stage-aim-{size}.png"
    capture(pg, path)
    return path


def patch_spot(base: str) -> None:
    """Patch one spot, so the effect editor shows its gobo, spin and prism fields."""
    with urllib.request.urlopen(base + "/api/state", timeout=5) as r:
        st = json.loads(r.read())
    if not any(f["name"] == "Spot" for f in st["show"]["fixtures"]):
        post(base, "/api/fixtures", {"catalog": SPOT, "name": "Spot"})


def preview_shots(base: str, pg, bases: list, size: str, out: Path) -> list:
    """Open an effect of each base in the editor, preview it on the stage and shoot it."""
    names = {key: f"{key.replace('_', ' ').capitalize()} preview" for key in bases}
    with urllib.request.urlopen(base + "/api/my-effects", timeout=5) as r:
        have = {e["name"] for e in json.loads(r.read())["effects"]}
    for key, name in names.items():
        if name not in have:
            post(base, "/api/my-effects", {"name": name, "layers": [{"base": key}]})
    pg.reload()                          # the page is already on #effects; reload picks up the list
    pg.wait_for_timeout(1500)
    shots = []
    for key, name in names.items():
        pg.locator("#fxe-list li", has_text=name).first.click()
        if pg.get_attribute("#fxe-preview", "aria-pressed") != "true":
            pg.click("#fxe-preview")
        pg.wait_for_timeout(2500)
        path = out / f"effects-{key}-{size}.png"
        capture(pg, path)
        shots.append(path)
    return shots


def shape_shot(base: str, pg, shape: str, size: str, out: Path) -> Path:
    """Four moving heads on the truss running one movement shape, previewed from the editor."""
    with urllib.request.urlopen(base + "/api/state", timeout=5) as r:
        st = json.loads(r.read())
    if not any(f["name"].startswith("Shape head") for f in st["show"]["fixtures"]):
        for i in range(4):
            post(base, "/api/fixtures", {"catalog": MOVER, "name": f"Shape head {i + 1}"})
        with urllib.request.urlopen(base + "/api/state", timeout=5) as r:
            st = json.loads(r.read())
        fixtures = st["show"]["fixtures"]
        for f in fixtures:
            if f["name"].startswith("Shape head"):
                f.update(x=0.2 * int(f["name"][-1]), mount="truss")
        put(base, "/api/patch", {"name": st["show"]["name"], "stage": st["show"]["stage"], "fixtures": fixtures})
    name = f"{shape.capitalize()} heads"
    post(base, "/api/my-effects", {"name": name, "layers": [{"base": "pulse"}], "movers": "shape:" + shape})
    pg.reload()
    pg.wait_for_timeout(1500)
    pg.locator("#fxe-list li", has_text=name).first.click()
    if pg.get_attribute("#fxe-preview", "aria-pressed") != "true":
        pg.click("#fxe-preview")
    pg.wait_for_timeout(3000)
    path = out / f"effects-shape-{shape}-{size}.png"
    capture(pg, path)
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=Path("screenshots"))
    ap.add_argument("--swap", action="store_true",
                    help="also shoot swapping a fixture's model on the Patch page")
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--pages", default=",".join(PAGES), help="comma-separated, from: " + ", ".join(PAGES))
    ap.add_argument("--xy", action="store_true",
                    help="patch two moving heads and hold the console's XY pad while shooting the console")
    ap.add_argument("--sizes", default=",".join(SIZES), help="comma-separated, from: " + ", ".join(SIZES))
    ap.add_argument("--scale", type=int, default=2, help="device scale factor (2 for people, 1 for checks)")
    ap.add_argument("--chromium", default=os.environ.get("BEATWASH_CHROMIUM", ""),
                    help="a Chromium binary to use instead of Playwright's own download")
    ap.add_argument("--shapes", default="",
                    help="comma-separated movement shapes to shoot four moving heads running on the effects page")
    ap.add_argument("--docs", action="store_true",
                    help="regenerate docs/screenshots/ at desktop, iPad landscape and phone sizes")
    ap.add_argument("--preview", default="",
                    help="comma-separated editor base types to shoot previewing on the effects page")
    ap.add_argument("--aim", action="store_true",
                    help="also shoot the stage with moving heads pointed at the DJ and a saved sweep")
    ap.add_argument("--spot", action="store_true", help="patch a spot with a gobo wheel and prism first")
    args = ap.parse_args(argv)
    if args.docs:
        args.out = Path(__file__).resolve().parent.parent / "docs" / "screenshots"
        args.sizes, args.scale = "desktop,ipad-landscape,phone", 1
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print('Playwright is missing: pip install -e ".[screenshots]"', file=sys.stderr)
        return 2

    args.out.mkdir(parents=True, exist_ok=True)
    base = f"http://127.0.0.1:{args.port}"
    problems = []
    with tempfile.TemporaryDirectory(prefix="beatwash-shots-") as data:
        env = {**os.environ, "APPDATA": data}
        proc = subprocess.Popen([sys.executable, "-m", "beatwash", "--sim", "--no-browser", "--no-tray", "--no-audio",
                                 "--http-port", str(args.port)], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            wait_up(base, proc)
            if args.spot:
                patch_spot(base)
            with sync_playwright() as p:
                browser = p.chromium.launch(**({"executable_path": args.chromium} if args.chromium else {}))
                for size in args.sizes.split(","):
                    w, h = SIZES[size]
                    for page in args.pages.split(","):
                        # The wizard opens by itself on a fresh install; only the setup page wants it.
                        post(base, "/api/setup", {"action": "restart" if page == "setup" else "skip_all"})
                        show_pairing(base, page == "pairing")
                        pg = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=args.scale)
                        errors = []
                        pg.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                        pg.on("console", lambda m, errors=errors: m.type == "error" and errors.append(m.text))
                        pg.goto(base + PAGES[page])
                        pg.wait_for_timeout(2000)
                        if page == "pairing":
                            pg.evaluate("document.getElementById('remotepanel').scrollIntoView()")
                        if page == "console" and args.xy:
                            patch_movers(base)
                            pg.reload()
                            pg.wait_for_timeout(2000)
                            pg.locator("#xy").scroll_into_view_if_needed()
                            hold_xy(pg)
                        wide = pg.evaluate("document.documentElement.scrollWidth")
                        path = args.out / f"{page}-{size}.png"
                        capture(pg, path)
                        if wide > w:
                            problems.append(f"{page} at {size}: scrolls sideways ({wide}px wide)")
                        problems += [f"{page} at {size}: {e}" for e in errors]
                        if page == "patch" and args.swap:
                            for shot in swap_shots(pg, size, args.out):
                                print(shot)
                        print(path)
                        if page == "stage" and args.aim:
                            print(aim_shot(base, pg, size, args.out))
                        if page == "effects" and args.preview:
                            for shot in preview_shots(base, pg, args.preview.split(","), size, args.out):
                                print(shot)
                        if page == "effects" and args.shapes:
                            for shape in args.shapes.split(","):
                                print(shape_shot(base, pg, shape, size, args.out))
                        pg.close()
                browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    for line in problems:
        print("PROBLEM", line, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

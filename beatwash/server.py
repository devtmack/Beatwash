"""Local web server: the control page, a JSON API, and a WebSocket stream of DMX frames.

The page draws the stage by decoding the exact frames the cable gets, using the same
profiles, so what you see in the simulator is what the lights receive.
"""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import List, Optional

from fastapi import Body, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .catalog import Catalog, profile_key
from .fixtures import parse_profile
from .outputs import list_serial_ports
from .patch import Patch, PatchedFixture
from .remote import RemoteAccess
from .show import Idle, Show, TestPattern

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


NOT_ALLOWED = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Beatwash</title><body style="font:17px/1.5 system-ui;background:#1a1b1d;color:#eee;padding:24px;max-width:36em">
<h1 style="font-size:22px">Beatwash isn't open to other devices yet</h1>
<p>On the laptop running Beatwash, open the Live page and turn on <b>Allow tablets and phones</b>
under Tablets and phones. Then reload this page.</p></body>"""


def create_app(show: Show, user_profile_dir: Path, extra_sources: Optional[dict] = None, engine=None,
               catalog: Optional[Catalog] = None, remote: Optional[RemoteAccess] = None) -> FastAPI:
    app = FastAPI(title="Beatwash", docs_url=None, redoc_url=None)
    remote = remote or RemoteAccess(None, listening_on_network=False, announce=False)

    @app.middleware("http")
    async def only_allowed_devices(request: Request, call_next):
        host = request.client.host if request.client else None
        if not remote.permits(host):
            if request.url.path.startswith("/api/"):
                return JSONResponse({"detail": "Tablets and phones aren't allowed yet"}, status_code=403)
            return HTMLResponse(NOT_ALLOWED, status_code=403)
        return await call_next(request)
    catalog = catalog or Catalog()
    sources = {"idle": Idle, "test": TestPattern}
    sources.update(extra_sources or {})

    def state() -> dict:
        lib = show.library
        return {
            "show": show.patch.to_dict(),
            "order": [f.id for f in show.patch.ordered()],
            "issues": [vars(i) for i in show.patch.validate(lib)],
            "profiles": [p.to_summary() for p in sorted(lib.profiles.values(), key=lambda p: p.name)],
            "profile_errors": lib.errors,
            "outputs": [o.describe() for o in show.outputs],
            "source": show.source.describe(),
            "sources": list(sources),
            "killed": show.killed,
            "master": show.master,
            "health": show.health(),
            "identify": show.identify,
            "ports": list_serial_ports(),
            "engine": engine_info(),
            "lasers": lasers(),
        }

    def lasers():
        from .laser import laser_control
        out = []
        for f in show.patch.fixtures:
            try:
                if show.library.get(f.profile).hazard != "laser":
                    continue
                ctl = laser_control(f.channels(show.library))
            except KeyError:
                continue
            out.append({"id": f.id, "name": f.name, "ok": ctl is not None,
                        "detail": f"{ctl.channel}: {ctl.detail}" if ctl else ""})
        return out

    def engine_info():
        if engine is None:
            return None
        from .engine import ENERGY_MODES, KEY_LOOK, LOOKS, SPEEDS
        from .engine.audio import AudioInput
        from .engine.effects import LIBRARY
        return {
            "settings": vars(engine.settings),
            "looks": LOOKS,
            "key_look": KEY_LOOK,
            "speeds": list(SPEEDS),
            "energy_modes": list(ENERGY_MODES),
            "music_sources": {k: v.describe() for k, v in engine.music_sources.items()},
            "audio_devices": AudioInput.devices(),
            "effects": [{"key": e.key, "name": e.name, "kind": e.kind, "description": e.description}
                        for e in LIBRARY.values()],
        }

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/web", StaticFiles(directory=WEB_DIR), name="web")

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/api/remote")
    def get_remote():
        return remote.describe()

    @app.post("/api/remote")
    def set_remote(data: dict = Body(...)):
        remote.set_allowed(bool(data.get("allowed")))
        return remote.describe()

    @app.get("/api/state")
    def get_state():
        return state()

    @app.put("/api/patch")
    def put_patch(data: dict = Body(...)):
        try:
            patch = Patch.from_dict(data)
        except TypeError as e:
            raise HTTPException(400, f"Bad fixture data: {e}")
        issues = patch.validate(show.library)
        if issues:
            return JSONResponse({"ok": False, "issues": [vars(i) for i in issues]}, status_code=422)
        show.set_patch(patch)
        return {"ok": True, **state()}

    @app.get("/api/catalog")
    def catalog_search(q: str = "", category: str = "", manufacturer: str = "", channels: int = 0,
                       limit: int = 50, offset: int = 0):
        res = catalog.search(q, category, manufacturer, channels, max(1, min(limit, 200)), max(0, offset))
        for r in res["results"]:
            r["installed"] = profile_key(r["id"]) in show.library.profiles
        return res

    @app.get("/api/catalog/info")
    def catalog_info():
        return catalog.info()

    @app.get("/api/catalog/fixture")
    def catalog_fixture(id: str):
        try:
            entry = catalog.get(id)
        except KeyError:
            raise HTTPException(404, f"No fixture {id!r} in the library")
        prof = parse_profile(profile_key(id), catalog.profile(id))
        return {**Catalog.summary(entry), "profile": prof.to_summary(),
                "physical": prof.physical, "links": prof.source}

    @app.post("/api/fixtures")
    def add_fixture(data: dict = Body(...)):
        lib = show.library
        if data.get("catalog"):
            try:
                data["profile"] = catalog.install(lib, data["catalog"], user_profile_dir)
            except KeyError:
                raise HTTPException(400, f"No fixture {data['catalog']!r} in the library")
            except Exception as e:
                raise HTTPException(400, f"That fixture didn't load: {e}")
        try:
            profile = lib.get(data["profile"])
            mode = profile.mode(data.get("mode"))
        except KeyError as e:
            raise HTTPException(400, f"Unknown fixture type or mode: {e}")
        count = int(data.get("count", 1))
        patch = Patch.from_dict(show.patch.to_dict())
        universe = int(data.get("universe", 1))
        rightmost = max((f.x for f in patch.fixtures), default=-0.2)
        added = []
        for i in range(count):
            base = data.get("name") or profile.name.split("(")[0].strip()
            name = base if count == 1 else f"{base} {i + 1}"
            address = int(data["address"]) + i * mode.footprint if data.get("address") else \
                patch.next_free_address(lib, mode.footprint, universe)
            f = PatchedFixture(id=patch.new_id(name), name=name, profile=profile.key, mode=mode.name,
                               universe=universe, address=address,
                               groups=list(data.get("groups") or []), x=round(rightmost + 0.2 * (i + 1), 3))
            patch.fixtures.append(f)
            added.append(f.id)
        issues = patch.validate(lib)
        if issues:
            return JSONResponse({"ok": False, "issues": [vars(i) for i in issues]}, status_code=422)
        show.set_patch(patch)
        return {"ok": True, "added": added, **state()}

    @app.delete("/api/fixtures/{fid}")
    def remove_fixture(fid: str):
        patch = Patch.from_dict(show.patch.to_dict())
        patch.fixtures = [f for f in patch.fixtures if f.id != fid]
        show.set_patch(patch)
        return {"ok": True, **state()}

    @app.post("/api/profiles")
    def add_profile(data: dict = Body(...)):
        key = (data.get("key") or "").strip().lower().replace(" ", "-")
        if not key or "profile" not in data:
            raise HTTPException(400, "Send a key and an Open Fixture Library style profile")
        try:
            show.library.add(key, data["profile"], user_profile_dir)
        except Exception as e:
            raise HTTPException(400, f"That profile didn't load: {e}")
        return {"ok": True, **state()}

    @app.post("/api/source")
    def set_source(data: dict = Body(...)):
        name = data.get("name")
        if name not in sources:
            raise HTTPException(400, f"Unknown source {name!r}")
        show.set_source(sources[name]())
        return {"ok": True, **state()}

    @app.post("/api/kill")
    def kill(data: dict = Body(...)):
        show.killed = bool(data.get("on", True))
        return {"ok": True, "killed": show.killed}

    @app.post("/api/master")
    def master(data: dict = Body(...)):
        show.master = max(0.0, min(1.0, float(data.get("value", 1.0))))
        return {"ok": True, "master": show.master}

    @app.post("/api/identify")
    def identify(data: dict = Body(...)):
        show.identify = data.get("id") or None
        return {"ok": True, "identify": show.identify}

    @app.post("/api/engine")
    def set_engine(data: dict = Body(...)):
        if engine is None:
            raise HTTPException(400, "The live engine isn't running")
        from .engine import ENERGY_MODES, KEY_LOOK, LOOKS, SPEEDS
        st = engine.settings
        if "look" in data:
            if data["look"] not in LOOKS and data["look"] != KEY_LOOK:
                raise HTTPException(400, f"Unknown look {data['look']!r}")
            st.look = data["look"]
        if "energy" in data:
            if data["energy"] not in ENERGY_MODES:
                raise HTTPException(400, f"Unknown energy mode {data['energy']!r}")
            st.energy = data["energy"]
        if "speed" in data:
            if float(data["speed"]) not in SPEEDS:
                raise HTTPException(400, f"Speed must be one of {list(SPEEDS)}")
            st.speed = float(data["speed"])
        for k in ("hold", "strobe", "blackout", "flash", "fills", "fog"):
            if k in data:
                setattr(st, k, bool(data[k]))
        if "music" in data:
            st.music = str(data["music"])
        if "laser" in data:
            if data["laser"] and not data.get("confirm_above_heads"):
                raise HTTPException(400, "Confirm the lasers are mounted above head height first")
            st.laser = bool(data["laser"])
        if data.get("fog_now"):
            engine.fog_now()
        if data.get("next_scene") and engine.scene:
            engine.scene = None     # the next tick picks a fresh scene
        engine.save_settings()
        return {"ok": True, "settings": vars(st)}

    @app.post("/api/audio")
    def set_audio(data: dict = Body(...)):
        if engine is None:
            raise HTTPException(400, "The live engine isn't running")
        from .engine.audio import AudioInput
        old = engine.music_sources.get("audio")
        if old:
            old.stop()
        src = AudioInput(data.get("device"))
        src.start()
        engine.music_sources["audio"] = src
        return {"ok": True, "audio": src.describe()}

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        host = sock.client.host if sock.client else None
        if not remote.permits(host):
            await sock.close(code=1008)
            return
        await sock.accept()
        try:
            while True:
                if not remote.permits(host):        # access was switched off
                    await sock.close(code=1008)
                    return
                frames = show.frames
                await sock.send_json({
                    "t": "frame",
                    "frames": {str(u): base64.b64encode(f).decode() for u, f in frames.items()},
                    "source": show.source.describe(),
                    "killed": show.killed,
                    "master": show.master,
                    "health": show.health(),
                    "outputs": [o.describe() for o in show.outputs],
                })
                await asyncio.sleep(1 / 25)
        except (WebSocketDisconnect, RuntimeError):
            pass

    return app

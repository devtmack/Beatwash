# SPDX-License-Identifier: GPL-3.0-or-later
"""Local web server: the control page, a JSON API, and a WebSocket stream of DMX frames.

The page draws the stage by decoding the exact frames the cable gets, using the same
profiles, so what you see in the simulator is what the lights receive.
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Body, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .catalog import Catalog, profile_key
from .console import ConsoleHub
from .fixtures import parse_profile
from .outputs import list_serial_ports
from .patch import Patch, PatchedFixture
from .remote import TOKEN_COOKIE, TOKEN_DAYS, RemoteAccess, device_name, is_local
from .show import Idle, Show, TestPattern

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


PAIR_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Pair with Beatwash</title>
<link rel="stylesheet" href="/web/tokens.css"><link rel="icon" href="/web/icon.svg">
<style>
body{margin:0;padding:var(--bw-6) var(--bw-4)}main{max-width:30em}
h1{font-weight:300;font-size:var(--bw-fs-title);margin:0 0 var(--bw-3)}p{color:var(--bw-dim);margin:0 0 var(--bw-4)}
form{display:flex;gap:var(--bw-2);flex-wrap:wrap}
input{font:300 28px/1 var(--bw-font);letter-spacing:.3em;width:7.5em;min-height:var(--bw-key-h);padding:0 var(--bw-3);
border-radius:var(--bw-radius);border:1px solid var(--bw-faint);background:var(--bw-key-lo);color:var(--bw-text)}
button{font:300 var(--bw-fs-key)/1 var(--bw-font);text-transform:uppercase;min-height:var(--bw-key-h);padding:0 var(--bw-4);
border-radius:var(--bw-radius);border:0;background:var(--bw-blue);color:var(--bw-text)}
#msg{min-height:1.5em;margin-top:var(--bw-3)}#msg.err{color:var(--bw-red)}
</style>
<body class="bw"><main><h1>Pair this device with Beatwash</h1>
<p>On the laptop running Beatwash, open Live, then More settings, Tablets and phones, and press <b>Pair a device</b>.
Then scan the code with this device's camera, or type the 6-digit PIN here.</p>
<form id="f"><input id="pin" inputmode="numeric" autocomplete="one-time-code" maxlength="6" pattern="[0-9]{6}"
 placeholder="PIN" aria-label="6-digit PIN" required><button>Pair</button></form>
<p id="msg" role="status"></p></main>
<script>
(function () {
  var msg = document.getElementById("msg");
  function pair(body) {
    msg.className = ""; msg.textContent = "Pairing...";
    fetch("/api/pair", {method: "POST", headers: {"Content-Type": "application/json"}, credentials: "same-origin",
                        body: JSON.stringify(body)})
      .then(function (r) { return r.json().then(function (j) { return [r.ok, j]; }); })
      .then(function (a) {
        if (a[0]) { msg.textContent = "Paired. Opening the console..."; location.replace("/console"); return; }
        msg.className = "err"; msg.textContent = a[1].detail || "That didn't work.";
      })
      .catch(function () { msg.className = "err"; msg.textContent = "Can't reach the laptop. Check the Wi-Fi."; });
  }
  var code = location.hash.slice(1);
  if (code) { history.replaceState(null, "", "/pair"); pair({code: code}); }
  document.getElementById("f").onsubmit = function (e) {
    e.preventDefault(); pair({pin: document.getElementById("pin").value});
  };
})();
</script></html>"""

# Open to devices that aren't paired: the pairing page and what it needs to draw itself.
PAIRING_PATHS = ("/pair", "/api/pair", "/web/tokens.css", "/web/icon.svg")
CHANGES = ("POST", "PUT", "PATCH", "DELETE")
NOT_PAIRED = "This device isn't paired with Beatwash"
LOCKED = "Remote control is locked on the laptop. Only Kill works."
WS_NOT_PAIRED = 4401          # close code: the page should go to /pair
WS_MAX_BYTES = 64 * 1024     # uvicorn drops any WebSocket frame bigger than this
CONSOLE_MAX_MESSAGE = 4096   # a console message is a few dozen bytes; anything near this is junk


def _token(conn) -> Optional[str]:
    return conn.cookies.get(TOKEN_COOKIE)


def _same_origin(conn) -> bool:
    """Refuse other websites driving Beatwash from a browser (cross-site requests and
    WebSockets carry an Origin that doesn't match the Host)."""
    origin = conn.headers.get("origin")
    if not origin or origin == "null":
        return origin is None
    return origin.split("://", 1)[-1].rstrip("/") == conn.headers.get("host", "")


def create_app(show: Show, user_profile_dir: Path, extra_sources: Optional[dict] = None, engine=None,
               catalog: Optional[Catalog] = None, remote: Optional[RemoteAccess] = None, midi=None,
               venues=None, setup=None, updater=None) -> FastAPI:
    app = FastAPI(title="Beatwash", docs_url=None, redoc_url=None)
    remote = remote or RemoteAccess(None, listening_on_network=False, announce=False)

    @app.middleware("http")
    async def only_paired_devices(request: Request, call_next):
        host = request.client.host if request.client else None
        path = request.url.path
        changes = request.method in CHANGES
        if changes and not _same_origin(request):
            return JSONResponse({"detail": "Requests from other websites aren't accepted"}, status_code=403)
        if path in PAIRING_PATHS or path.startswith("/web/fonts/"):
            return await call_next(request)
        token = _token(request)
        if not remote.permits(host, token):
            if path.startswith("/api/") or path.startswith("/ws"):
                return JSONResponse({"detail": NOT_PAIRED}, status_code=401)
            return RedirectResponse("/pair", status_code=303)
        if changes and path != "/api/kill" and not remote.may_change(host, token):
            return JSONResponse({"detail": LOCKED}, status_code=403)
        return await call_next(request)
    catalog = catalog or Catalog()
    hub = ConsoleHub(engine)
    app.state.console = hub
    routing_lock = threading.Lock()
    routing = show.routing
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
            "outputs": show.describe_outputs(),
            "source": show.source.describe(),
            "sources": list(sources),
            "killed": show.killed,
            "preview_only": show.preview_only,
            "master": show.master,
            "health": show.health(),
            "identify": show.identify,
            "agent": show.agent.summary(),
            "ports": list_serial_ports(),
            "engine": engine_info(),
            "lasers": lasers(),
        }

    def lasers():
        from .fixtures import LASER_KEY
        from .laser import laser_control
        from .render import _off_value
        out = []
        for f in show.patch.fixtures:
            try:
                prof = show.library.get(f.profile)
                if prof.laser_part:
                    # A GigBAR's built-in laser: a steady colour during drops once armed.
                    mode = f.channels(show.library)
                    safe = prof.part_mode_safe(mode)
                    idx = next((i for i, c in enumerate(mode.channels) if LASER_KEY.search(c.key)), None)
                    out.append({"id": f.id, "name": f.name, "ok": safe and idx is not None,
                                "detail": "Built-in laser" if safe else "Built-in laser (auto-show mode: held dark)",
                                "index": idx, "off": _off_value(mode.channels[idx]) if idx is not None else None})
                    continue
                if prof.hazard != "laser":
                    continue
                ctl = laser_control(f.channels(show.library))
            except KeyError:
                continue
            out.append({"id": f.id, "name": f.name, "ok": ctl is not None,
                        "detail": f"{ctl.channel}: {ctl.detail}" if ctl else "",
                        # lets the Stage view tell from the frame whether the laser is running
                        "index": ctl.index if ctl else None, "off": ctl.off if ctl else None})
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
                        for e in LIBRARY.values() if not e.key.startswith("user_")],
        }

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/console")
    def console_page():
        return FileResponse(WEB_DIR / "console.html")

    @app.get("/midi")
    def midi_page():
        return FileResponse(WEB_DIR / "midi.html")

    @app.get("/outputs")
    def outputs_page():
        return FileResponse(WEB_DIR / "outputs.html")

    @app.get("/venues")
    def venues_page():
        return FileResponse(WEB_DIR / "venues.html")

    @app.get("/cues")
    def cues_page():
        return FileResponse(WEB_DIR / "cues.html")

    app.mount("/web", StaticFiles(directory=WEB_DIR), name="web")

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json")

    def laptop_only(request: Request) -> None:
        if not is_local(request.client.host if request.client else None):
            raise HTTPException(403, "Only the laptop can do that")

    @app.get("/api/remote")
    def get_remote(request: Request):
        return remote.describe(local=is_local(request.client.host if request.client else None))

    @app.post("/api/remote")
    def set_remote(request: Request, data: dict = Body(...)):
        laptop_only(request)
        if "locked" in data:
            remote.set_locked(bool(data["locked"]))
        return remote.describe()

    @app.post("/api/remote/pairing")
    def set_pairing(request: Request, data: dict = Body(...)):
        laptop_only(request)
        if data.get("on", True):
            remote.start_pairing()
        else:
            remote.cancel_pairing()
        return remote.describe()

    @app.post("/api/remote/revoke")
    def revoke_device(request: Request, data: dict = Body(...)):
        laptop_only(request)
        if not remote.revoke(str(data.get("id", ""))):
            raise HTTPException(404, "No such device")
        return remote.describe()

    @app.get("/pair")
    def pair_page():
        return HTMLResponse(PAIR_PAGE, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    @app.post("/api/pair")
    def pair(request: Request, data: dict = Body(...)):
        token = remote.pair(code=str(data.get("code") or ""), pin=str(data.get("pin") or ""),
                            name=device_name(request.headers.get("user-agent", "")))
        if token is None:
            raise HTTPException(403, "That code didn't work. On the laptop, press Pair a device for a new one.")
        r = JSONResponse({"ok": True})
        r.set_cookie(TOKEN_COOKIE, token, max_age=TOKEN_DAYS * 86400, httponly=True, samesite="strict")
        return r

    def need_midi():
        if midi is None:
            raise HTTPException(400, "MIDI isn't running")
        return midi

    @app.get("/api/midi")
    def get_midi():
        return need_midi().describe()

    @app.put("/api/midi/preset")
    def midi_preset(data: dict = Body(...)):
        try:
            need_midi().set_preset(str(data.get("port", "")), str(data.get("preset", "")))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return midi.describe()

    @app.post("/api/midi/learn")
    def midi_learn(data: dict = Body(...)):
        try:
            need_midi().learn(data.get("action"))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return midi.describe()

    @app.post("/api/midi/unmap")
    def midi_unmap(data: dict = Body(...)):
        need_midi().unmap(str(data.get("key", "")))
        return midi.describe()

    @app.post("/api/midi/clear")
    def midi_clear():
        need_midi().clear()
        return midi.describe()

    def need_venues():
        if venues is None:
            raise HTTPException(400, "Venue profiles aren't available")
        return venues

    def venue_call(fn, *args):
        try:
            return fn(*args)
        except KeyError:
            raise HTTPException(404, "No such venue") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/venues")
    def list_venues():
        return need_venues().describe()

    @app.post("/api/venues")
    def save_venue(data: dict = Body(...)):
        v = need_venues()
        vid = venue_call(v.save_current, str(data.get("name") or ""), str(data.get("id", "") or ""))
        return {**v.describe(), "id": vid}

    @app.post("/api/venues/import")
    def import_venue(data: dict = Body(...)):
        v = need_venues()
        vid = venue_call(v.import_, data)
        return {**v.describe(), "id": vid}

    @app.post("/api/venues/{vid}/load")
    def load_venue(vid: str):
        v = need_venues()
        venue_call(v.load, vid)
        return {**v.describe(), "id": vid}

    @app.post("/api/venues/{vid}/duplicate")
    def duplicate_venue(vid: str, data: dict = Body(default={})):
        v = need_venues()
        new = venue_call(v.duplicate, vid, str((data or {}).get("name", "") or ""))
        return {**v.describe(), "id": new}

    @app.put("/api/venues/{vid}")
    def rename_venue(vid: str, data: dict = Body(...)):
        v = need_venues()
        venue_call(v.rename, vid, data.get("name", ""))
        return {**v.describe(), "id": vid}

    @app.delete("/api/venues/{vid}")
    def delete_venue(vid: str):
        v = need_venues()
        venue_call(v.delete, vid)
        return v.describe()

    @app.get("/api/venues/{vid}/export")
    def export_venue(vid: str):
        data = venue_call(need_venues().export, vid)
        return JSONResponse(data, headers={
            "Content-Disposition": f'attachment; filename="{vid}.beatwash-venue.json"'})

    # ------------------------------------------------------------------ manual cues
    def need_cues():
        cues = getattr(engine, "manual", None) if engine is not None else None
        if cues is None:
            raise HTTPException(400, "Manual cues need the live engine")
        return cues

    def cues_state() -> dict:
        cues = need_cues()
        lib = show.library
        fixtures = []
        for f in show.patch.ordered():
            try:
                hz = lib.get(f.profile).hazard
            except KeyError:
                hz = "unknown"
            fixtures.append({"id": f.id, "name": f.name, "groups": list(f.groups), "hazard": hz})
        return {**cues.describe(), "groups": show.patch.groups(), "fixtures": fixtures,
                "killed": show.killed, "source": show.source.name}

    def cue_call(fn, *args):
        try:
            fn(*args)
        except KeyError:
            raise HTTPException(404, "No such cue or playback") from None
        except (TypeError, ValueError) as e:
            raise HTTPException(400, str(e)) from e
        return cues_state()

    @app.get("/api/cues")
    def get_cues():
        return cues_state()

    @app.post("/api/cues")
    def record_cue(data: dict = Body(...)):
        cues = need_cues()
        groups = data.get("groups") or None
        if groups is not None and not isinstance(groups, list):
            raise HTTPException(400, "groups must be a list of group names")
        return cue_call(cues.record, show, engine, data.get("name", ""), groups, data.get("tag", "blue"),
                        data.get("fade", 1.0), data.get("delay", 0.0))

    @app.put("/api/cues/modes")
    def cue_mode(data: dict = Body(...)):
        return cue_call(need_cues().set_mode, str(data.get("group", "")), data.get("mode"))

    @app.post("/api/cues/release-all")
    def release_all_cues():
        return cue_call(need_cues().release_all)

    @app.post("/api/cues/{cid}/update")
    def update_cue(cid: str, data: dict = Body(default={})):
        groups = (data or {}).get("groups") or None
        return cue_call(need_cues().record, show, engine, "", groups, "blue", 0, 0, cid)

    @app.put("/api/cues/{cid}")
    def edit_cue(cid: str, data: dict = Body(...)):
        return cue_call(need_cues().edit, cid, data)

    @app.delete("/api/cues/{cid}")
    def delete_cue(cid: str):
        return cue_call(need_cues().delete, cid)

    @app.put("/api/playbacks/{n}")
    def configure_playback(n: int, data: dict = Body(...)):
        return cue_call(need_cues().configure, n, data)

    @app.post("/api/playbacks/{n}/{action}")
    def playback_action(n: int, action: str, data: dict = Body(default={})):
        cues = need_cues()
        data = data or {}
        if action == "fader":
            return cue_call(cues.set_fader, n, data.get("value", 0.0))
        if action == "goto":
            return cue_call(cues.goto, n, str(data.get("cue", "")))
        if action not in ("go", "back", "pause", "release"):
            raise HTTPException(400, f"Unknown playback action {action!r}")
        return cue_call(getattr(cues, action), n)

    @app.put("/api/timeline")
    def timeline_switch(data: dict = Body(...)):
        return cue_call(need_cues().set_timeline_on, bool(data.get("on")))

    @app.post("/api/timeline")
    def timeline_add(data: dict = Body(...)):
        return cue_call(need_cues().add_entry, data)

    @app.delete("/api/timeline/{index}")
    def timeline_delete(index: int):
        return cue_call(need_cues().delete_entry, index)

    if updater is not None:
        add_update_routes(app, show, updater)

    if setup is not None:
        from .setup_api import add_routes as add_setup_routes
        add_setup_routes(app, show, flow=setup, catalog=catalog, user_profile_dir=user_profile_dir,
                         engine=engine, venues=venues)

    @app.get("/api/state")
    def get_state():
        return state()

    def output_state():
        if routing is None:
            raise HTTPException(503, "Output routing is unavailable")
        return {"routing": show.patch.output_routing,
                "universes": show.patch.universes(), "serial_ports": list_serial_ports(),
                "nodes": routing.discovery.nodes(), "discovery_error": routing.discovery.error,
                "killed": show.killed, **routing.describe()}

    @app.get("/api/outputs")
    def get_outputs():
        with routing_lock:
            return output_state()

    @app.put("/api/outputs")
    def put_outputs(data: dict = Body(...)):
        if routing is None:
            raise HTTPException(503, "Output routing is unavailable")
        if "routing" not in data:
            raise HTTPException(400, "Send a routing object or null for automatic USB")
        with routing_lock:
            try:
                show.save_routing(data["routing"])
            except (TypeError, ValueError) as e:
                raise HTTPException(400, str(e)) from e
            return output_state()

    @app.post("/api/outputs/discover")
    def discover_artnet():
        if routing is None:
            raise HTTPException(503, "Output routing is unavailable")
        routing.discovery.request()
        return {"ok": True}

    @app.put("/api/patch")
    def put_patch(data: dict = Body(...)):
        if "stage" not in data:          # the Patch table sends fixtures only
            data = {**data, "stage": show.patch.stage}
        if "positions" not in data:      # nor does the Stage view, unless it saved a position
            data = {**data, "positions": show.patch.positions}
        try:
            patch = Patch.from_dict(data)
        except (TypeError, ValueError) as e:
            raise HTTPException(400, f"Bad fixture data: {e}") from e
        issues = patch.validate(show.library)
        if issues:
            return JSONResponse({"ok": False, "issues": [vars(i) for i in issues]}, status_code=422)
        show.set_patch(patch, preserve_routing=True)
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
            raise HTTPException(404, f"No fixture {id!r} in the library") from None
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
                raise HTTPException(400, f"No fixture {data['catalog']!r} in the library") from None
            except Exception as e:
                raise HTTPException(400, f"That fixture didn't load: {e}") from e
        try:
            profile = lib.get(data["profile"])
            mode = profile.mode(data.get("mode"))
        except (KeyError, TypeError) as e:
            raise HTTPException(400, f"Unknown fixture type or mode: {e}") from e
        try:
            count, universe = int(data.get("count", 1)), int(data.get("universe", 1))
            if data.get("address"):
                int(data["address"])
        except (TypeError, ValueError):
            raise HTTPException(400, "Count, universe and address must be whole numbers") from None
        if not 1 <= count <= 512:
            raise HTTPException(400, "Add between 1 and 512 fixtures at a time")
        patch = Patch.from_dict(show.patch.to_dict())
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
        show.set_patch(patch, preserve_routing=True)
        return {"ok": True, "added": added, **state()}

    @app.post("/api/fixtures/{fid}/swap")
    def swap_fixture(fid: str, data: dict = Body(...)):
        """Put another model (or mode) in a fixture's place. Its id, name, address, place on
        the stage, groups and aim stay, and cues keep working (they store looks, not channels).
        A bigger footprint that would run into the next fixture is refused with a warning."""
        lib = show.library
        patch = Patch.from_dict(show.patch.to_dict())
        f = next((x for x in patch.fixtures if x.id == fid), None)
        if f is None:
            raise HTTPException(404, "No such fixture")
        if data.get("catalog"):
            try:
                data["profile"] = catalog.install(lib, data["catalog"], user_profile_dir)
            except KeyError:
                raise HTTPException(400, f"No fixture {data['catalog']!r} in the library") from None
            except Exception as e:
                raise HTTPException(400, f"That fixture didn't load: {e}") from e
        try:
            profile = lib.get(data["profile"])
            mode = profile.mode(data.get("mode"))
        except (KeyError, TypeError) as e:
            raise HTTPException(400, f"Unknown fixture type or mode: {e}") from e
        f.profile, f.mode = profile.key, mode.name
        issues = swap_issues(patch, f, mode.footprint)
        if issues:
            return JSONResponse({"ok": False, "issues": issues}, status_code=422)
        show.set_patch(patch, preserve_routing=True)
        return {"ok": True, **state()}

    def swap_issues(patch: Patch, f: PatchedFixture, footprint: int) -> List[dict]:
        end = f.address + footprint - 1
        if end > 512:
            return [{"fixture_id": f.id, "message": f"{f.name} would need channels {f.address}-{end}, past 512. "
                     "Pick a smaller mode or move it first."}]
        hit = []
        for other in patch.fixtures:
            if other.id == f.id or other.universe != f.universe:
                continue
            try:
                n = other.channels(show.library).footprint
            except KeyError:
                continue
            if other.address <= end and f.address <= other.address + n - 1:
                hit.append(other.name)
        if hit:
            return [{"fixture_id": f.id, "message": f"{f.name} would need channels {f.address}-{end}, which overlaps "
                     f"{', '.join(hit)}. Move {'it' if len(hit) == 1 else 'them'} or pick a smaller mode first."}]
        return [vars(i) for i in patch.validate(show.library)]

    @app.delete("/api/fixtures/{fid}")
    def remove_fixture(fid: str):
        patch = Patch.from_dict(show.patch.to_dict())
        patch.fixtures = [f for f in patch.fixtures if f.id != fid]
        show.set_patch(patch, preserve_routing=True)
        return {"ok": True, **state()}

    @app.post("/api/profiles")
    def add_profile(data: dict = Body(...)):
        key = profile_key(str(data.get("key") or ""))
        if not key or "profile" not in data:
            raise HTTPException(400, "Send a key and an Open Fixture Library style profile")
        try:
            show.library.add(key, data["profile"], user_profile_dir)
        except Exception as e:
            raise HTTPException(400, f"That profile didn't load: {e}") from e
        return {"ok": True, **state()}

    @app.post("/api/source")
    def set_source(data: dict = Body(...)):
        name = data.get("name")
        if name not in sources:
            raise HTTPException(400, f"Unknown source {name!r}")
        show.set_source(sources[name]())
        return {"ok": True, **state()}

    @app.post("/api/kill")
    def kill(request: Request, data: dict = Body(...)):
        on = bool(data.get("on", True))
        if not on and not remote.may_change(request.client.host if request.client else None, _token(request)):
            raise HTTPException(403, LOCKED)          # a paired device can always kill, but not undo it
        show.killed = on
        return {"ok": True, "killed": show.killed}

    @app.post("/api/preview")
    def preview(data: dict = Body(...)):
        show.preview_only = bool(data.get("on", True))
        return {"ok": True, "preview_only": show.preview_only}

    @app.post("/api/master")
    def master(data: dict = Body(...)):
        show.master = max(0.0, min(1.0, float(data.get("value", 1.0))))
        return {"ok": True, "master": show.master}

    @app.post("/api/identify")
    def identify(data: dict = Body(...)):
        show.identify = data.get("id") or None
        return {"ok": True, "identify": show.identify}

    @app.get("/api/agent")
    def agent_status(fixture: str = ""):
        """Readback for AI agents and scripts: what the rig gets and why. docs/agent-control.md."""
        from .agent import readback
        return readback(show, engine, fixture)

    @app.post("/api/agent")
    def agent_command(request: Request, data: dict = Body(...)):
        """One agent command. Only the laptop drives the rig this way; any device that may
        change things can hand the lights back ("release"), as the Live banner does."""
        from .agent import command
        host = request.client.host if request.client else None
        if data.get("do") not in ("release", "status") and not is_local(host):
            raise HTTPException(403, "Agent control works only on the laptop running Beatwash")
        try:
            return command(show, engine, data, who="" if is_local(host) else device_name(request.headers.get("user-agent", "")))
        except (KeyError, TypeError, ValueError) as e:
            raise HTTPException(400, str(e).strip("'\"")) from e

    @app.post("/api/engine")
    def set_engine(data: dict = Body(...)):
        if engine is None:
            raise HTTPException(400, "The live engine isn't running")
        from .controls import change_engine
        try:
            settings = change_engine(engine, data)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True, "settings": settings}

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

    @app.get("/api/rekordbox")
    def rekordbox_status():
        src = engine.music_sources.get("rekordbox") if engine is not None else None
        if src is None:
            raise HTTPException(404, "The rekordbox source isn't available")
        return src.describe()

    @app.post("/api/rekordbox")
    def rekordbox_switch(data: dict = Body(...)):
        """{"enabled": true|false}: the opt-in switch for reading rekordbox on this computer."""
        src = engine.music_sources.get("rekordbox") if engine is not None else None
        if src is None:
            raise HTTPException(404, "The rekordbox source isn't available")
        if "enabled" in data:
            src.set_enabled(bool(data["enabled"]))
        return src.describe()

    def recordings_state() -> dict:
        from .engine.recorder import list_recordings
        rec = getattr(engine, "recorder", None) if engine is not None else None
        play = engine.music_sources.get("recording") if engine is not None else None
        if rec is None or play is None:
            raise HTTPException(404, "Recording isn't available")
        return {"recording": rec.describe(), "replay": play.describe(), "files": list_recordings(rec.folder)}

    @app.get("/api/recordings")
    def get_recordings():
        return recordings_state()

    @app.post("/api/recordings")
    def set_recordings(data: dict = Body(...)):
        """{"record": true|false} starts or stops recording; {"play": name} picks what
        "Music from: Recording" replays ("" = the newest), from the start."""
        st = recordings_state()
        if "record" in data:
            if data["record"]:
                engine.recorder.start(time.monotonic())
            else:
                engine.recorder.stop()
        if "play" in data:
            try:
                engine.music_sources["recording"].open(str(data["play"] or ""))
            except (ValueError, OSError) as e:
                raise HTTPException(400, str(e)) from e
        return recordings_state() if data else st

    # Every open page gets the same frame message, so it is built once per tick and shared
    # rather than once per page: a laptop, an iPad and two phones cost one build, not four.
    frame_cache: dict = {"at": -1.0, "text": ""}

    def frame_text() -> str:
        now = time.monotonic()
        if now - frame_cache["at"] >= 1 / 50:
            frames = show.frames
            frame_cache["text"] = json.dumps({
                "t": "frame",
                "frames": {str(u): base64.b64encode(f).decode() for u, f in frames.items()},
                "source": show.source.describe(),
                "killed": show.killed,
                "preview_only": show.preview_only,
                "master": show.master,
                "agent": show.agent.summary(),
                "health": show.health(),
                "outputs": show.describe_outputs(),
                "midi": {"learning": midi.learning, "last": midi.last, "ports": len(midi.ports)} if midi else None,
            }, separators=(",", ":"), ensure_ascii=False)
            frame_cache["at"] = now
        return frame_cache["text"]

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        host, token = (sock.client.host if sock.client else None), _token(sock)
        if not _same_origin(sock):
            await sock.close(code=1008)
            return
        await sock.accept()                     # accept first so the page sees why it was closed
        if not remote.permits(host, token):
            await sock.close(code=WS_NOT_PAIRED)
            return
        try:
            while True:
                if not remote.permits(host, token):        # the device was revoked
                    await sock.close(code=WS_NOT_PAIRED)
                    return
                await sock.send_text(frame_text())
                await asyncio.sleep(1 / 25)
        except (WebSocketDisconnect, RuntimeError):
            pass

    # ------------------------------------------------------------------ iPad console
    def console_static() -> dict:
        from .console import COLOURS
        d = {"t": "hello", "colours": COLOURS, "engine": engine is not None}
        if engine is not None:
            from .engine import ENERGY_MODES, KEY_LOOK, LOOKS, SPEEDS
            d.update(looks=LOOKS, key_look=KEY_LOOK, energy_modes=list(ENERGY_MODES), speeds=list(SPEEDS))
        return d

    pan_seen: Dict[str, Any] = {"patch": None, "on": False}

    def has_movers() -> bool:
        """Whether anything patched pans (moving heads, and a GigBAR's heads), for the XY pad."""
        if pan_seen["patch"] is not show.patch:
            on = False
            for f in show.patch.fixtures:
                try:
                    mode = show.library.get(f.profile).mode(f.mode)
                except KeyError:
                    continue
                if any(c.role == "pan" for c in mode.channels):
                    on = True
                    break
            pan_seen.update(patch=show.patch, on=on)
        return bool(pan_seen["on"])

    def console_state(cid: int, may_change: bool = True) -> dict:
        lib = show.library
        out = getattr(engine, "last_out", {}) if engine is not None else {}
        fixtures: List[dict] = []
        groups: Dict[str, List[float]] = {}
        hazards = {"fog": False, "haze": False, "laser": False}
        for f in show.patch.ordered():
            try:
                hz = lib.get(f.profile).hazard
            except KeyError:
                hz = ""
            if hz:                      # fog and lasers have their own arm keys, not faders
                hazards[hz] = True
                continue
            st = out.get(f.id)
            lv = st.intensity if st is not None else 0.0
            if show.killed:
                lv = 0.0
            lv *= show.master
            rgb = st.color if st is not None else (0.0, 0.0, 0.0)
            fixtures.append({"id": f.id, "name": f.name, "level": round(lv, 3),
                             "rgb": "#%02x%02x%02x" % tuple(int(round(max(0.0, min(1.0, c)) * 255)) for c in rgb)})
            for g in f.groups:
                groups.setdefault(g, []).append(lv)
        cues = getattr(engine, "manual", None) if engine is not None else None
        pbs = []
        if cues is not None:
            pbs = [{"n": p["number"], "name": p["name"] or f"Playback {p['number']}", "active": p["active"],
                    "cue": p["cue_name"], "fader": p["fader"], "paused": p["paused"]}
                   for p in cues.describe()["playbacks"] if p["cues"]]
        d: Dict[str, Any] = {"t": "state", "killed": show.killed, "preview_only": show.preview_only,
             "master": show.master, "fixtures": fixtures,
             "playbacks": pbs,
             "groups": [{"name": g, "level": round(sum(v) / len(v), 3)} for g, v in groups.items()],
             "hazards": hazards, "movers": has_movers(), "source": show.source.name, "clients": hub.describe(cid), "engine": None,
             "remote_locked": not may_change}
        if engine is not None:
            e = engine.describe()
            d["engine"] = {k: e[k] for k in ("music", "music_source", "scene", "palette", "settings",
                                             "safety", "fog", "haze", "laser", "intensity")}
            mus = d["engine"]["music"] = dict(e["music"])
            mus["phrases"] = [[p["section"], p["start_beat"], p["beats"]] for p in mus.get("phrases", [])]
        return d

    def console_command(cid: int, msg: dict) -> dict:
        t = msg.get("t")
        if t == "hold":
            hub.hold(cid, str(msg.get("key", "")), bool(msg.get("on")))
            return {}
        if t == "kill":
            show.killed = bool(msg.get("on", True))
            if show.killed:
                hub.release_xy()         # Kill wins: the heads go back to the music, in the dark
            return {}
        if t == "xy":
            if show.killed:
                raise ValueError("Killed. Every light is off.")
            if msg.get("on", True):
                hub.xy(cid, msg.get("x"), msg.get("y"))
            else:
                hub.xy(cid)
            return {}
        if t == "master":
            show.master = max(0.0, min(1.0, float(msg.get("value", 1.0))))
            return {}
        if t == "pb":
            cues = getattr(engine, "manual", None) if engine is not None else None
            if cues is None:
                raise ValueError("Manual cues need the live engine")
            do = msg.get("do")
            try:
                if do == "fader":
                    cues.set_fader(msg.get("n"), float(msg.get("value", 0.0)))
                elif do in ("go", "back", "pause", "release"):
                    getattr(cues, do)(msg.get("n"))
                else:
                    raise ValueError(f"Unknown playback action {do!r}")
            except KeyError:
                raise ValueError("No such playback") from None
            return {}
        if t == "set":
            if engine is None:
                raise ValueError("The live engine isn't running")
            from .controls import change_engine
            change_engine(engine, dict(msg.get("data") or {}))
            return {}
        raise ValueError(f"Unknown message {t!r}")

    @app.websocket("/ws/console")
    async def ws_console(sock: WebSocket):
        host, token = (sock.client.host if sock.client else None), _token(sock)
        if not _same_origin(sock):
            await sock.close(code=1008)
            return
        await sock.accept()                     # accept first so the page sees why it was closed
        if not remote.permits(host, token):
            await sock.close(code=WS_NOT_PAIRED)
            return
        me = hub.join(host or "")
        await sock.send_json({**console_static(), "you": me.id})

        async def push():
            while True:
                if not remote.permits(host, token):        # the device was revoked
                    await sock.close(code=WS_NOT_PAIRED)
                    return
                hub.sweep()
                await sock.send_json(console_state(me.id, remote.may_change(host, token)))
                await asyncio.sleep(1 / 20)

        pusher = asyncio.create_task(push())
        try:
            while True:
                frame = await sock.receive()
                if frame["type"] == "websocket.disconnect":
                    break
                text = frame.get("text")
                if text is None:                          # binary frames mean nothing here
                    continue
                if len(text) > CONSOLE_MAX_MESSAGE:
                    await sock.close(code=1009)           # "message too big"
                    break
                hub.seen(me.id)
                try:
                    msg = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("t") == "ping":
                    await sock.send_json({"t": "pong", "c": msg.get("c")})
                    continue
                seq = msg.get("seq")
                if not remote.permits(host, token):
                    break
                t = msg.get("t")
                safe = ((t == "kill" and msg.get("on", True)) or (t == "hold" and not msg.get("on"))
                        or (t == "xy" and not msg.get("on", True)))
                if not safe and not remote.may_change(host, token):
                    await sock.send_json({"t": "ack", "seq": seq, "ok": False, "error": LOCKED})
                    continue
                try:
                    console_command(me.id, msg)
                    if seq is not None:
                        await sock.send_json({"t": "ack", "seq": seq, "ok": True})
                except (ValueError, TypeError) as e:
                    await sock.send_json({"t": "ack", "seq": seq, "ok": False, "error": str(e)})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            pusher.cancel()
            hub.leave(me.id)

    if engine is not None and getattr(engine, "user_effects", None) is not None:
        from .effects_api import add_routes as add_effect_routes
        add_effect_routes(app, show, engine)

    return app


def add_update_routes(app: FastAPI, show: Show, updater) -> None:
    """Is a newer Beatwash out, and (Windows build, this laptop only) install it once closed."""
    from .remote import is_local
    from .updater import lights_live

    def laptop_only(request: Request) -> None:
        if not is_local(request.client.host if request.client else None):
            raise HTTPException(403, "Updates are handled on the laptop")

    def describe() -> dict:
        return {**updater.describe(), "lights_live": lights_live(show)}

    @app.get("/api/updates")
    def get_updates():
        return describe()

    @app.post("/api/updates")
    def set_updates(request: Request, data: dict = Body(...)):
        laptop_only(request)
        if "check_on_launch" in data:
            updater.set_check_on_launch(bool(data["check_on_launch"]))
        return describe()

    @app.post("/api/updates/install")
    def install_update(request: Request, data: dict = Body(default={})):
        """Download the installer and close Beatwash so it can run. While the lights are live
        this only answers ``needs_confirm``: it never ends a show without the DJ saying so."""
        laptop_only(request)
        info = updater.describe()
        if not info["can_install"]:
            raise HTTPException(400, "This copy of Beatwash can't install updates itself")
        if lights_live(show) and data.get("confirm") is not True:
            return {**describe(), "needs_confirm": True}
        confirmed = data.get("confirm") is True

        def go() -> None:
            try:
                if updater.installer is None:
                    updater.download()
                if lights_live(show) and not confirmed:
                    return              # the show went live while downloading: ask first
                updater.install_after_exit()
            except Exception:
                pass                    # the error is in updater.state / updater.error

        if updater.state != "downloading":
            threading.Thread(target=go, name="update-install", daemon=True).start()
        return {**describe(), "needs_confirm": False}


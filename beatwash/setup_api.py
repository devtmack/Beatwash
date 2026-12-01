# SPDX-License-Identifier: GPL-3.0-or-later
"""The setup wizard's API (``/api/setup/*``), added to the app by ``server.create_app``."""

from __future__ import annotations

from pathlib import Path

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import JSONResponse

from .outputs import list_serial_ports
from .setup import SetupFlow, SetupTest, build_patch, detect_music, detect_outputs, output_routing, plan


def add_routes(app: FastAPI, show, *, flow: SetupFlow, catalog, user_profile_dir: Path, engine=None,
               venues=None) -> None:
    def describe() -> dict:
        return {**flow.describe(), "test": _test_mode()}

    def _test_mode() -> str:
        src = show.source
        return src.mode if isinstance(src, SetupTest) else ""

    def stop_test() -> None:
        src = show.source
        if isinstance(src, SetupTest):
            show.set_source(src.previous)

    def bad(e: Exception):
        raise HTTPException(400, str(e)) from e

    @app.get("/api/setup")
    def get_setup():
        return describe()

    @app.post("/api/setup")
    def move(data: dict = Body(...)):
        try:
            flow.act(str(data.get("action", "")), str(data.get("step", "") or ""), data.get("choice"))
        except ValueError as e:
            bad(e)
        if flow.step != "test" or flow.done:
            stop_test()
        return describe()

    @app.get("/api/setup/detect")
    def detect():
        return {"music": detect_music(engine),
                "outputs": detect_outputs(show.routing, list_serial_ports()),
                "routing": show.patch.output_routing}

    @app.post("/api/setup/music")
    def set_music(data: dict = Body(...)):
        """Point the engine at one music source. rekordbox needs the notice accepted first."""
        if engine is None:
            raise HTTPException(400, "The live engine isn't running")
        key = str(data.get("source", ""))
        avail = {m["key"]: m for m in detect_music(engine)}
        if key not in avail:
            raise HTTPException(400, f"Unknown music source {key!r}")
        if avail[key].get("opt_in") and not data.get("accept_notice"):
            raise HTTPException(400, "Read and accept the rekordbox notice first")
        if not avail[key]["present"]:
            raise HTTPException(400, f"{avail[key]['label']} isn't available on this laptop")
        src = engine.music_sources.get(key)
        if avail[key].get("opt_in") and hasattr(src, "set_enabled"):
            src.set_enabled(True)       # the accepted notice is the opt-in, saved like the Live switch
        from .controls import change_engine
        change_engine(engine, {"music": key})
        return {"ok": True, "music": key}

    @app.post("/api/setup/output")
    def set_output(data: dict = Body(...)):
        try:
            routing = output_routing(data)
            show.save_routing(routing)
        except (TypeError, ValueError) as e:
            bad(e)
        return {"ok": True, "routing": show.patch.output_routing}

    @app.post("/api/setup/plan")
    def make_plan(data: dict = Body(...)):
        try:
            existing = None if data.get("replace", True) else show.patch.fixtures
            return plan(data.get("items") or [], show.library, catalog, data.get("start", 1),
                        data.get("universe", 1), existing)
        except (TypeError, ValueError) as e:
            bad(e)

    @app.post("/api/setup/fixtures")
    def apply_fixtures(data: dict = Body(...)):
        """Install the planned fixtures and patch them: instead of the rig, or added to it."""
        replace = bool(data.get("replace", True))
        try:
            existing = None if replace else show.patch.fixtures
            res = plan(data.get("items") or [], show.library, catalog, data.get("start", 1),
                       data.get("universe", 1), existing)
        except (TypeError, ValueError) as e:
            bad(e)
        if res["overlaps"]:
            return JSONResponse({"ok": False, "overlaps": res["overlaps"]}, status_code=422)
        for f in res["fixtures"]:
            if f["catalog"]:
                try:
                    catalog.install(show.library, f["catalog"], user_profile_dir)
                except Exception as e:
                    raise HTTPException(400, f"That fixture didn't load: {e}") from e
        patch = build_patch(res["fixtures"], show.patch, replace)
        issues = patch.validate(show.library)
        if issues:
            return JSONResponse({"ok": False, "issues": [vars(i) for i in issues]}, status_code=422)
        show.set_patch(patch, preserve_routing=True)
        return {"ok": True, "show": show.patch.to_dict()}

    @app.post("/api/setup/test")
    def test(data: dict = Body(...)):
        """Start the colour sweep or chase ("sweep", "chase"), or stop it ("off")."""
        mode = str(data.get("mode", "off"))
        stop_test()
        if mode != "off":
            try:
                show.set_source(SetupTest(mode, show.source))
            except ValueError as e:
                bad(e)
        return describe()

    @app.post("/api/setup/finish")
    def finish(data: dict = Body(default={})):
        """Save the rig as a venue (when named), hand the rig to the live engine, and close
        the wizard for good."""
        data = data or {}
        stop_test()
        vid = ""
        name = str(data.get("name", "") or "").strip()
        if name:
            if venues is None:
                raise HTTPException(400, "Venue profiles aren't available")
            try:
                vid = venues.save_current(name)
            except (KeyError, ValueError) as e:
                bad(e)
        if engine is not None:
            show.set_source(engine)
        flow.act("finish")
        return {**describe(), "venue": vid}

    app.state.setup_flow = flow

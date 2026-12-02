# SPDX-License-Identifier: GPL-3.0-or-later
"""The effect editor's API (``/api/my-effects*``), added to the app by ``server.create_app``."""

from __future__ import annotations

import time

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import JSONResponse

from .engine.moves import PREFIX, SHAPES
from .engine.user_effects import (BASES, CHASE_DIRECTIONS, COLOR_MODES, COLOR_SOURCES, CURVES, DEFAULT_LAYER,
                                  DIRECTIONS, MAX_LAYERS, SECTIONS, BEAM, clean_effect, compile_layers)


def add_routes(app: FastAPI, show, engine) -> None:
    store = engine.user_effects

    def bad(e: Exception):
        raise HTTPException(400, str(e)) from e

    def missing(eid: str):
        raise HTTPException(404, f"No effect {eid!r}")

    def state() -> dict:
        d = engine.describe()
        return {"effects": store.list(), "groups": show.patch.groups(), "preview": d.get("preview")}

    @app.get("/api/my-effects")
    def list_effects():
        return {**state(),
                "bases": [{"key": k, **v} for k, v in BASES.items()],
                "sections": list(SECTIONS), "directions": list(DIRECTIONS),
                "chase_directions": list(CHASE_DIRECTIONS), "curves": list(CURVES),
                "color_sources": list(COLOR_SOURCES), "color_modes": list(COLOR_MODES),
                "max_layers": MAX_LAYERS, "default_layer": DEFAULT_LAYER,
                "shapes": [{"key": PREFIX + k, "name": v} for k, v in SHAPES.items()]}

    @app.post("/api/my-effects")
    def save_effect(data: dict = Body(...)):
        """Create an effect, or replace the one with the same id."""
        try:
            eff = store.save(data)
        except ValueError as e:
            bad(e)
        return {**state(), "effect": eff}

    @app.post("/api/my-effects/import")
    def import_effects(data: dict = Body(...)):
        try:
            ids = store.import_(data)
        except (TypeError, ValueError) as e:
            bad(e)
        return {**state(), "imported": ids}

    @app.get("/api/my-effects/export")
    def export_all():
        return JSONResponse(store.export(), headers={
            "Content-Disposition": 'attachment; filename="beatwash-effects.json"'})

    @app.get("/api/my-effects/{eid}/export")
    def export_one(eid: str):
        try:
            doc = store.export(eid)
        except KeyError:
            missing(eid)
        return JSONResponse(doc, headers={
            "Content-Disposition": f'attachment; filename="{eid}.beatwash-effect.json"'})

    @app.post("/api/my-effects/{eid}/duplicate")
    def duplicate(eid: str):
        try:
            eff = store.duplicate(eid)
        except KeyError:
            missing(eid)
        except ValueError as e:
            bad(e)
        return {**state(), "effect": eff}

    @app.delete("/api/my-effects/{eid}")
    def delete(eid: str):
        try:
            store.delete(eid)
        except KeyError:
            missing(eid)
        return state()

    @app.post("/api/my-effects/preview")
    def preview(data: dict = Body(...)):
        """Run an effect (saved or not) on the stage and the real output for a short while,
        or stop with {"off": true}. The editor renews it while it's open."""
        if data.get("off"):
            engine.set_preview(None, time.monotonic())
            return state()
        try:
            raw = data.get("effect")
            if isinstance(raw, dict) and not str(raw.get("name") or "").strip():
                raw = {**raw, "name": "Untitled"}
            eff = clean_effect(raw)
            layers = compile_layers(eff)
        except ValueError as e:
            bad(e)
        engine.set_preview(layers, time.monotonic(), eff["name"], eff.get("movers", ""),
                           {k: eff[k] for k in BEAM if k in eff})
        return state()

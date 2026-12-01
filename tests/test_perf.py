# SPDX-License-Identifier: GPL-3.0-or-later
"""The frame loop reports its own timing, and the per-mode render cache never changes output."""

from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path

from beatwash.fixtures import ProfileLibrary, parse_profile
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.render import LightState, render_mode, _Plan, _plan
from beatwash.show import Show

ROOT = Path(__file__).resolve().parent.parent


def test_health_reports_frame_loop_timing():
    show = Show(Patch.load(ROOT / "shows" / "tmack-rig.json"), ProfileLibrary(), [FakeOutput()])
    show.start()
    try:
        deadline = time.monotonic() + 5
        while show.health()["loop"]["fps"] == 0 and time.monotonic() < deadline:
            time.sleep(0.1)
        loop = show.health()["loop"]
    finally:
        show.stop()
    assert 30 <= loop["fps"] <= 45, loop
    assert 0 < loop["frame_ms"] <= loop["worst_ms"]


def test_render_plan_is_built_once_per_mode():
    mode = ProfileLibrary().get("shehds-par-7x18-rgbwauv").modes[0]
    st = LightState(intensity=0.7, color=(1, 0.5, 0.2), white=0.3)
    first = render_mode(mode, st)
    plan = _plan(mode)
    assert _plan(mode) is plan
    assert render_mode(mode, st) == first


def test_render_plan_matches_a_fresh_look_at_a_multipart_bar():
    data = json.loads((ROOT / "beatwash" / "catalog" / "extra" / "chauvet-dj" / "gigbar-move-plus-ils.json").read_text())
    for mode in parse_profile("gigbar", data).modes:
        cached, fresh = _plan(mode), _Plan(mode)
        for name in _Plan.__slots__:
            assert getattr(cached, name) == getattr(fresh, name), name


def test_bench_rig_is_a_valid_patch():
    spec = importlib.util.spec_from_file_location("bench", ROOT / "tools" / "bench.py")
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    patch = Patch.from_dict(bench.make_rig(48))
    assert len(patch.fixtures) == 48
    assert patch.validate(ProfileLibrary()) == []

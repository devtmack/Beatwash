# SPDX-License-Identifier: GPL-3.0-or-later
"""Preview only: the show runs on screen, the light outputs get zeros."""

from pathlib import Path

from beatwash.fixtures import ProfileLibrary
from beatwash.outputs.base import Output
from beatwash.patch import Patch
from beatwash.render import LightState
from beatwash.show import Show, Source

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"
U = 1


class Recorder(Output):
    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        self.sent = []

    def send(self, frames):
        self.sent.append({u: bytes(f) for u, f in frames.items()})


class White(Source):
    name = "white"

    def states(self, show, now):
        return {f.id: LightState(intensity=1.0, color=(1, 1, 1)) for f in show.patch.fixtures}


def make_show():
    lib = ProfileLibrary()
    patch = Patch.load(RIG)
    sim, cable = Recorder("simulated"), Recorder("usb-dmx")
    show = Show(patch, lib, [sim, cable])
    show.set_source(White())
    return show, sim, cable


def test_preview_only_sends_zeros_to_lights_but_keeps_the_preview():
    show, sim, cable = make_show()
    show.tick()
    assert any(cable.sent[-1][U]) and any(sim.sent[-1][U])
    show.preview_only = True
    assert not any(cable.sent[-1][U])          # goes dark at once, not on the next frame
    show.tick()
    assert not any(cable.sent[-1][U])
    assert any(sim.sent[-1][U]) and any(show.frames[U])   # stage view still sees the show
    show.preview_only = False
    show.tick()
    assert any(cable.sent[-1][U])


def test_kill_still_zeroes_the_preview():
    show, sim, cable = make_show()
    show.preview_only = True
    show.killed = True
    show.tick()
    assert not any(sim.sent[-1][U]) and not any(cable.sent[-1][U])

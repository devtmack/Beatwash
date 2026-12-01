"""Packet layouts, loopback routing, and a shared fail-dark frame path."""

import socket
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwash.engine.core import LiveEngine
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.outputs.artnet import POLL, artdmx_packet, artpoll_reply
from beatwash.outputs.routing import RoutingOutput, parse_routing
from beatwash.outputs.sacn import multicast_host, sacn_packet
from beatwash.patch import Patch, PatchedFixture
from beatwash.render import LightState
from beatwash.server import create_app
from beatwash.show import Show, Source
from beatwash.venues import VenueStore

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"

CID = uuid.UUID("00112233-4455-6677-8899-aabbccddeeff")
ROUTES = {"routes": [
    {"kind": "usb-dmx", "universe": 2, "port": "COM7"},
    {"kind": "art-net", "universe": 2, "target": 0x1234, "host": "127.0.0.1"},
    {"kind": "sacn", "universe": 3, "target": 0x0102, "host": "127.0.0.1", "priority": 120,
     "source_name": "Rig"},
]}


def test_artnet_wire_example():
    assert POLL == bytes.fromhex("4172742d4e657400 0020 000e 00 00 0000 0000")
    assert artdmx_packet(0x1234, b"\x01\x7f\xff", 0xfe) == bytes.fromhex(
        "4172742d4e657400 0050 000e fe00 3412 0004 017fff00"
    )


def test_poll_reply_uses_source_and_merges_input_output_subscriptions():
    reply = bytearray(239)
    reply[:10] = bytes.fromhex("4172742d4e657400 0021")
    reply[10:14] = bytes((192, 0, 2, 1))
    reply[18:20] = bytes((2, 3))
    reply[44:52] = b"Rig node"
    reply[173] = 2
    reply[174:176] = bytes((0x80, 0x40))
    reply[187], reply[190], reply[211] = 6, 5, 2
    assert artpoll_reply(reply, "127.0.0.1") == {
        "host": "127.0.0.1", "name": "Rig node", "universes": [0x235, 0x236], "bind_index": 2,
    }
    assert artpoll_reply(POLL, "127.0.0.1") is None
    assert artpoll_reply(reply[:192], "127.0.0.1") is None


def test_e131_data_example():
    # Table 4-1 with a two-slot payload. The packet length is 128 bytes.
    root = "0010 0000 4153432d45312e3137000000 7070 00000004 00112233445566778899aabbccddeeff"
    framing = "705a 00000002 526967" + "00" * 61 + " 78 0000 7f 00 0102"
    dmp = "700d 02 a1 0000 0001 0003 00 0180"
    assert sacn_packet(0x0102, b"\x01\x80", CID, "Rig", 120, 127) == bytes.fromhex(root + framing + dmp)
    assert multicast_host(0x0102) == "239.255.1.2"
    frame = sacn_packet(1, bytes(512), CID, "é" * 40, terminated=True)
    assert len(frame) == 638 and frame[112] == 0x40 and frame[115:117] == b"\x72\x0b"
    assert frame[44:108].rstrip(b"\x00").decode() == "é" * 31


def test_routes_persist_and_survive_patch_edit(tmp_path):
    patch_path = tmp_path / "show.json"
    patch = Patch(output_routing=ROUTES)
    patch.save(patch_path)
    assert Patch.load(patch_path).output_routing == ROUTES
    sim = RoutingOutput(patch.output_routing, sim=True)
    show = Show(patch, ProfileLibrary(), [FakeOutput(), sim], show_path=patch_path)
    client = TestClient(create_app(show, tmp_path / "profiles"))
    assert client.get("/outputs").status_code == 200
    assert all(not route["active"] for route in client.get("/api/outputs").json()["routes"])
    assert client.put("/api/patch", json={"name": "Renamed", "fixtures": []}).status_code == 200
    assert Patch.load(patch_path).output_routing == ROUTES
    assert client.put("/api/outputs", json={"routing": {"routes": [ROUTES["routes"][1]] * 2}}).status_code == 400
    assert Patch.load(patch_path).output_routing == ROUTES
    assert client.put("/api/outputs", json={"routing": {"routes": []}}).status_code == 200
    assert Patch.load(patch_path).output_routing == {"routes": []}
    assert client.put("/api/outputs", json={"routing": None}).status_code == 200
    assert Patch.load(patch_path).output_routing is None
    assert client.post("/api/outputs/discover").status_code == 200
    with pytest.raises(ValueError):
        parse_routing({"routes": [{"kind": "art-net", "universe": 1, "target": 32768, "host": "127.0.0.1"}]})


def test_venue_load_switches_routes_through_show(tmp_path):
    routing = RoutingOutput(None, sim=True)
    show = Show(Patch(), ProfileLibrary(), [routing])
    venues = VenueStore(tmp_path, show)
    default = venues.save_current("Default")
    show.save_routing(ROUTES)
    configured = venues.save_current("Configured")
    venues.load(default)
    assert show.patch.output_routing is None
    assert routing.describe()["routes"] == []
    venues.load(configured)
    assert show.patch.output_routing == ROUTES
    assert len(routing.describe()["routes"]) == 3


def read_matching_udp(receiver, predicate):
    end = time.monotonic() + 2
    while time.monotonic() < end:
        packet, address = receiver.recvfrom(1024)
        if predicate(packet):
            assert address[0] == "127.0.0.1"
            return packet
    pytest.fail("Expected loopback packet was not delivered")


def test_routing_loopback_blackout_kill_and_shutdown():
    class Pattern(Source):
        def states(self, show, now):
            return {"a": LightState(1.0, (1, 0, 0)), "b": LightState(1.0, (0, 1, 0))}

    class WiredMirror(FakeOutput):
        kind = "usb-dmx"

        def send(self, frames):
            super().send({2: frames.get(2, bytes(512))})

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as art, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as acn:
        for receiver in (art, acn):
            receiver.bind(("127.0.0.1", 0))
            receiver.settimeout(2)
        routing = RoutingOutput(ROUTES)
        wired = WiredMirror()
        for route, output in list(routing._routes.items()):
            if route.kind == "usb-dmx":
                routing._routes[route] = wired
            else:
                output.port = (art if route.kind == "art-net" else acn).getsockname()[1]
        dark = [False]
        patch = Patch([PatchedFixture("a", "A", "generic-rgb", "3ch", 2, 1),
                       PatchedFixture("b", "B", "generic-rgb", "3ch", 3, 1)])
        show = Show(patch, ProfileLibrary(), [FakeOutput(), routing], blackout=lambda: dark[0])
        show.set_source(Pattern())
        # Start the senders without enabling LAN discovery in this loopback test.
        routing.discovery.active = False
        routing.start()
        try:
            show.tick()
            packet = read_matching_udp(art, lambda p: p[18:21] == b"\xff\x00\x00")
            assert packet[14:18] == bytes.fromhex("3412 0200")
            assert wired.last[2] == packet[18:]
            packet = read_matching_udp(acn, lambda p: p[126:129] == b"\x00\xff\x00")
            assert packet[113:115] == b"\x01\x02" and packet[108] == 120

            dark[0] = True
            show.tick()
            assert wired.last[2] == bytes(512)
            read_matching_udp(art, lambda p: p[18:] == bytes(512))
            read_matching_udp(acn, lambda p: not any(p[126:]))

            dark[0] = False
            show.tick()
            assert any(wired.last[2])
            show.killed = True   # publication does not need a later show tick
            assert wired.last[2] == bytes(512)
            assert not any(show.frames[3])
            read_matching_udp(art, lambda p: p[18:] == bytes(512))
        finally:
            show.stop()
        read_matching_udp(art, lambda p: p[18:] == bytes(512))
        for _ in range(3):
            packet = read_matching_udp(acn, lambda p: p[112] & 0x40)
            assert not any(packet[126:])


def test_unhandled_live_engine_error_falls_back_to_the_calm_wash():
    class BrokenLive(LiveEngine):
        def states(self, show, now):
            raise RuntimeError("broken music input")

    # An unattended room must not go dark (or freeze on a strobe) because of a bug: the
    # show falls back to SAFE_LOOK, a calm warm wash with no strobe, fog or laser.
    fake = FakeOutput()
    show = Show(Patch.load(RIG), ProfileLibrary(), [fake])
    show.set_source(BrokenLive({}))
    show.tick()
    assert any(fake.last[1]), "the wash should be lit"
    assert show.source_errors == 1
    show.killed = True
    show.tick()
    assert not any(fake.last[1]), "Kill still wins over the fallback"


def test_kill_clears_nonzero_profile_defaults_before_output(tmp_path):
    library = ProfileLibrary()
    library.add("custom", {
        "name": "Custom wash",
        "availableChannels": {"Program": {"defaultValue": 80, "capability": {"type": "NoFunction"}}},
        "modes": [{"name": "1 channel", "shortName": "1ch", "channels": ["Program"]}],
    }, tmp_path)
    patch = Patch([PatchedFixture("a", "A", "custom", "1ch", 1, 1)])
    fake = FakeOutput()
    show = Show(patch, library, [fake])
    show.tick()
    assert fake.last[1][0] == 80
    show.killed = True
    assert fake.last == {1: bytes(512)}


def test_kill_does_not_wait_for_a_slow_source():
    entered, release = threading.Event(), threading.Event()

    class Stalled(Source):
        def states(self, show, now):
            entered.set()
            release.wait(2)
            return {"a": LightState(1.0, (1, 0, 0))}

    patch = Patch([PatchedFixture("a", "A", "generic-rgb", "3ch", 1, 1)])
    output = FakeOutput()
    show = Show(patch, ProfileLibrary(), [output])
    show.set_source(Stalled())
    tick = threading.Thread(target=show.tick)
    tick.start()
    try:
        assert entered.wait(1)
        show.killed = True
        assert tick.is_alive()
        assert output.last == {1: bytes(512)}
    finally:
        release.set()
        tick.join(2)
    assert output.last == {1: bytes(512)}

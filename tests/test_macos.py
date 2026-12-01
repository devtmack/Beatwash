"""The macOS bits that can be checked on any OS: where settings live, keeping the Mac
awake, the USB-DMX port list, and rekordbox left out."""

import sys
from pathlib import Path
from types import SimpleNamespace

from beatwash import system
from beatwash.outputs import opendmx


def test_settings_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert system.app_data_base() == tmp_path              # tests and Windows
    monkeypatch.delenv("APPDATA")
    monkeypatch.setattr(sys, "platform", "darwin")
    assert system.app_data_base() == Path.home() / "Library" / "Application Support"
    monkeypatch.setattr(sys, "platform", "linux")
    assert system.app_data_base() == Path.home() / ".config"


def test_keep_awake_on_a_mac_runs_caffeinate_tied_to_us(monkeypatch):
    started, stopped = [], []

    class Proc:
        def __init__(self, args, **kw):
            started.append(args)

        def terminate(self):
            stopped.append(True)

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(system.subprocess, "Popen", Proc)
    assert system.keep_awake(True)
    assert started[0][0] == "caffeinate" and "-w" in started[0]
    assert system.keep_awake(False) and stopped == [True]


def test_mac_serial_ports_use_cu_devices(monkeypatch):
    ports = [SimpleNamespace(device="/dev/tty.usbserial-A10", description="FT232R USB UART", vid=0x0403, serial_number="A10"),
             SimpleNamespace(device="/dev/cu.usbserial-A10", description="FT232R USB UART", vid=0x0403, serial_number="A10"),
             SimpleNamespace(device="/dev/cu.Bluetooth-Incoming-Port", description="n/a", vid=None, serial_number=None)]
    import serial.tools.list_ports as lp
    monkeypatch.setattr(lp, "comports", lambda: ports)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert opendmx.find_dmx_port() == "/dev/cu.usbserial-A10"
    assert all(not p["device"].startswith("/dev/tty.") for p in opendmx.list_serial_ports())

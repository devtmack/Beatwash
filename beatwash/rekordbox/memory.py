# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only access to another process's memory.

``ProcessMemory`` is what the rest of the reader works against. ``WindowsProcess`` is the
real one: it opens rekordbox.exe with PROCESS_VM_READ and PROCESS_QUERY_INFORMATION only,
so the handle cannot write to rekordbox or change it in any way. There is no write method
anywhere in this package. ``beatwash.rekordbox.sim`` provides a synthetic process for tests.
"""

from __future__ import annotations

import struct
import sys
from dataclasses import dataclass
from typing import List, Optional, Protocol

PROCESS_NAME = "rekordbox.exe"

# Access rights requested on Windows. Read and query only: never VM_WRITE (0x20),
# VM_OPERATION (0x08), CREATE_THREAD (0x02) or ALL_ACCESS.
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
READ_ONLY_ACCESS = PROCESS_QUERY_INFORMATION | PROCESS_VM_READ


class MemoryReadError(Exception):
    pass


@dataclass(frozen=True)
class Region:
    base: int
    size: int
    image: bool = False      # part of the rekordbox.exe module image (static data lives here)

    @property
    def end(self) -> int:
        return self.base + self.size

    def contains(self, addr: int) -> bool:
        return self.base <= addr < self.end


class ProcessMemory(Protocol):
    pid: int
    module_base: int
    module_size: int
    exe_path: str

    def read(self, addr: int, size: int) -> bytes: ...
    def regions(self) -> List[Region]: ...
    def alive(self) -> bool: ...
    def close(self) -> None: ...


# --------------------------------------------------------------------------- typed reads
def read_u64(pm: ProcessMemory, addr: int) -> int:
    return struct.unpack("<Q", pm.read(addr, 8))[0]


def read_i64(pm: ProcessMemory, addr: int) -> int:
    return struct.unpack("<q", pm.read(addr, 8))[0]


def read_f32(pm: ProcessMemory, addr: int) -> float:
    return struct.unpack("<f", pm.read(addr, 4))[0]


def read_f64(pm: ProcessMemory, addr: int) -> float:
    return struct.unpack("<d", pm.read(addr, 8))[0]


def read_i32(pm: ProcessMemory, addr: int) -> int:
    return struct.unpack("<i", pm.read(addr, 4))[0]


def read_cstr(pm: ProcessMemory, addr: int, maxlen: int = 520) -> str:
    raw = pm.read(addr, maxlen)
    end = raw.find(b"\x00")
    return (raw[:end] if end >= 0 else raw).decode("utf-8", "replace")


# --------------------------------------------------------------------------- Windows
def find_rekordbox_pid() -> Optional[int]:
    try:
        import psutil
    except ImportError:          # pragma: no cover - psutil is a dependency
        return None
    for p in psutil.process_iter(["name"]):
        if (p.info.get("name") or "").lower() == PROCESS_NAME:
            return p.pid
    return None


class WindowsProcess:
    """A read-only view of a running process on Windows (ReadProcessMemory)."""

    def __init__(self, pid: int):
        if sys.platform != "win32":
            raise OSError("reading rekordbox's memory needs Windows")
        import ctypes
        from ctypes import wintypes
        self._ct = ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
        k32.ReadProcessMemory.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.VirtualQueryEx.restype = ctypes.c_size_t
        k32.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        self._k32, self._psapi = k32, psapi
        self.pid = pid
        self._h = k32.OpenProcess(READ_ONLY_ACCESS, False, pid)
        if not self._h:
            raise OSError(f"could not open process {pid} for reading (error {ctypes.get_last_error()})")
        self.module_base, self.module_size, self.exe_path = self._main_module()

    def _main_module(self):
        ct = self._ct
        from ctypes import wintypes
        mods = (wintypes.HMODULE * 1)()
        needed = wintypes.DWORD()
        LIST_MODULES_ALL = 0x03
        self._psapi.EnumProcessModulesEx.argtypes = [wintypes.HANDLE, ct.c_void_p, wintypes.DWORD,
                                                     ct.POINTER(wintypes.DWORD), wintypes.DWORD]
        if not self._psapi.EnumProcessModulesEx(self._h, mods, ct.sizeof(mods), ct.byref(needed), LIST_MODULES_ALL):
            raise OSError("could not list the process's modules")

        class MODULEINFO(ct.Structure):
            _fields_ = [("lpBaseOfDll", ct.c_void_p), ("SizeOfImage", wintypes.DWORD), ("EntryPoint", ct.c_void_p)]

        info = MODULEINFO()
        self._psapi.GetModuleInformation.argtypes = [wintypes.HANDLE, wintypes.HMODULE, ct.c_void_p, wintypes.DWORD]
        if not self._psapi.GetModuleInformation(self._h, mods[0], ct.byref(info), ct.sizeof(info)):
            raise OSError("could not read the main module's information")
        buf = ct.create_unicode_buffer(1024)
        self._psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
        self._psapi.GetModuleFileNameExW(self._h, mods[0], buf, 1024)
        return int(info.lpBaseOfDll or 0), int(info.SizeOfImage), buf.value

    def read(self, addr: int, size: int) -> bytes:
        ct = self._ct
        buf = ct.create_string_buffer(size)
        got = ct.c_size_t(0)
        if addr <= 0 or not self._k32.ReadProcessMemory(self._h, ct.c_void_p(addr), buf, size, ct.byref(got)) \
                or got.value != size:
            raise MemoryReadError(f"read of {size} bytes at 0x{addr:X} failed")
        return buf.raw

    def regions(self) -> List[Region]:
        ct = self._ct
        from ctypes import wintypes

        class MBI(ct.Structure):
            _fields_ = [("BaseAddress", ct.c_ulonglong), ("AllocationBase", ct.c_ulonglong),
                        ("AllocationProtect", wintypes.DWORD), ("_a1", wintypes.DWORD),
                        ("RegionSize", ct.c_ulonglong), ("State", wintypes.DWORD),
                        ("Protect", wintypes.DWORD), ("Type", wintypes.DWORD), ("_a2", wintypes.DWORD)]

        MEM_COMMIT, MEM_IMAGE, MEM_PRIVATE = 0x1000, 0x1000000, 0x20000
        readable = {0x02, 0x04, 0x08, 0x20, 0x40, 0x80}
        out: List[Region] = []
        mbi = MBI()
        addr = 0x10000
        mod_end = self.module_base + self.module_size
        while addr < 0x7FFF_FFFF_FFFF:
            if not self._k32.VirtualQueryEx(self._h, ct.c_void_p(addr), ct.byref(mbi), ct.sizeof(mbi)):
                break
            base, size = int(mbi.BaseAddress), int(mbi.RegionSize)
            if size <= 0:
                break
            in_module = self.module_base <= base < mod_end
            if mbi.State == MEM_COMMIT and (mbi.Protect & 0xFF) in readable and not (mbi.Protect & 0x100) \
                    and (mbi.Type == MEM_PRIVATE or (mbi.Type == MEM_IMAGE and in_module)):
                out.append(Region(base, size, image=in_module))
            addr = base + size
        return out

    def alive(self) -> bool:
        from ctypes import wintypes
        code = wintypes.DWORD()
        STILL_ACTIVE = 259
        return bool(self._k32.GetExitCodeProcess(self._h, self._ct.byref(code))) and code.value == STILL_ACTIVE

    def close(self) -> None:
        if getattr(self, "_h", None):
            self._k32.CloseHandle(self._h)
            self._h = None


def open_rekordbox() -> Optional[WindowsProcess]:
    """The running rekordbox, opened read-only, or None if it isn't running (or not Windows)."""
    if sys.platform != "win32":
        return None
    pid = find_rekordbox_pid()
    if pid is None:
        return None
    return WindowsProcess(pid)

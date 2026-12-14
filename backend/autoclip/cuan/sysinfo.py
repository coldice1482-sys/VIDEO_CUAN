"""Small machine checks that help explain crashes on low-end PCs."""

from __future__ import annotations

import contextlib
import ctypes
import faulthandler
import io
import sys
from pathlib import Path

#: Whisper "base" on CPU plus the app needs roughly this much free memory.
MIN_FREE_MB_FOR_LOCAL_WHISPER = 2500


def available_memory_mb() -> int | None:
    """Free physical memory in MB, or None if it can't be read."""
    if sys.platform == "win32":

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
            return int(status.ullAvailPhys // 1_048_576)
        return None
    with contextlib.suppress(OSError, ValueError):
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    return None


def enable_crash_reports() -> bool:
    """Print a traceback even when a native library (Whisper, MediaPipe) crashes.

    Such crashes kill Python without an exception, which looks like the program
    simply closing. faulthandler dumps the stack of every thread to the terminal
    instead. Returns False where stderr has no real file (e.g. inside tests).
    """
    try:
        faulthandler.enable(file=sys.stderr, all_threads=True)
    except (AttributeError, ValueError, OSError, io.UnsupportedOperation):
        return False
    return True


def low_memory_warning(backend: str) -> str | None:
    if backend != "local":
        return None
    free = available_memory_mb()
    if free is None or free >= MIN_FREE_MB_FOR_LOCAL_WHISPER:
        return None
    return (
        f"RAM kosong hanya ~{free} MB. Whisper lokal butuh sekitar "
        f"{MIN_FREE_MB_FOR_LOCAL_WHISPER} MB dan bisa crash tanpa pesan. Tutup browser/aplikasi "
        "lain, atau pindahkan transkripsi ke cloud: `autoclip cuan transcription gemini`."
    )

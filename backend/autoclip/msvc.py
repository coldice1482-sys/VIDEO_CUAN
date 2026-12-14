"""Work around an outdated Visual C++ runtime on Windows.

CTranslate2's wheel is built with a toolset whose ``std::mutex`` needs
``MSVCP140.dll`` 14.40 or newer, and it uses whatever copy Windows has. On a PC
whose Visual C++ Redistributable was never updated, loading a Whisper model
then dies with an access violation (0xC0000005) inside MSVCP140.dll: no Python
exception, whatever the model, compute type or VAD setting.

The real fix is updating the redistributable. Until then, numpy's Windows wheel
carries a newer copy under a mangled file name. Loading that copy as
``msvcp140.dll`` before anything else makes the Windows loader reuse it, because
a DLL already in the process wins over the one in System32.
"""

from __future__ import annotations

import ctypes
import importlib.util
import logging
import os
import shutil
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)

#: First runtime with the std::mutex layout that current wheels are built for.
MIN_RUNTIME = (14, 40)

REDIST_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"


def dll_version(path: Path) -> tuple[int, int] | None:
    """Return a DLL's ``(major, minor)`` file version, or None if unreadable."""
    if sys.platform != "win32":
        return None
    api = ctypes.WinDLL("version")
    name = str(path)
    size = api.GetFileVersionInfoSizeW(name, None)
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    if not api.GetFileVersionInfoW(name, 0, size, data):
        return None
    value = ctypes.c_void_p()
    length = ctypes.c_uint()
    if not api.VerQueryValueW(data, "\\", ctypes.byref(value), ctypes.byref(length)):
        return None
    # VS_FIXEDFILEINFO: the third DWORD is dwFileVersionMS.
    version_ms = ctypes.cast(value, ctypes.POINTER(ctypes.c_uint32))[2]
    return version_ms >> 16, version_ms & 0xFFFF


def system_runtime_version() -> tuple[int, int] | None:
    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return dll_version(Path(root) / "System32" / "msvcp140.dll")


def _bundled_runtime() -> Path | None:
    """Find a new enough msvcp140 inside the installed numpy wheel."""
    # find_spec rather than import: importing numpy costs time on every command.
    spec = importlib.util.find_spec("numpy")
    if spec is None or not spec.origin:
        return None
    libs = Path(spec.origin).parent.parent / "numpy.libs"
    for candidate in sorted(libs.glob("msvcp140-*.dll")):
        if (dll_version(candidate) or (0, 0)) >= MIN_RUNTIME:
            return candidate
    return None


def _private_copy(source: Path) -> Path:
    """Copy ``source`` to a stable location under the name the loader expects."""
    base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
    # source.stem carries the wheel's content hash, so a numpy upgrade gets its
    # own directory instead of overwriting a DLL another process has loaded.
    target = base / "autoclip" / "runtime" / source.stem / "msvcp140.dll"
    if target.is_file() and target.stat().st_size == source.stat().st_size:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f"{os.getpid()}.tmp")
    shutil.copyfile(source, partial)
    os.replace(partial, target)
    return target


@lru_cache(maxsize=1)
def ensure_msvc_runtime() -> bool:
    """Make a new enough C++ runtime available; False if none could be found.

    Must run before the first native import. Never raises.
    """
    if sys.platform != "win32":
        return True
    try:
        version = system_runtime_version()
        if version is not None and version >= MIN_RUNTIME:
            return True
        source = _bundled_runtime()
        if source is not None:
            ctypes.WinDLL(str(_private_copy(source)))
            return True
    except Exception as exc:
        log.debug("Could not preload a newer MSVC runtime: %s", exc)
    log.warning(
        "The Visual C++ runtime on this PC is missing or older than %d.%d, which can crash "
        "Whisper without an error message. Update it: %s",
        *MIN_RUNTIME,
        REDIST_URL,
    )
    return False

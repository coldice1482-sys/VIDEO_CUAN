"""The workaround for an outdated Visual C++ runtime on Windows."""

from __future__ import annotations

import pytest
from autoclip import msvc


@pytest.fixture(autouse=True)
def _fresh_cache():
    msvc.ensure_msvc_runtime.cache_clear()
    yield
    msvc.ensure_msvc_runtime.cache_clear()


@pytest.fixture
def loaded(monkeypatch):
    """Pretend to be Windows and record which DLLs get loaded."""
    calls: list[str] = []
    monkeypatch.setattr(msvc.sys, "platform", "win32")
    monkeypatch.setattr(msvc.ctypes, "WinDLL", calls.append, raising=False)
    return calls


def test_current_runtime_is_left_alone(monkeypatch, loaded):
    monkeypatch.setattr(msvc, "system_runtime_version", lambda: (14, 44))
    assert msvc.ensure_msvc_runtime() is True
    assert loaded == []


def test_old_runtime_is_replaced_by_the_bundled_copy(monkeypatch, loaded, tmp_path):
    source = tmp_path / "msvcp140-abc.dll"
    source.write_bytes(b"dll")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(msvc, "system_runtime_version", lambda: (14, 32))
    monkeypatch.setattr(msvc, "_bundled_runtime", lambda: source)

    assert msvc.ensure_msvc_runtime() is True
    target = tmp_path / "local" / "autoclip" / "runtime" / "msvcp140-abc" / "msvcp140.dll"
    assert loaded == [str(target)]
    assert target.read_bytes() == b"dll"


def test_old_runtime_without_a_bundled_copy_warns(monkeypatch, loaded, caplog):
    monkeypatch.setattr(msvc, "system_runtime_version", lambda: (14, 32))
    monkeypatch.setattr(msvc, "_bundled_runtime", lambda: None)

    assert msvc.ensure_msvc_runtime() is False
    assert loaded == []
    assert msvc.REDIST_URL in caplog.text

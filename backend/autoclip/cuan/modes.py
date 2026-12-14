"""Offline / online switch.

One setting (``cuan.mode``) decides both the LLM and the TTS engine, so the user
never ends up with a half-online pipeline by accident.
"""

from __future__ import annotations

from ..config import Settings


def apply_mode(settings: Settings) -> Settings:
    """Point the active LLM provider at the one chosen for the current mode.

    Mutates and returns ``settings``. An explicit ``--provider`` on the command
    line is applied after this and still wins.
    """
    cuan = settings.cuan
    settings.active_provider = (
        cuan.online_provider if cuan.mode == "online" else cuan.offline_provider
    )
    return settings


def tts_backend_name(settings: Settings) -> str:
    """Return ``"google"`` in online mode and ``"piper"`` in offline mode."""
    return "google" if settings.cuan.mode == "online" else "piper"

"""Settings persistence and secret storage.

Non-secret settings live in ``<root>/config.json`` as plain JSON so users can
hand-edit them. Secrets (LLM API keys, the HuggingFace token) are kept out of
that file and stored in the OS keyring — Credential Manager on Windows, Keychain
on macOS, Secret Service on Linux.

If no keyring backend is available (headless Linux, some Docker images), we fall
back to writing secrets into ``config.json`` with restrictive permissions and
set :attr:`Settings.insecure_secret_storage` so the UI and ``autoclip doctor``
can warn about it. Silently downgrading security without telling the user is the
thing we're trying to avoid.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import stat
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr

from . import paths

log = logging.getLogger(__name__)

KEYRING_SERVICE = "autoclip"

#: Keyring service used before the rename. Read from as a fallback so keys
#: stored under the old name aren't silently lost; writes always use the new one.
LEGACY_KEYRING_SERVICE = "clipforge"

ProviderName = Literal["anthropic", "openai", "gemini", "ollama"]

#: Providers that authenticate with an API key. Ollama runs locally and needs none.
KEYED_PROVIDERS: tuple[str, ...] = ("anthropic", "openai", "gemini")

#: Secret name for the Google Cloud Text-to-Speech API key (online narration).
GOOGLE_TTS_KEY = "google_tts"

#: Secret name for the YouTube Data API key (trend analyst).
YOUTUBE_KEY = "youtube"

#: Secret name for a dedicated Google Speech-to-Text key (falls back to google_tts).
GOOGLE_STT_KEY = "google_stt"

#: Default Gemini model. Google closed gemini-2.5-flash to new users in 2026 and
#: points them at 3.5 Flash-Lite, which takes audio input and is the cheapest tier.
GEMINI_DEFAULT_MODEL = "gemini-3.5-flash-lite"

#: Earlier defaults that new Google accounts can no longer call. A config that
#: still names one (saved before the change) is moved to the new default.
RETIRED_GEMINI_DEFAULTS: frozenset[str] = frozenset({"gemini-2.5-flash", "gemini-2.0-flash"})

#: Extra secrets that aren't tied to a provider.
HF_TOKEN_KEY = "huggingface_token"

#: Secrets that are Google Cloud / AI Studio API keys ("AIza" + 35 characters).
GOOGLE_API_KEYS: tuple[str, ...] = ("gemini", GOOGLE_TTS_KEY, GOOGLE_STT_KEY, YOUTUBE_KEY)

#: AI Studio issues "AQ." keys (53 chars) since 2026; older keys are "AIza" + 35.
GOOGLE_KEY_PREFIXES: tuple[str, ...] = ("AQ.", "AIza")
MIN_SECRET_LEN = 20
MAX_SECRET_LEN = 300
_PREFIXES = {"anthropic": "sk-ant-", "openai": "sk-", HF_TOKEN_KEY: "hf_"}
_INVISIBLE = dict.fromkeys(map(ord, "\ufeff\u200b\u200c\u200d\u2060\u00a0"))


class SecretError(ValueError):
    """A stored secret is unusable (pasted wrong text, stray characters...)."""


def clean_secret(value: str) -> str:
    """Strip whitespace, invisible characters and wrapping quotes from a pasted key."""
    value = value.translate(_INVISIBLE).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1].strip()
    return value


def mask_secret(value: str) -> str:
    """Short, safe preview of a secret: first 4 + last 4 characters and the length."""
    if len(value) <= 10:
        return f"{'*' * len(value)} ({len(value)} karakter)"
    return f"{value[:4]}…{value[-4:]} ({len(value)} karakter)"


def secret_problem(key: str, value: str) -> str | None:
    """Return why ``value`` cannot possibly be a usable secret, or None.

    Only hard failures: these values would crash an HTTP header or are clearly
    not a key. Format hints that might be wrong (new key formats appear) go
    through :func:`secret_warning` instead; the live API call in
    ``config test-secret`` is the real check.
    """
    if not value:
        return "kosong"
    bad = sorted({c for c in value if ord(c) > 127})
    if bad:
        shown = ", ".join(repr(c) for c in bad[:3])
        return (
            f"berisi karakter non-ASCII ({shown}); sepertinya yang tertempel bukan API key "
            "(isi clipboard lain)"
        )
    if any(c.isspace() for c in value):
        return "berisi spasi atau baris baru; tempel API key saja, satu baris"
    if not MIN_SECRET_LEN <= len(value) <= MAX_SECRET_LEN:
        return (
            f"panjangnya {len(value)} karakter, tidak wajar untuk API key "
            f"(biasanya {MIN_SECRET_LEN} sampai {MAX_SECRET_LEN})"
        )
    return None


def secret_warning(key: str, value: str) -> str | None:
    """Soft format hint for an unfamiliar-looking key. Never blocks storing it."""
    if key == "gemini":
        if value.startswith(GOOGLE_KEY_PREFIXES):
            return None
        return "format tidak dikenal (key Gemini biasanya diawali 'AQ.' atau 'AIza')"
    if key in GOOGLE_API_KEYS:
        if value.startswith("AQ."):
            return (
                "key 'AQ.' dari AI Studio biasanya hanya berlaku untuk Gemini API; "
                f"untuk {key} pakai API key dari Google Cloud Console (diawali 'AIza')"
            )
        if not value.startswith("AIza"):
            return "format tidak dikenal (API key Google Cloud biasanya diawali 'AIza')"
        return None
    prefix = _PREFIXES.get(key)
    if prefix and not value.startswith(prefix):
        return f"API key {key} biasanya diawali '{prefix}'"
    return None


def secret_source(key: str) -> str | None:
    """Where :func:`get_secret` would read ``key`` from: env, keyring, config, or None."""
    load_dotenv()
    if os.environ.get(f"AUTOCLIP_{key.upper()}_KEY"):
        return f"variabel AUTOCLIP_{key.upper()}_KEY (.env atau environment)"
    kr = _keyring()
    if kr is not None:
        for service in (KEYRING_SERVICE, LEGACY_KEYRING_SERVICE):
            with contextlib.suppress(Exception):
                if kr.get_password(service, key):
                    return "OS keyring (Credential Manager)"
    if load()._fallback_secrets.get(key):
        return "config.json"
    return None


def require_secret(key: str, settings: Settings | None = None) -> str | None:
    """Like :func:`get_secret`, but raise :class:`SecretError` for a garbled value."""
    value = get_secret(key, settings)
    if value is None:
        return None
    problem = secret_problem(key, value)
    if problem:
        raise SecretError(
            f"API key '{key}' rusak: {problem}. Tersimpan di: {secret_source(key) or '?'}. "
            f"Simpan ulang dengan `autoclip config set-secret {key}`, lalu cek dengan "
            f"`autoclip config test-secret {key}`."
        )
    return value


class ProviderSettings(BaseModel):
    """Per-provider configuration. The API key itself is never stored here."""

    model: str = ""
    #: Tried after ``model`` keeps failing with overload / rate-limit errors
    #: (Gemini only for now). Empty means no fallback.
    fallback_model: str = ""
    #: Only meaningful for the OpenAI-compatible provider. Pointing this at
    #: OpenRouter, Groq, DeepSeek, or a local LM Studio server is the supported
    #: way to use any other vendor.
    base_url: str | None = None


class WhisperSettings(BaseModel):
    #: tiny | base | small | medium | large-v3 — or a local path.
    model: str = "small"
    #: Force a CTranslate2 compute type. Empty means "let hardware detection pick".
    compute_type: str = ""
    #: ISO 639-1 code, or empty for auto-detection. VIDEO_CUAN targets Indonesian
    #: content, so "id" is the default; forcing it also stops Whisper guessing
    #: English on intros with music.
    language: str = "id"
    #: Silero VAD (onnxruntime) before decoding. Turning it off avoids onnxruntime
    #: entirely, which helps on PCs where it crashes natively.
    vad_filter: bool = True
    #: Run WhisperX diarization to label words by speaker. Needs the
    #: ``diarization`` extra and a HuggingFace token.
    diarization: bool = False


class ClipSettings(BaseModel):
    min_duration_s: float = 20.0
    max_duration_s: float = 90.0
    max_clips: int = 10


class IngestSettings(BaseModel):
    #: yt-dlp format selector. Default caps at 1080p to keep downloads sane.
    ytdlp_format: str = "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080]"
    #: Browser to pull YouTube cookies from ("chrome", "firefox", "edge", ...).
    #: As of 2026 most anonymous YouTube downloads hit a bot check that only
    #: browser cookies reliably clear, so this is a first-class setting.
    cookies_from_browser: str = ""
    #: Offer YouTube's own auto-captions as a fast path, skipping Whisper.
    prefer_youtube_captions: bool = False


class ExportSettings(BaseModel):
    ratio: Literal["9:16", "1:1", "16:9"] = "9:16"
    caption_style: str = "bold_pop"
    #: Integrated loudness target in LUFS. -14 is the de-facto platform standard.
    loudness_lufs: float = -14.0
    #: Use h264_nvenc when the hardware supports it. Falls back to libx264.
    prefer_hardware_encoder: bool = True
    crf: int = 18
    #: Also write a .srt sidecar next to each exported clip.
    write_srt: bool = False


class CuanSettings(BaseModel):
    """VIDEO_CUAN additions: offline/online switch, TTS, and policy guard rails."""

    #: "offline" = Ollama + Piper (no internet needed after setup).
    #: "online"  = Gemini/Claude + Google Cloud TTS (better quality, needs keys).
    mode: Literal["offline", "online"] = "offline"
    #: Provider used for highlights and narration scripts in each mode.
    offline_provider: ProviderName = "ollama"
    online_provider: ProviderName = "gemini"
    #: Path to a Piper .onnx voice (e.g. id_ID-news_tts-medium.onnx).
    piper_model: str = ""
    #: Piper executable. "piper" on PATH, or a full path to piper.exe.
    piper_binary: str = "piper"
    #: Google Cloud TTS voice name, e.g. id-ID-Chirp3-HD-Achernar or id-ID-Wavenet-A.
    google_voice: str = "id-ID-Chirp3-HD-Achernar"
    google_speaking_rate: float = 1.0
    #: Download sources by URL (yt-dlp). Off by default: downloading from YouTube
    #: breaks YouTube's Terms of Service even when the creator agreed to clipping.
    #: Ask creators for the original file instead.
    allow_url_ingest: bool = False
    #: Refuse to export when a source has no creator-permission record.
    require_rights_record: bool = True
    #: Where speech is transcribed. "auto" = Gemini when online, local Whisper when
    #: offline. "gemini" / "google_stt" keep the heavy work off weak PCs.
    transcription: Literal["auto", "local", "gemini", "google_stt"] = "auto"  # auto = local Whisper
    #: Volume of the original audio while narration plays (0..1).
    duck_volume: float = 0.18


class Settings(BaseModel):
    """Top-level persisted settings."""

    active_provider: ProviderName = "anthropic"
    providers: dict[str, ProviderSettings] = Field(
        default_factory=lambda: {
            "anthropic": ProviderSettings(model="claude-opus-5-5"),
            "openai": ProviderSettings(model="gpt-4o"),
            "gemini": ProviderSettings(model=GEMINI_DEFAULT_MODEL),
            "ollama": ProviderSettings(model="", base_url="http://localhost:11434"),
        }
    )
    whisper: WhisperSettings = Field(default_factory=WhisperSettings)
    clips: ClipSettings = Field(default_factory=ClipSettings)
    ingest: IngestSettings = Field(default_factory=IngestSettings)
    export: ExportSettings = Field(default_factory=ExportSettings)
    cuan: CuanSettings = Field(default_factory=CuanSettings)

    #: Set when secrets had to be written to config.json because no keyring
    #: backend was usable. Surfaced as a warning in the UI and in `doctor`.
    insecure_secret_storage: bool = False
    #: Plaintext secret fallback. Empty whenever the keyring is working.
    #: A private attribute so it never round-trips through the public schema —
    #: `save()` writes it back explicitly.
    _fallback_secrets: dict[str, str] = PrivateAttr(default_factory=dict)

    model_config = {"extra": "ignore"}

    def provider(self, name: str | None = None) -> ProviderSettings:
        """Return settings for ``name``, defaulting to the active provider."""
        key = name or self.active_provider
        return self.providers.setdefault(key, ProviderSettings())


def load() -> Settings:
    """Read settings from disk, falling back to defaults on a missing or bad file."""
    path = paths.config_path()
    if not path.exists():
        return Settings()
    try:
        raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("Could not read %s (%s); falling back to defaults.", path, exc)
        return Settings()

    fallback = raw.pop("_fallback_secrets", {}) or {}
    settings = Settings.model_validate(raw)
    settings._fallback_secrets = fallback
    if not raw.get("whisper", {}).get("language"):
        # Saved before Indonesian became the default; keep the channel Indonesian.
        settings.whisper.language = "id"
    gemini = settings.providers.get("gemini")
    if gemini is not None and gemini.model in RETIRED_GEMINI_DEFAULTS:
        log.info("Gemini model %s is retired; using %s.", gemini.model, GEMINI_DEFAULT_MODEL)
        gemini.model = GEMINI_DEFAULT_MODEL
    return settings


def save(settings: Settings) -> None:
    """Write settings to disk atomically, with owner-only permissions."""
    paths.ensure_layout()
    path = paths.config_path()

    payload = settings.model_dump(mode="json")
    if settings._fallback_secrets:
        payload["_fallback_secrets"] = settings._fallback_secrets

    # Write to a sibling temp file then replace, so an interrupted write can
    # never leave a truncated config behind.
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    _restrict_permissions(tmp)
    os.replace(tmp, path)


def _restrict_permissions(path: Path) -> None:
    """Best-effort chmod 600. A no-op where the platform doesn't support it."""
    with contextlib.suppress(OSError):  # platform dependent
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)


# --------------------------------------------------------------------------
# Secrets
# --------------------------------------------------------------------------


def _keyring():
    """Return a usable keyring module, or None if no backend works.

    Importing ``keyring`` succeeds even with no backend; the failure only shows
    up on first use, so we probe explicitly.
    """
    try:
        import keyring
        from keyring.backends.fail import Keyring as FailKeyring
    except ImportError:  # pragma: no cover - keyring is a hard dependency
        return None

    try:
        if isinstance(keyring.get_keyring(), FailKeyring):
            return None
    except Exception:  # pragma: no cover - backend probing can raise anything
        return None
    return keyring


def load_dotenv() -> None:
    """Load ``AUTOCLIP_*`` variables from a ``.env`` file, if one exists.

    Looks in the current folder, then the AutoClip home. Variables already set in
    the environment win. Only ``AUTOCLIP_`` names are read, so an unrelated
    ``.env`` cannot change anything else. The OS keyring (`config set-secret`) is
    still the safer place for keys; ``.env`` is offered because it is simpler to
    edit and back up. Never commit it.
    """
    for candidate in (Path.cwd() / ".env", paths.root() / ".env"):
        if not candidate.is_file():
            continue
        try:
            lines = candidate.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            name = name.strip().removeprefix("export ").strip()
            value = value.strip().strip('"').strip("'")
            if name.startswith("AUTOCLIP_") and value and name not in os.environ:
                os.environ[name] = value


def get_secret(key: str, settings: Settings | None = None) -> str | None:
    """Return a stored secret, or None if unset.

    ``key`` is a provider name for API keys, or :data:`HF_TOKEN_KEY`.
    """
    load_dotenv()
    env_override = os.environ.get(f"AUTOCLIP_{key.upper()}_KEY")
    if env_override:
        return clean_secret(env_override) or None

    kr = _keyring()
    if kr is not None:
        for service in (KEYRING_SERVICE, LEGACY_KEYRING_SERVICE):
            try:
                value = kr.get_password(service, key)
                if value:
                    return clean_secret(value) or None
            except Exception as exc:  # pragma: no cover - backend dependent
                log.warning("Keyring read failed for %s: %s", key, exc)

    settings = settings if settings is not None else load()
    return clean_secret(settings._fallback_secrets.get(key) or "") or None


def set_secret(key: str, value: str, settings: Settings | None = None) -> bool:
    """Store a secret. Returns True if it went to the keyring, False if to disk.

    A False return is not an error — it means the caller should surface the
    insecure-storage warning to the user.
    """
    kr = _keyring()
    if kr is not None:
        try:
            kr.set_password(KEYRING_SERVICE, key, value)
            return True
        except Exception as exc:  # pragma: no cover - backend dependent
            log.warning("Keyring write failed for %s: %s", key, exc)

    settings = settings if settings is not None else load()
    settings._fallback_secrets[key] = value
    settings.insecure_secret_storage = True
    save(settings)
    return False


def delete_secret(key: str, settings: Settings | None = None) -> None:
    """Remove a secret from both the keyring and the plaintext fallback."""
    kr = _keyring()
    if kr is not None:
        # Backends raise when the entry is absent; deleting a missing secret is
        # not an error from the caller's point of view. Both services are cleared
        # so a delete can't leave a pre-rename copy behind to resurface.
        for service in (KEYRING_SERVICE, LEGACY_KEYRING_SERVICE):
            with contextlib.suppress(Exception):
                kr.delete_password(service, key)

    settings = settings if settings is not None else load()
    if settings._fallback_secrets.pop(key, None) is not None:
        settings.insecure_secret_storage = bool(settings._fallback_secrets)
        save(settings)

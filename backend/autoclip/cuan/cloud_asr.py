"""Cloud transcription, so a weak PC never has to load Whisper.

Two engines, chosen by ``cuan.transcription``:

- ``gemini``: audio is cut into ~5-minute pieces, compressed to Opus (~24 kbps)
  and sent to Gemini with a request for timed segments. It needs only the Gemini
  key you already have. Gemini gives **segment** timings, not word timings, so
  word times are spread across each segment by word length. Clip cuts and
  captions are therefore a little less precise than with Whisper.
- ``google_stt``: Google Cloud Speech-to-Text v1, 55-second pieces, real
  word-level timings. Needs the Speech-to-Text API enabled on the same Cloud
  project and key as TTS (``google_tts`` secret, or ``google_stt`` if set).
  Billed per minute after the monthly free tier.

``auto`` (default) means: Gemini in online mode, local Whisper in offline mode.
"""

from __future__ import annotations

import base64
import logging
import re
import tempfile
from collections.abc import Callable
from pathlib import Path

import httpx

from ..config import (
    GEMINI_DEFAULT_MODEL,
    GOOGLE_STT_KEY,
    GOOGLE_TTS_KEY,
    SecretError,
    Settings,
    require_secret,
)
from ..pipeline import ffmpeg
from ..pipeline.transcribe import TranscriptionError
from ..pipeline.transcript import Segment, Transcript, Word

log = logging.getLogger(__name__)

GEMINI_CHUNK_S = 300.0
STT_CHUNK_S = 55.0
STT_ENDPOINT = "https://speech.googleapis.com/v1/speech:recognize"

GEMINI_PROMPT = """Transkripsikan audio ini kata demi kata, persis seperti yang diucapkan
(bahasa aslinya, jangan diterjemahkan, jangan diringkas). Pecah menjadi segmen per kalimat
atau frasa pendek (maksimal ~12 detik per segmen). Beri waktu mulai dan selesai tiap segmen
dalam DETIK sejak awal audio ini, dengan satu angka desimal. Abaikan musik tanpa ucapan.
Balas HANYA JSON: {"segments": [{"start": 0.0, "end": 3.2, "text": "..."}]}"""


def backend_name(settings: Settings) -> str:
    choice = settings.cuan.transcription
    if choice == "auto":
        return "gemini" if settings.cuan.mode == "online" else "local"
    return choice


# --------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------


def words_from_segment(text: str, start: float, end: float) -> list[Word]:
    """Spread a segment's time across its words, weighted by word length."""
    parts = text.split()
    if not parts or end <= start:
        return []
    weights = [len(p) + 1 for p in parts]
    total = sum(weights)
    span = end - start
    words: list[Word] = []
    t = start
    for part, weight in zip(parts, weights, strict=True):
        dur = span * weight / total
        words.append(Word(text=part, start=round(t, 3), end=round(t + dur, 3)))
        t += dur
    words[-1].end = round(end, 3)
    return words


def clean_segments(raw: list[dict], chunk_len: float) -> list[tuple[float, float, str]]:
    """Validate model-reported segments: numeric, inside the chunk, ordered, no overlap."""
    out: list[tuple[float, float, str]] = []
    for seg in raw:
        try:
            start = float(seg.get("start", 0))
            end = float(seg.get("end", 0))
        except (TypeError, ValueError):
            continue
        text = re.sub(r"\s+", " ", str(seg.get("text", ""))).strip()
        if not text:
            continue
        start = max(0.0, min(start, chunk_len))
        end = max(0.0, min(end, chunk_len))
        if end <= start:
            end = min(chunk_len, start + max(0.3, 0.35 * len(text.split())))
        if end <= start:
            continue
        out.append((start, end, text))
    out.sort(key=lambda s: s[0])
    fixed: list[tuple[float, float, str]] = []
    for start, end, text in out:
        if fixed and start < fixed[-1][1]:
            start = fixed[-1][1]
            if end <= start:
                continue
        fixed.append((start, end, text))
    return fixed


def append_segments(
    transcript: Transcript, segments: list[tuple[float, float, str]], offset: float
) -> None:
    for start, end, text in segments:
        words = words_from_segment(text, start + offset, end + offset)
        if not words:
            continue
        first = len(transcript.words)
        transcript.words.extend(words)
        transcript.segments.append(
            Segment(
                text=text,
                start=start + offset,
                end=end + offset,
                first_word=first,
                last_word=len(transcript.words) - 1,
            )
        )


def chunk_starts(duration: float, chunk: float) -> list[float]:
    starts = []
    t = 0.0
    while t < duration - 0.5:
        starts.append(t)
        t += chunk
    return starts or [0.0]


def cut_chunk(audio: Path, start: float, length: float, out: Path, *, codec: str) -> Path:
    args = ["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(audio), "-ac", "1"]
    if codec == "opus":
        args += ["-c:a", "libopus", "-b:a", "24k"]
    else:  # flac 16 kHz for Speech-to-Text
        args += ["-ar", "16000", "-c:a", "flac"]
    ffmpeg.run([*args, str(out)])
    return out


# --------------------------------------------------------------------------
# Gemini
# --------------------------------------------------------------------------


def _gemini_call(client, model: str, data: bytes) -> str:
    from google.genai import types

    response = client.models.generate_content(
        model=model,
        contents=[types.Part.from_bytes(data=data, mime_type="audio/ogg"), GEMINI_PROMPT],
        config=types.GenerateContentConfig(
            response_mime_type="application/json", max_output_tokens=32768
        ),
    )
    return getattr(response, "text", "") or ""


def _is_model_missing(exc: Exception) -> bool:
    text = str(exc)
    return "404" in text and ("NOT_FOUND" in text or "no longer available" in text)


def transcribe_gemini(
    audio: Path,
    settings: Settings,
    *,
    duration_s: float,
    on_progress: Callable[[float], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    call: Callable[[bytes], str] | None = None,
) -> Transcript:
    from ..providers.base import extract_json_object

    if call is None:
        try:
            key = require_secret("gemini", settings)
        except SecretError as exc:
            raise TranscriptionError(str(exc)) from exc
        if not key:
            raise TranscriptionError(
                "Transkripsi online butuh API key Gemini. Isi AUTOCLIP_GEMINI_KEY di .env "
                "atau `autoclip config set-secret gemini`."
            )
        from google import genai

        client = genai.Client(api_key=key)
        model = settings.provider("gemini").model or GEMINI_DEFAULT_MODEL

        def call(data: bytes) -> str:
            return _gemini_call(client, model, data)

    transcript = Transcript(
        language=settings.whisper.language or "id", model="gemini", source="gemini"
    )
    starts = chunk_starts(duration_s, GEMINI_CHUNK_S)
    with tempfile.TemporaryDirectory() as tmp:
        for i, start in enumerate(starts):
            if cancelled and cancelled():
                raise TranscriptionError("Transcription cancelled.")
            length = min(GEMINI_CHUNK_S, duration_s - start)
            piece = cut_chunk(audio, start, length, Path(tmp) / f"c{i}.ogg", codec="opus")
            last_error: Exception | None = None
            for _attempt in range(2):
                try:
                    raw = call(piece.read_bytes())
                    payload = extract_json_object(raw)
                    segments = payload.get("segments") or payload.get("clips") or []
                    append_segments(transcript, clean_segments(segments, length), start)
                    last_error = None
                    break
                except Exception as exc:  # network, quota, malformed JSON
                    last_error = exc
                    log.warning("Gemini transcription chunk %d failed: %s", i, exc)
                    if _is_model_missing(exc):
                        break  # retrying the same model id cannot help
            if last_error is not None:
                hint = ""
                if _is_model_missing(last_error):
                    hint = (
                        "\nModel Gemini ini tidak tersedia untuk akunmu. Ganti modelnya: "
                        f"`autoclip cuan mode online --llm gemini --model {GEMINI_DEFAULT_MODEL}`"
                    )
                raise TranscriptionError(
                    f"Gemini gagal mentranskripsi bagian {i + 1}/{len(starts)}: {last_error}{hint}"
                ) from last_error
            if on_progress:
                on_progress((i + 1) / len(starts))

    if not transcript.words:
        raise TranscriptionError("Gemini tidak menemukan ucapan di audio ini.")
    return transcript


# --------------------------------------------------------------------------
# Google Cloud Speech-to-Text
# --------------------------------------------------------------------------


def _stt_call(key: str, flac: bytes, language: str) -> dict:
    body = {
        "config": {
            "encoding": "FLAC",
            "sampleRateHertz": 16000,
            "languageCode": language,
            "enableWordTimeOffsets": True,
            "enableAutomaticPunctuation": True,
            "model": "latest_long",
        },
        "audio": {"content": base64.b64encode(flac).decode()},
    }
    response = httpx.post(STT_ENDPOINT, params={"key": key}, json=body, timeout=120)
    if response.status_code != 200:
        raise TranscriptionError(
            f"Google Speech-to-Text menolak ({response.status_code}): {response.text[:300]}"
        )
    return response.json()


def _seconds(value: str | float | None) -> float:
    if value is None:
        return 0.0
    return float(str(value).rstrip("s") or 0)


def append_stt_result(transcript: Transcript, data: dict, offset: float) -> None:
    for result in data.get("results", []):
        alt = (result.get("alternatives") or [{}])[0]
        words = alt.get("words") or []
        if not words:
            continue
        first = len(transcript.words)
        for w in words:
            transcript.words.append(
                Word(
                    text=w.get("word", ""),
                    start=round(_seconds(w.get("startTime")) + offset, 3),
                    end=round(_seconds(w.get("endTime")) + offset, 3),
                )
            )
        transcript.segments.append(
            Segment(
                text=alt.get("transcript", "").strip(),
                start=transcript.words[first].start,
                end=transcript.words[-1].end,
                first_word=first,
                last_word=len(transcript.words) - 1,
            )
        )


def transcribe_google_stt(
    audio: Path,
    settings: Settings,
    *,
    duration_s: float,
    on_progress: Callable[[float], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> Transcript:
    try:
        key = require_secret(GOOGLE_STT_KEY, settings) or require_secret(GOOGLE_TTS_KEY, settings)
    except SecretError as exc:
        raise TranscriptionError(str(exc)) from exc
    if not key:
        raise TranscriptionError(
            "Transkripsi Google butuh API key Google Cloud (isi AUTOCLIP_GOOGLE_TTS_KEY) "
            "dengan Speech-to-Text API diaktifkan."
        )
    language = settings.whisper.language or "id"
    language = "id-ID" if language == "id" else language
    transcript = Transcript(language=language, model="google_stt", source="google_stt")
    starts = chunk_starts(duration_s, STT_CHUNK_S)
    with tempfile.TemporaryDirectory() as tmp:
        for i, start in enumerate(starts):
            if cancelled and cancelled():
                raise TranscriptionError("Transcription cancelled.")
            length = min(STT_CHUNK_S, duration_s - start)
            piece = cut_chunk(audio, start, length, Path(tmp) / f"c{i}.flac", codec="flac")
            append_stt_result(transcript, _stt_call(key, piece.read_bytes(), language), start)
            if on_progress:
                on_progress((i + 1) / len(starts))
    if not transcript.words:
        raise TranscriptionError("Google Speech-to-Text tidak menemukan ucapan di audio ini.")
    return transcript


# --------------------------------------------------------------------------
# Dispatcher used by the pipeline runner
# --------------------------------------------------------------------------


def transcribe(
    audio: Path,
    settings: Settings,
    *,
    duration_s: float,
    on_progress: Callable[[float], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> Transcript:
    backend = backend_name(settings)
    if backend == "gemini":
        fn = transcribe_gemini
    elif backend == "google_stt":
        fn = transcribe_google_stt
    else:
        from ..pipeline import transcribe as local

        return local.transcribe(
            audio,
            settings.whisper,
            duration_s=duration_s,
            on_progress=on_progress,
            cancelled=cancelled,
        )
    if not duration_s:
        duration_s = ffmpeg.probe(audio).duration_s
    log.info("Transcribing in the cloud with %s", backend)
    return fn(audio, settings, duration_s=duration_s, on_progress=on_progress, cancelled=cancelled)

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
import hashlib
import json
import logging
import re
import tempfile
from collections.abc import Callable
from pathlib import Path

import httpx

from .. import retry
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


#: Structured output: Gemini must return exactly this shape, which stops most
#: malformed JSON (unescaped quotes in the transcript text) at the source.
GEMINI_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "segments": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "start": {"type": "NUMBER"},
                    "end": {"type": "NUMBER"},
                    "text": {"type": "STRING"},
                },
                "required": ["start", "end", "text"],
            },
        }
    },
    "required": ["segments"],
}

#: Per-request limit for one audio chunk; a timeout is retried like a 503.
ASR_TIMEOUT_S = 240

#: Attempts per chunk when the reply is not valid JSON (network retries are separate).
PARSE_ATTEMPTS = 3

_SEGMENT_RE = re.compile(
    r'"start"\s*:\s*(-?[\d.]+)\s*,\s*"end"\s*:\s*(-?[\d.]+)\s*,\s*"text"\s*:\s*"(.*?)"\s*}',
    re.S,
)


#: Shown whenever Gemini/Google STT transcription is chosen.
EXPERIMENTAL_NOTE = (
    "Transkripsi online masih eksperimental: waktu per kata hanya perkiraan dan bisa "
    "meleset puluhan detik, sehingga subtitle dan titik potong bisa tidak pas. "
    "Pakai Whisper lokal (`autoclip cuan transcription auto`) kalau PC-mu sanggup."
)


def backend_name(settings: Settings) -> str:
    """``auto`` means local Whisper: exact word timing, no quota, no server load.

    Gemini/Google STT are opt-in (``cuan transcription gemini``) for PCs where
    Whisper cannot run.
    """
    choice = settings.cuan.transcription
    if choice == "auto":
        return "local"
    return choice


def parse_segments_reply(raw: str) -> list[dict]:
    """Read the segments list from a Gemini reply, repairing broken JSON if needed."""
    from ..providers.base import extract_json_object

    try:
        payload = extract_json_object(raw)
        return payload.get("segments") or payload.get("clips") or []
    except ValueError as first_error:
        # Salvage complete segments from a reply with a stray quote or a cut-off end.
        salvaged = [
            {"start": float(a), "end": float(b), "text": t.replace('\\"', '"')}
            for a, b, t in _SEGMENT_RE.findall(raw)
        ]
        if not salvaged:
            raise first_error
        log.warning("Gemini reply was not valid JSON; salvaged %d segment(s).", len(salvaged))
        return salvaged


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
    """Validate model-reported segments: numeric, inside the chunk, ordered, no overlap.

    Gemini sometimes reports times on a stretched clock (seen: 262 s for speech at
    181 s, about 1.45x). When speech is reported as starting after the chunk has
    ended, every time is scaled back so the timeline fits the chunk again.
    """
    parsed: list[tuple[float, float, dict]] = []
    for seg in raw:
        try:
            parsed.append((float(seg.get("start", 0)), float(seg.get("end", 0)), seg))
        except (TypeError, ValueError, AttributeError):
            continue
    # Only speech that *starts* past the end proves a stretched clock; one
    # overlong final segment is just clamped below.
    latest_start = max((s for s, _e, _ in parsed), default=0.0)
    latest = max((max(s, e) for s, e, _ in parsed), default=0.0)
    scale = chunk_len / latest if latest_start > chunk_len else 1.0
    if scale != 1.0:
        log.warning(
            "Gemini timestamps run to %.0fs in a %.0fs chunk; rescaling by %.2f.",
            latest,
            chunk_len,
            scale,
        )
    out: list[tuple[float, float, str]] = []
    for start, end, seg in parsed:
        start, end = start * scale, end * scale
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
            response_mime_type="application/json",
            response_schema=GEMINI_SCHEMA,
            max_output_tokens=32768,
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
    """Transcribe with Gemini in chunks.

    Each chunk is retried with backoff on overload/rate-limit errors, then sent
    to ``providers.gemini.fallback_model`` if one is set. Finished chunks are
    cached next to the audio, so resuming a failed job only redoes the rest.
    """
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
        from google.genai import types as genai_types

        # Without a timeout a stalled connection waits forever and the job looks frozen.
        client = genai.Client(
            api_key=key, http_options=genai_types.HttpOptions(timeout=ASR_TIMEOUT_S * 1000)
        )
        gem = settings.provider("gemini")
        models = [gem.model or GEMINI_DEFAULT_MODEL, gem.fallback_model]

        def send(data: bytes, label: str) -> str:
            return retry.call_with_fallback(
                lambda model: lambda: _gemini_call(client, model, data), models, label=label
            )
    else:
        injected = call

        def send(data: bytes, label: str) -> str:
            return retry.call_with_retry(lambda: injected(data), label=label)

    transcript = Transcript(
        language=settings.whisper.language or "id", model="gemini", source="gemini"
    )
    starts = chunk_starts(duration_s, GEMINI_CHUNK_S)
    cache_dir = _cache_dir(audio)
    with tempfile.TemporaryDirectory() as tmp:
        for i, start in enumerate(starts):
            if cancelled and cancelled():
                raise TranscriptionError("Transcription cancelled.")
            length = min(GEMINI_CHUNK_S, duration_s - start)
            cached = cache_dir / f"{i:03d}-{start:.0f}-{length:.0f}.json"
            segments = _read_cache(cached)
            if segments is None:
                piece = cut_chunk(audio, start, length, Path(tmp) / f"c{i}.ogg", codec="opus")
                segments = _transcribe_chunk(send, piece.read_bytes(), length, i, len(starts))
                _write_cache(cached, segments)
            append_segments(transcript, segments, start)
            if on_progress:
                on_progress((i + 1) / len(starts))

    if not transcript.words:
        raise TranscriptionError("Gemini tidak menemukan ucapan di audio ini.")
    return transcript


def _transcribe_chunk(
    send: Callable[[bytes, str], str], data: bytes, length: float, i: int, total: int
) -> list[tuple[float, float, str]]:
    last_error: Exception | None = None
    for _attempt in range(PARSE_ATTEMPTS):  # extra tries only for malformed JSON
        try:
            label = f"Gemini transkripsi bagian {i + 1}/{total}"
            return clean_segments(parse_segments_reply(send(data, label)), length)
        except Exception as exc:
            last_error = exc
            log.warning("Gemini transcription chunk %d failed: %s", i, exc)
            if _is_model_missing(exc) or retry.is_transient(exc):
                break  # already retried with backoff, or retrying cannot help
    hint = ""
    if _is_model_missing(last_error):
        hint = (
            "\nModel Gemini ini tidak tersedia untuk akunmu. Ganti modelnya: "
            f"`autoclip cuan mode online --llm gemini --model {GEMINI_DEFAULT_MODEL}`"
        )
    elif last_error is not None and retry.is_transient(last_error):
        hint = (
            "\nServer Gemini sedang sibuk/limit walau sudah dicoba ulang beberapa kali. "
            "Tunggu beberapa menit lalu jalankan perintah yang sama lagi; bagian yang sudah "
            "berhasil disimpan dan tidak dikirim ulang. Bisa juga pasang model cadangan: "
            "`autoclip cuan mode --fallback-model gemini-3.6-flash`"
        )
    raise TranscriptionError(
        f"Gemini gagal mentranskripsi bagian {i + 1}/{total}: {last_error}{hint}"
    ) from last_error


def _cache_dir(audio: Path) -> Path:
    """Chunk cache keyed by the audio's content, so a new job for the same video reuses it."""
    from .. import paths

    digest = hashlib.sha1()
    try:
        with audio.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
    except OSError:
        digest.update(str(audio).encode())
    return paths.root() / "cache" / "gemini_asr" / digest.hexdigest()[:20]


def _read_cache(path: Path) -> list[tuple[float, float, str]] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [(float(a), float(b), str(t)) for a, b, t in data]
    except (OSError, ValueError, TypeError):
        return None


def _write_cache(path: Path, segments: list[tuple[float, float, str]]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(segments, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:  # caching is an optimisation only
        log.debug("Could not cache Gemini chunk: %s", exc)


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
    log.warning("%s (%s)", EXPERIMENTAL_NOTE, backend)
    return fn(audio, settings, duration_s=duration_s, on_progress=on_progress, cancelled=cancelled)

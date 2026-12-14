"""Indonesian text-to-speech.

Two engines behind one function:

- **Piper** (offline). Runs the ``piper`` executable as a separate process with
  an Indonesian voice such as ``id_ID-news_tts-medium.onnx`` from
  huggingface.co/rhasspy/piper-voices. Piper is GPL; it is called as an external
  program, never imported, so this MIT code stays MIT. Quality is acceptable,
  clearly robotic.
- **Google Cloud Text-to-Speech** (online). REST ``text:synthesize`` with an API
  key stored as the ``google_tts`` secret. Voices like ``id-ID-Chirp3-HD-*`` or
  ``id-ID-Wavenet-*`` sound far more natural. Billed per character after the
  free tier.

Long scripts are split on sentence boundaries, synthesised piece by piece and
joined, because both engines degrade (or reject) very long single requests.
"""

from __future__ import annotations

import base64
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import httpx

from ..config import GOOGLE_TTS_KEY, SecretError, Settings, require_secret
from ..pipeline import ffmpeg
from .modes import tts_backend_name

GOOGLE_ENDPOINT = "https://texttospeech.googleapis.com/v1/text:synthesize"
#: Google rejects requests over 5000 bytes of input; stay well below.
MAX_CHUNK_CHARS = 1200
SAMPLE_RATE = 48000


class TTSError(RuntimeError):
    def __init__(self, message: str, *, hint: str = "") -> None:
        super().__init__(message)
        self.hint = hint

    def __str__(self) -> str:
        base = super().__str__()
        return f"{base}\n\n{self.hint}" if self.hint else base


def split_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """Split text into chunks on sentence ends, never exceeding ``max_chars``."""
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    sentences = re.split(r"(?<=[.!?])\s+", text)
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        while len(sentence) > max_chars:  # one absurdly long sentence
            cut = sentence.rfind(" ", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            if current:
                chunks.append(current)
                current = ""
            chunks.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        candidate = f"{current} {sentence}".strip()
        if len(candidate) > max_chars and current:
            chunks.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


# --------------------------------------------------------------------------
# Engines
# --------------------------------------------------------------------------


def piper_command(binary: str, model: str, output: Path) -> list[str]:
    return [binary, "--model", model, "--output_file", str(output)]


def synthesize_piper(text: str, output: Path, settings: Settings) -> Path:
    cuan = settings.cuan
    if not cuan.piper_model or not Path(cuan.piper_model).exists():
        raise TTSError(
            "Model suara Piper belum diatur.",
            hint=(
                "Unduh id_ID-news_tts-medium.onnx dan .onnx.json dari "
                "huggingface.co/rhasspy/piper-voices (folder id/id_ID), lalu isi "
                "`cuan.piper_model` di config.json dengan path lengkapnya."
            ),
        )
    binary = shutil.which(cuan.piper_binary) or cuan.piper_binary
    if not Path(binary).exists() and shutil.which(binary) is None:
        raise TTSError(
            "Program Piper tidak ditemukan.",
            hint="Install dengan `pip install piper-tts` atau isi `cuan.piper_binary`.",
        )
    try:
        subprocess.run(
            piper_command(binary, cuan.piper_model, output),
            input=text,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        raise TTSError(f"Piper gagal: {exc.stderr.strip()[:500]}") from exc
    return output


def google_request_body(text: str, voice: str, speaking_rate: float) -> dict:
    language = "-".join(voice.split("-")[:2]) if voice.count("-") >= 2 else "id-ID"
    return {
        "input": {"text": text},
        "voice": {"languageCode": language, "name": voice},
        "audioConfig": {
            "audioEncoding": "LINEAR16",
            "sampleRateHertz": SAMPLE_RATE,
            "speakingRate": speaking_rate,
        },
    }


def synthesize_google(text: str, output: Path, settings: Settings) -> Path:
    try:
        key = require_secret(GOOGLE_TTS_KEY, settings)
    except SecretError as exc:
        raise TTSError(str(exc)) from exc
    if not key:
        raise TTSError(
            "API key Google Cloud TTS belum diisi.",
            hint="Jalankan `autoclip config set-secret google_tts` lalu tempel API key-nya.",
        )
    body = google_request_body(text, settings.cuan.google_voice, settings.cuan.google_speaking_rate)
    try:
        response = httpx.post(GOOGLE_ENDPOINT, params={"key": key}, json=body, timeout=60)
    except httpx.HTTPError as exc:
        raise TTSError(f"Tidak bisa menghubungi Google TTS: {exc}") from exc
    if response.status_code != 200:
        raise TTSError(
            f"Google TTS menolak permintaan ({response.status_code}).",
            hint=response.text[:500],
        )
    audio = base64.b64decode(response.json()["audioContent"])
    output.write_bytes(audio)  # LINEAR16 comes back as a complete WAV file
    return output


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------


def synthesize(text: str, output: Path, settings: Settings, *, backend: str | None = None) -> Path:
    """Speak ``text`` into a WAV file at ``output`` and return its path."""
    backend = backend or tts_backend_name(settings)
    engine = {"piper": synthesize_piper, "google": synthesize_google}.get(backend)
    if engine is None:
        raise TTSError(f"Mesin TTS tidak dikenal: {backend}. Pilih piper atau google.")

    chunks = split_text(text)
    if not chunks:
        raise TTSError("Teks narasi kosong.")
    output.parent.mkdir(parents=True, exist_ok=True)

    if len(chunks) == 1:
        engine(chunks[0], output, settings)
        return _normalise(output)

    with tempfile.TemporaryDirectory() as tmp:
        parts = []
        for i, chunk in enumerate(chunks):
            part = Path(tmp) / f"part{i:03d}.wav"
            engine(chunk, part, settings)
            parts.append(part)
        concat_wavs(parts, output)
    return _normalise(output)


def concat_wavs(parts: list[Path], output: Path) -> Path:
    """Join WAV files end to end with a short natural pause between them."""
    inputs: list[str] = []
    labels = []
    for i, part in enumerate(parts):
        inputs += ["-i", str(part)]
        labels.append(f"[{i}:a]aresample={SAMPLE_RATE},apad=pad_dur=0.25[a{i}]")
    graph = ";".join(labels) + ";" + "".join(f"[a{i}]" for i in range(len(parts)))
    graph += f"concat=n={len(parts)}:v=0:a=1[out]"
    ffmpeg.run([*inputs, "-filter_complex", graph, "-map", "[out]", str(output)])
    return output


def _normalise(path: Path) -> Path:
    """Resample to 48 kHz mono so every engine's output mixes the same way."""
    tmp = path.with_name(path.stem + ".norm.wav")
    ffmpeg.run(["-i", str(path), "-ar", str(SAMPLE_RATE), "-ac", "1", str(tmp)])
    tmp.replace(path)
    return path


def duration_s(path: Path) -> float:
    return ffmpeg.probe(path).duration_s

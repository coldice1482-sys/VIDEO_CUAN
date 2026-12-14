"""Indonesian commentary: script by the LLM, voice by TTS, mixed over the clip.

This is the part that turns "someone else's clip" into "your video about someone
else's clip". YouTube's reused-content rule is about *added value*; a voice that
explains context, gives an opinion or draws a lesson is the clearest kind.

The LLM only drafts. The script is written to a .txt file next to the clip so you
can rewrite it in your own words before voicing it, and you should: a generic AI
script read by a generic AI voice on top of someone else's footage is exactly the
"mass-produced" pattern YouTube's inauthentic-content policy targets.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from pydantic import BaseModel, Field

from ..config import Settings
from ..pipeline import ffmpeg
from ..providers import DetectionConfig, build_provider
from ..providers.base import extract_json_object

SYSTEM_PROMPT = """Kamu penulis naskah narator YouTube berbahasa Indonesia.
Tugasmu menambah NILAI pada potongan video kreator lain: konteks, penjelasan,
opini yang jujur, atau pelajaran. Jangan sekadar mengulang isi klip.

Aturan:
- Bahasa Indonesia santai tapi sopan, kalimat pendek, mudah dibacakan TTS.
- Jangan membuat klaim fakta yang tidak ada di transkrip. Kalau ragu, tulis sebagai opini.
- Jangan clickbait menyesatkan, jangan menyerang pribadi, jangan konten SARA.
- Sebut kreator sumber secara wajar bila nama diberikan.

Balas HANYA dengan JSON:
{"intro": "...", "outro": "...", "bridges": ["...", "..."]}
- intro: 1-3 kalimat pembuka (konteks/hook), maksimal ~12 detik dibacakan.
- outro: 1-3 kalimat komentar/pelajaran penutup + ajakan diskusi.
- bridges: hanya untuk video panjang, satu kalimat transisi per klip setelah klip pertama;
  kosongkan [] untuk Shorts.
"""


class NarrationScript(BaseModel):
    intro: str = ""
    outro: str = ""
    bridges: list[str] = Field(default_factory=list)

    def to_text(self) -> str:
        parts = [f"[INTRO]\n{self.intro}"]
        parts += [f"[BRIDGE {i + 1}]\n{b}" for i, b in enumerate(self.bridges)]
        parts.append(f"[OUTRO]\n{self.outro}")
        return "\n\n".join(parts) + "\n"

    @classmethod
    def from_text(cls, text: str) -> NarrationScript:
        """Parse the editable .txt format written by :meth:`to_text`."""
        script = cls()
        section = None
        buffer: list[str] = []

        def flush() -> None:
            body = "\n".join(buffer).strip()
            if section == "INTRO":
                script.intro = body
            elif section == "OUTRO":
                script.outro = body
            elif section and section.startswith("BRIDGE"):
                script.bridges.append(body)

        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                flush()
                section = stripped[1:-1].strip().upper()
                buffer = []
            else:
                buffer.append(line)
        flush()
        return script


def build_user_prompt(
    transcripts: list[str], *, creator: str = "", topic_hint: str = "", longform: bool = False
) -> str:
    blocks = "\n\n".join(f"KLIP {i + 1}:\n{t.strip()}" for i, t in enumerate(transcripts))
    kind = (
        f"Video panjang berisi {len(transcripts)} klip; tulis {len(transcripts) - 1} bridges."
        if longform
        else "YouTube Shorts (1 klip); bridges harus []."
    )
    return (
        f"{kind}\nKreator sumber: {creator or '(tidak disebut)'}\n"
        f"Catatan topik: {topic_hint or '-'}\n\nTranskrip:\n{blocks}"
    )


async def _draft(settings: Settings, user: str) -> NarrationScript:
    provider = build_provider(settings=settings)
    config = DetectionConfig(temperature=0.6)
    raw = await provider._complete(SYSTEM_PROMPT, user, config)
    return NarrationScript.model_validate(extract_json_object(raw))


def draft_script(
    settings: Settings,
    transcripts: list[str],
    *,
    creator: str = "",
    topic_hint: str = "",
    longform: bool = False,
) -> NarrationScript:
    """Ask the active LLM provider for a narration draft."""
    user = build_user_prompt(transcripts, creator=creator, topic_hint=topic_hint, longform=longform)
    return asyncio.run(_draft(settings, user))


# --------------------------------------------------------------------------
# Mixing
# --------------------------------------------------------------------------


def build_mix_filter(
    placements: list[tuple[float, float]], *, duck_volume: float, has_source_audio: bool = True
) -> str:
    """Filtergraph that ducks the original audio and lays narration on top.

    ``placements`` is ``(start_s, duration_s)`` per narration input; narration
    input ``i`` is ffmpeg input ``i + 1``.
    """
    parts: list[str] = []
    labels: list[str] = []
    if has_source_audio:
        windows = "+".join(f"between(t,{s:.3f},{s + d:.3f})" for s, d in placements) or "0"
        parts.append(f"[0:a]volume=volume={duck_volume:.3f}:enable='{windows}'[orig]")
        labels.append("[orig]")
    for i, (start, _dur) in enumerate(placements, start=1):
        ms = int(round(start * 1000))
        parts.append(f"[{i}:a]aresample=48000,adelay={ms}:all=1[n{i}]")
        labels.append(f"[n{i}]")
    parts.append(f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:normalize=0[aout]")
    return ";".join(parts)


def mix_voiceover(
    video: Path,
    narrations: list[tuple[Path, float]],
    output: Path,
    *,
    duck_volume: float = 0.18,
) -> Path:
    """Overlay narration WAVs (``(path, start_s)``) on ``video`` and write ``output``.

    The picture is copied untouched; only audio is re-encoded.
    """
    from .tts import duration_s

    info = ffmpeg.probe(video)
    placements = [(start, duration_s(path)) for path, start in narrations]
    for (path, start), (_s, dur) in zip(narrations, placements, strict=True):
        if start + dur > info.duration_s + 0.05:
            raise ValueError(
                f"Narasi {path.name} ({dur:.1f}s mulai {start:.1f}s) lebih panjang dari "
                f"videonya ({info.duration_s:.1f}s). Persingkat naskahnya."
            )

    inputs: list[str] = ["-i", str(video)]
    for path, _start in narrations:
        inputs += ["-i", str(path)]
    graph = build_mix_filter(placements, duck_volume=duck_volume, has_source_audio=info.has_audio)
    output.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg.run(
        [
            *inputs,
            "-filter_complex",
            graph,
            "-map",
            "0:v",
            "-map",
            "[aout]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(output),
        ]
    )
    return output


def narration_seconds(narrations: list[Path]) -> float:
    from .tts import duration_s

    return sum(duration_s(p) for p in narrations)

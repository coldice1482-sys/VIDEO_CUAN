"""Long-form mode: several clips + narrated intro, bridges and outro → one 16:9 video.

Layout::

    [intro card: blurred still + narration]
    [clip 1]
    [bridge card 1] [clip 2]
    [bridge card 2] [clip 3] ...
    [outro card]

Narration cards sit *between* clips instead of on top of them, so your own
commentary is a visible, separate part of the runtime. That ratio is what the
policy check measures.

Every segment is normalised to the same resolution, frame rate and audio format
first, so the final join is a lossless concat.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ..pipeline import ffmpeg
from .tts import duration_s

WIDTH, HEIGHT, FPS = 1920, 1080, 30
CARD_PAD_S = 0.6


@dataclass
class Chapter:
    start_s: float
    title: str

    def stamp(self) -> str:
        total = int(self.start_s)
        h, rem = divmod(total, 3600)
        m, s = divmod(rem, 60)
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


@dataclass
class LongformResult:
    path: Path
    duration_s: float
    narration_s: float
    original_s: float
    longest_original_s: float
    chapters: list[Chapter] = field(default_factory=list)


def _video_args() -> list[str]:
    return [
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
        "-r", str(FPS),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
    ]  # fmt: skip


def normalise_clip(clip: Path, out: Path) -> Path:
    """Fit a clip into 1920x1080 (letterbox if needed) with uniform encoding."""
    vf = (
        f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
        f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS}"
    )
    info = ffmpeg.probe(clip)
    args = ["-i", str(clip)]
    if not info.has_audio:
        args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest"]
    ffmpeg.run([*args, "-vf", vf, *_video_args(), str(out)])
    return out


def narration_card(still_from: Path, narration: Path, out: Path) -> Path:
    """A blurred, darkened still of ``still_from`` with ``narration`` as audio."""
    length = duration_s(narration) + CARD_PAD_S
    frame = out.with_suffix(".png")
    ffmpeg.run(["-ss", "1", "-i", str(still_from), "-frames:v", "1", str(frame)])
    vf = (
        f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,crop={WIDTH}:{HEIGHT},"
        f"boxblur=20:2,eq=brightness=-0.15,setsar=1,fps={FPS}"
    )
    ffmpeg.run(
        [
            "-loop", "1", "-t", f"{length:.3f}", "-i", str(frame),
            "-i", str(narration),
            "-vf", vf,
            "-af", "apad",
            "-t", f"{length:.3f}",
            *_video_args(),
            str(out),
        ]
    )  # fmt: skip
    return out


def concat(segments: list[Path], out: Path) -> Path:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        for seg in segments:
            escaped = str(seg.resolve()).replace("'", "'\\''")
            f.write(f"file '{escaped}'\n")
        listing = Path(f.name)
    try:
        ffmpeg.run(
            ["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy",
             "-movflags", "+faststart", str(out)]
        )  # fmt: skip
    finally:
        listing.unlink(missing_ok=True)
    return out


def build_longform(
    clips: list[Path],
    *,
    intro: Path | None,
    bridges: list[Path],
    outro: Path | None,
    output: Path,
    clip_titles: list[str] | None = None,
    work_dir: Path,
) -> LongformResult:
    """Assemble the long-form video and return what the policy check needs."""
    if not clips:
        raise ValueError("Butuh minimal satu klip.")
    if len(bridges) > max(0, len(clips) - 1):
        bridges = bridges[: len(clips) - 1]
    titles = clip_titles or [f"Bagian {i + 1}" for i in range(len(clips))]
    work_dir.mkdir(parents=True, exist_ok=True)

    segments: list[Path] = []
    chapters: list[Chapter] = []
    cursor = narration_total = original_total = longest = 0.0

    def add(path: Path, *, narration: bool, title: str | None = None) -> None:
        nonlocal cursor, narration_total, original_total, longest
        if title:
            chapters.append(Chapter(cursor, title))
        length = ffmpeg.probe(path).duration_s
        segments.append(path)
        cursor += length
        if narration:
            narration_total += length
        else:
            original_total += length
            longest = max(longest, length)

    if intro:
        add(narration_card(clips[0], intro, work_dir / "card_intro.mp4"), narration=True,
            title="Pembuka")  # fmt: skip
    for i, clip in enumerate(clips):
        if i > 0 and i - 1 < len(bridges):
            add(narration_card(clip, bridges[i - 1], work_dir / f"card_bridge{i}.mp4"),
                narration=True)  # fmt: skip
        norm = normalise_clip(clip, work_dir / f"clip{i + 1:02d}.mp4")
        # The chapter starts at the bridge card when there is one, so viewers land on
        # the commentary that introduces the clip.
        if i > 0 and i - 1 < len(bridges):
            last_card_len = ffmpeg.probe(segments[-1]).duration_s
            chapters.append(Chapter(cursor - last_card_len, titles[i]))
            add(norm, narration=False)
        else:
            add(norm, narration=False, title=titles[i])
    if outro:
        add(narration_card(clips[-1], outro, work_dir / "card_outro.mp4"), narration=True,
            title="Penutup")  # fmt: skip

    output.parent.mkdir(parents=True, exist_ok=True)
    concat(segments, output)
    return LongformResult(
        path=output,
        duration_s=cursor,
        narration_s=narration_total,
        original_s=original_total,
        longest_original_s=longest,
        chapters=chapters,
    )


def chapters_text(chapters: list[Chapter]) -> str:
    """YouTube chapter list. YouTube needs the first at 0:00 and at least 3 chapters."""
    if chapters and chapters[0].start_s > 0:
        chapters = [Chapter(0.0, "Pembuka"), *chapters]
    return "\n".join(f"{c.stamp()} {c.title}" for c in chapters)

"""The VIDEO_CUAN workflow as plain functions, shared by the CLI and the web API."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .. import config, db, paths
from . import rights as rights_mod


class ServiceError(RuntimeError):
    pass


@dataclass
class NarratedClip:
    video: Path
    report_path: Path
    upload_sheet: Path
    verdict: str
    blocked: bool
    findings: list


def settings():
    from .modes import apply_mode

    return apply_mode(config.load())


def job_bundle(job_id: str):
    """Return (job, source, transcript, [(clip, export_path)]) for a finished job."""
    from ..db import store
    from ..pipeline.transcript import Transcript

    db.init()
    job = store.get_job(job_id)
    if job is None:
        raise ServiceError(f"Job {job_id} tidak ditemukan.")
    source = store.get_source(job.source_id)
    t_row = store.get_transcript(job_id)
    if source is None or t_row is None:
        raise ServiceError("Job ini belum selesai ditranskripsi.")
    transcript = Transcript.load(Path(t_row.json_path))
    items = []
    for clip in store.list_clips(job_id):
        exports = store.list_exports(clip.id)
        if exports:
            items.append((clip, Path(exports[-1].path)))
    if not items:
        raise ServiceError("Belum ada klip yang diekspor untuk job ini.")
    items.sort(key=lambda pair: pair[0].rank)
    return job, source, transcript, items


def script_path(video: Path) -> Path:
    return video.with_suffix(".naskah.txt")


def longform_script_path(job_id: str) -> Path:
    return paths.exports_dir() / job_id / "longform.naskah.txt"


def _require_rights(cfg, source):
    record = rights_mod.load(source.id)
    if cfg.cuan.require_rights_record and record is None:
        raise ServiceError(
            f"Sumber {source.id} belum punya catatan izin kreator. Isi dulu sebelum narasi."
        )
    return record


# --------------------------------------------------------------------------
# script
# --------------------------------------------------------------------------


def draft_scripts(
    job_id: str, *, longform: bool = False, topic: str = "", overwrite: bool = False
) -> list[Path]:
    from .narration import draft_script

    _job, source, transcript, items = job_bundle(job_id)
    record = rights_mod.load(source.id)
    creator = record.creator_name if record else (source.channel or "")
    cfg = settings()
    texts = [transcript.text_between(c.start_word, c.end_word) for c, _ in items]
    written: list[Path] = []
    if longform:
        target = longform_script_path(job_id)
        if overwrite or not target.exists():
            result = draft_script(cfg, texts, creator=creator, topic_hint=topic, longform=True)
            target.write_text(result.to_text(), encoding="utf-8")
            written.append(target)
        return written
    for (_clip, video), text in zip(items, texts, strict=True):
        target = script_path(video)
        if target.exists() and not overwrite:
            continue
        result = draft_script(cfg, [text], creator=creator, topic_hint=topic)
        target.write_text(result.to_text(), encoding="utf-8")
        written.append(target)
    return written


def list_scripts(job_id: str) -> list[dict]:
    _job, _source, _t, items = job_bundle(job_id)
    out = []
    for clip, video in items:
        path = script_path(video)
        out.append(
            {
                "clip_id": clip.id,
                "rank": clip.rank,
                "title": clip.title,
                "video": str(video),
                "script_path": str(path),
                "script": path.read_text(encoding="utf-8") if path.exists() else "",
            }
        )
    lf = longform_script_path(job_id)
    out.append(
        {
            "clip_id": "longform",
            "rank": 0,
            "title": "Video panjang",
            "video": "",
            "script_path": str(lf),
            "script": lf.read_text(encoding="utf-8") if lf.exists() else "",
        }
    )
    return out


def save_script(job_id: str, clip_id: str, text: str) -> Path:
    if clip_id == "longform":
        target = longform_script_path(job_id)
    else:
        _job, _s, _t, items = job_bundle(job_id)
        match = [v for c, v in items if c.id == clip_id]
        if not match:
            raise ServiceError("Klip tidak ditemukan.")
        target = script_path(match[0])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


# --------------------------------------------------------------------------
# narrate (Shorts)
# --------------------------------------------------------------------------


def narrate(job_id: str, *, title_prefix: str = "") -> list[NarratedClip]:
    from ..pipeline import ffmpeg as ff
    from .metadata import DEFAULT_TAGS, build_description, write_upload_sheet
    from .narration import NarrationScript, mix_voiceover
    from .policy import VideoFacts, evaluate
    from .tts import duration_s, synthesize

    _job, source, _t, items = job_bundle(job_id)
    cfg = settings()
    record = _require_rights(cfg, source)
    results: list[NarratedClip] = []

    for clip, video in items:
        script_file = script_path(video)
        if not script_file.exists():
            continue
        narr = NarrationScript.from_text(script_file.read_text(encoding="utf-8"))
        work = video.with_suffix("")
        work.mkdir(exist_ok=True)
        placements: list[tuple[Path, float]] = []
        if narr.intro:
            placements.append((synthesize(narr.intro, work / "intro.wav", cfg), 0.0))
        if narr.outro:
            outro = synthesize(narr.outro, work / "outro.wav", cfg)
            video_len = ff.probe(video).duration_s
            placements.append((outro, max(0.0, video_len - duration_s(outro) - 0.3)))
        if not placements:
            continue

        out = video.with_name(video.stem + ".narasi.mp4")
        try:
            mix_voiceover(video, placements, out, duck_volume=cfg.cuan.duck_volume)
        except ValueError as exc:
            raise ServiceError(f"{video.name}: {exc}") from exc

        narration_s = sum(duration_s(p) for p, _ in placements)
        title = f"{title_prefix}{clip.title}".strip()
        description = build_description(
            summary=clip.hook or clip.title, records=[record] if record else []
        )
        info = ff.probe(out)
        report = evaluate(
            VideoFacts(
                kind="shorts",
                duration_s=info.duration_s,
                narration_s=narration_s,
                longest_original_s=info.duration_s,
                width=info.width or 0,
                height=info.height or 0,
                title=title,
                description=description,
                rights=[record],
            )
        )
        report_path = out.with_suffix(".cek-kebijakan.md")
        report_path.write_text(report.to_markdown(), encoding="utf-8")
        sheet = out.with_suffix(".upload.txt")
        write_upload_sheet(sheet, title=title, description=description, tags=DEFAULT_TAGS)
        results.append(
            NarratedClip(out, report_path, sheet, report.verdict, report.blocked, report.findings)
        )
    if not results:
        raise ServiceError("Tidak ada naskah. Buat draf naskah dulu lalu edit.")
    return results


# --------------------------------------------------------------------------
# long-form
# --------------------------------------------------------------------------


def longform(job_id: str, *, title: str = "") -> NarratedClip:
    from .longform import build_longform, chapters_text
    from .metadata import DEFAULT_TAGS, build_description, write_upload_sheet
    from .narration import NarrationScript
    from .policy import VideoFacts, evaluate
    from .tts import synthesize

    _job, source, _t, items = job_bundle(job_id)
    cfg = settings()
    record = _require_rights(cfg, source)
    script_file = longform_script_path(job_id)
    if not script_file.exists():
        raise ServiceError("Belum ada naskah video panjang. Buat draf naskah long-form dulu.")
    narr = NarrationScript.from_text(script_file.read_text(encoding="utf-8"))
    work = script_file.parent / "longform_work"
    work.mkdir(exist_ok=True)

    intro = synthesize(narr.intro, work / "intro.wav", cfg) if narr.intro else None
    outro = synthesize(narr.outro, work / "outro.wav", cfg) if narr.outro else None
    bridges = [
        synthesize(b, work / f"bridge{i + 1}.wav", cfg)
        for i, b in enumerate(narr.bridges)
        if b.strip()
    ]
    result = build_longform(
        [v for _, v in items],
        intro=intro,
        bridges=bridges,
        outro=outro,
        output=script_file.parent / "longform.mp4",
        clip_titles=[c.title or f"Bagian {c.rank}" for c, _ in items],
        work_dir=work,
    )
    final_title = title or source.title
    description = build_description(
        summary=final_title,
        records=[record] if record else [],
        chapters=chapters_text(result.chapters),
        hashtags=["indonesia", "pembahasan"],
    )
    report = evaluate(
        VideoFacts(
            kind="longform",
            duration_s=result.duration_s,
            narration_s=result.narration_s,
            longest_original_s=result.longest_original_s,
            title=final_title,
            description=description,
            rights=[record],
        )
    )
    report_path = result.path.with_suffix(".cek-kebijakan.md")
    report_path.write_text(report.to_markdown(), encoding="utf-8")
    sheet = result.path.with_suffix(".upload.txt")
    write_upload_sheet(sheet, title=final_title, description=description, tags=DEFAULT_TAGS)
    return NarratedClip(
        result.path, report_path, sheet, report.verdict, report.blocked, report.findings
    )


# --------------------------------------------------------------------------
# trends
# --------------------------------------------------------------------------


def trends(
    *,
    region: str = "ID",
    keywords: list[str] | None = None,
    hours: int = 48,
    category: str = "",
    angles: bool = False,
) -> tuple[Path, dict]:
    import asyncio
    import json
    from datetime import date

    from ..config import YOUTUBE_KEY, SecretError, require_secret
    from ..providers import DetectionConfig, build_provider
    from . import creators as creators_mod
    from .trends import (
        ANGLE_PROMPT,
        TrendError,
        YouTubeClient,
        angle_prompt_input,
        build_report,
        report_markdown,
    )

    cfg = settings()
    try:
        client = YouTubeClient(require_secret(YOUTUBE_KEY, cfg) or "")
    except SecretError as exc:
        raise TrendError(str(exc)) from exc
    videos = client.most_popular(region, category=category)
    for kw in keywords or []:
        videos += client.search_recent(kw, region, hours=hours)
    report = build_report(
        videos, creators_mod.load_all(), region=region, quota_used=client.quota_used
    )

    angle_text = ""
    if angles:
        provider = build_provider(settings=cfg)
        angle_text = asyncio.run(
            provider._complete(ANGLE_PROMPT, angle_prompt_input(report), DetectionConfig())
        )

    out_dir = paths.root() / "trends"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{date.today().isoformat()}-{region}"
    md = out_dir / f"{stem}.md"
    md.write_text(report_markdown(report, angles=angle_text), encoding="utf-8")
    data = report.to_dict() | {"angles": angle_text, "report_path": str(md)}
    (out_dir / f"{stem}.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return md, data

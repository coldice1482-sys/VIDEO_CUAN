"""``autoclip cuan ...`` commands.

Typical flow (Shorts)::

    autoclip clip "D:\\sumber\\podcast.mp4"           # clips + captions, prints job id
    autoclip cuan sources                             # find the source id
    autoclip cuan rights add <source_id> ...          # record the creator's permission
    autoclip cuan script <job_id>                     # LLM drafts narration -> .naskah.txt
    (edit the .naskah.txt files in your own words)
    autoclip cuan narrate <job_id>                    # voice + mix + policy report + upload sheet

Long-form::

    autoclip clip "D:\\sumber\\podcast.mp4" --ratio 16:9
    autoclip cuan script <job_id> --longform
    autoclip cuan longform <job_id>
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from .. import config, db, paths
from . import rights as rights_mod

cuan_app = typer.Typer(
    help="VIDEO_CUAN: izin kreator, narasi TTS Indonesia, cek kebijakan, long-form.",
    no_args_is_help=True,
)
rights_app = typer.Typer(help="Catatan izin kreator per sumber video.", no_args_is_help=True)
cuan_app.add_typer(rights_app, name="rights")
console = Console()


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _job_bundle(job_id: str):
    """Return (job, source, transcript, [(clip, export_path)]) for a finished job."""
    from ..db import store
    from ..pipeline.transcript import Transcript

    db.init()
    job = store.get_job(job_id)
    if job is None:
        console.print(f"[red]Job {job_id} tidak ditemukan.[/red] Lihat `autoclip jobs`.")
        raise typer.Exit(1)
    source = store.get_source(job.source_id)
    t_row = store.get_transcript(job_id)
    if source is None or t_row is None:
        console.print("[red]Job ini belum selesai ditranskripsi.[/red]")
        raise typer.Exit(1)
    transcript = Transcript.load(Path(t_row.json_path))
    items = []
    for clip in store.list_clips(job_id):
        exports = store.list_exports(clip.id)
        if exports:
            items.append((clip, Path(exports[-1].path)))
    if not items:
        console.print("[red]Belum ada klip yang diekspor untuk job ini.[/red]")
        raise typer.Exit(1)
    items.sort(key=lambda pair: pair[0].rank)
    return job, source, transcript, items


def _settings():
    from .modes import apply_mode

    return apply_mode(config.load())


def _script_path(video: Path) -> Path:
    return video.with_suffix(".naskah.txt")


def _print_report(report) -> None:
    style = {"block": "red", "warn": "yellow", "ok": "green"}
    for f in report.findings:
        console.print(f"[{style[f.level]}]{f.level.upper():5}[/] {f.area}: {f.message}")
    console.print(f"\n[bold]{report.verdict}[/bold]")


# --------------------------------------------------------------------------
# mode
# --------------------------------------------------------------------------


@cuan_app.command()
def mode(
    value: str = typer.Argument("", help="offline atau online. Kosongkan untuk melihat."),
    llm: str = typer.Option(
        "", "--llm", help="LLM untuk mode online: gemini (default) atau anthropic (Claude)."
    ),
) -> None:
    """Lihat/ubah mode: offline (Ollama + Piper) atau online (Gemini/Claude + Google TTS)."""
    settings = config.load()
    if value:
        if value not in ("offline", "online"):
            console.print("[red]Pilih offline atau online.[/red]")
            raise typer.Exit(2)
        settings.cuan.mode = value  # type: ignore[assignment]
    if llm:
        if llm not in ("gemini", "anthropic", "openai"):
            console.print("[red]Pilih gemini, anthropic, atau openai.[/red]")
            raise typer.Exit(2)
        settings.cuan.online_provider = llm  # type: ignore[assignment]
    if value or llm:
        config.save(settings)
    c = settings.cuan
    llm = c.online_provider if c.mode == "online" else c.offline_provider
    tts = "Google Cloud TTS" if c.mode == "online" else "Piper"
    console.print(f"Mode: [bold]{c.mode}[/bold] — LLM: {llm}, TTS: {tts}")


# --------------------------------------------------------------------------
# sources and rights
# --------------------------------------------------------------------------


@cuan_app.command()
def sources(limit: int = typer.Option(20, "--limit", "-n")) -> None:
    """Daftar sumber video beserta status izinnya."""
    from ..db import store

    db.init()
    table = Table(header_style="bold")
    for col in ("Source ID", "Judul", "Izin"):
        table.add_column(col)
    for s in store.list_sources(limit):
        issues = rights_mod.check(rights_mod.load(s.id))
        status = (
            "[red]BLOCK[/red]"
            if any(i.level == "block" for i in issues)
            else ("[yellow]catatan[/yellow]" if issues else "[green]OK[/green]")
        )
        table.add_row(s.id, s.title[:50], status)
    console.print(table)


@rights_app.command("add")
def rights_add(
    source_id: str = typer.Argument(...),
    creator: str = typer.Option(..., "--creator", help="Nama kreator/channel."),
    channel_url: str = typer.Option("", "--channel"),
    permission_type: str = typer.Option(
        "written_permission",
        "--type",
        help="written_permission | clipping_program | own_content | creative_commons",
    ),
    proof: str = typer.Option("", "--proof", help="Link atau path bukti izin."),
    terms: str = typer.Option("", "--terms", help="Syarat kreator, dengan kata-katamu."),
    monetize: bool = typer.Option(False, "--monetize/--no-monetize"),
    credit_required: bool = typer.Option(True, "--credit/--no-credit"),
    credit_text: str = typer.Option("", "--credit-text"),
    max_segment: float = typer.Option(0.0, "--max-segment", help="Batas detik per potongan."),
    expires: str = typer.Option("", "--expires", help="YYYY-MM-DD, kosong = tidak ada."),
) -> None:
    """Simpan catatan izin kreator untuk satu sumber video."""
    record = rights_mod.RightsRecord(
        source_id=source_id,
        creator_name=creator,
        channel_url=channel_url,
        permission_type=permission_type,  # type: ignore[arg-type]
        proof=proof,
        terms=terms,
        monetization_allowed=monetize,
        credit_required=credit_required,
        credit_text=credit_text,
        max_segment_s=max_segment,
        expires=date.fromisoformat(expires) if expires else None,
    )
    path = rights_mod.save(record)
    console.print(f"[green]Tersimpan[/green] {path}")
    for issue in rights_mod.check(record):
        console.print(f"[yellow]{issue.level.upper()}[/yellow] {issue.message}")


@rights_app.command("show")
def rights_show(source_id: str = typer.Argument(...)) -> None:
    record = rights_mod.load(source_id)
    if record is None:
        console.print("[red]Belum ada catatan izin.[/red]")
        raise typer.Exit(1)
    console.print_json(record.model_dump_json())


# --------------------------------------------------------------------------
# tts
# --------------------------------------------------------------------------


@cuan_app.command()
def tts(
    text: str = typer.Argument(..., help="Teks yang dibacakan."),
    output: Path = typer.Option(Path("narasi.wav"), "--out", "-o"),
    backend: str = typer.Option("", "--backend", help="piper atau google (default: ikut mode)"),
) -> None:
    """Uji suara TTS Indonesia."""
    from .tts import TTSError, synthesize

    try:
        path = synthesize(text, output, _settings(), backend=backend or None)
    except TTSError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"[green]OK[/green] {path}")


# --------------------------------------------------------------------------
# script / narrate (Shorts)
# --------------------------------------------------------------------------


@cuan_app.command()
def script(
    job_id: str = typer.Argument(...),
    longform: bool = typer.Option(False, "--longform", help="Satu naskah untuk semua klip."),
    topic: str = typer.Option("", "--topic", help="Catatan topik untuk penulis naskah."),
    overwrite: bool = typer.Option(False, "--overwrite"),
) -> None:
    """Buat draf naskah narasi (.naskah.txt) yang WAJIB kamu edit sebelum narrate."""
    from .narration import draft_script

    job, source, transcript, items = _job_bundle(job_id)
    record = rights_mod.load(source.id)
    creator = record.creator_name if record else (source.channel or "")
    settings = _settings()

    texts = [transcript.text_between(c.start_word, c.end_word) for c, _ in items]
    if longform:
        target = paths.exports_dir() / job_id / "longform.naskah.txt"
        if target.exists() and not overwrite:
            console.print(f"Sudah ada: {target} (pakai --overwrite)")
            return
        result = draft_script(settings, texts, creator=creator, topic_hint=topic, longform=True)
        target.write_text(result.to_text(), encoding="utf-8")
        console.print(f"[green]Draf[/green] {target}")
    else:
        for (_clip, video), text in zip(items, texts, strict=True):
            target = _script_path(video)
            if target.exists() and not overwrite:
                console.print(f"Lewati (sudah ada): {target.name}")
                continue
            result = draft_script(settings, [text], creator=creator, topic_hint=topic)
            target.write_text(result.to_text(), encoding="utf-8")
            console.print(f"[green]Draf[/green] {target}")
    console.print(
        "\n[yellow]Edit naskahnya dengan kata-katamu sendiri sebelum `cuan narrate`.[/yellow]"
    )


@cuan_app.command()
def narrate(
    job_id: str = typer.Argument(...),
    title_prefix: str = typer.Option("", "--title-prefix"),
) -> None:
    """Suarakan naskah, campur ke tiap klip, lalu tulis laporan kebijakan + lembar upload."""
    from .metadata import DEFAULT_TAGS, build_description, write_upload_sheet
    from .narration import NarrationScript, mix_voiceover
    from .policy import VideoFacts, evaluate
    from .tts import TTSError, duration_s, synthesize

    job, source, _transcript, items = _job_bundle(job_id)
    settings = _settings()
    record = rights_mod.load(source.id)
    if settings.cuan.require_rights_record and record is None:
        console.print(
            f"[red]Sumber {source.id} belum punya catatan izin.[/red] "
            "Jalankan `autoclip cuan rights add` dulu."
        )
        raise typer.Exit(1)

    for clip, video in items:
        script_file = _script_path(video)
        if not script_file.exists():
            console.print(f"[yellow]Lewati {video.name}: belum ada naskah.[/yellow]")
            continue
        narr = NarrationScript.from_text(script_file.read_text(encoding="utf-8"))
        work = video.with_suffix("")
        work.mkdir(exist_ok=True)
        placements: list[tuple[Path, float]] = []
        try:
            if narr.intro:
                placements.append((synthesize(narr.intro, work / "intro.wav", settings), 0.0))
            if narr.outro:
                outro = synthesize(narr.outro, work / "outro.wav", settings)
                from ..pipeline import ffmpeg as ff

                video_len = ff.probe(video).duration_s
                placements.append((outro, max(0.0, video_len - duration_s(outro) - 0.3)))
        except TTSError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc

        out = video.with_name(video.stem + ".narasi.mp4")
        try:
            mix_voiceover(video, placements, out, duck_volume=settings.cuan.duck_volume)
        except ValueError as exc:
            console.print(f"[red]{video.name}: {exc}[/red]")
            continue

        narration_s = sum(duration_s(p) for p, _ in placements)
        title = f"{title_prefix}{clip.title}".strip()
        description = build_description(
            summary=clip.hook or clip.title, records=[record] if record else []
        )
        from ..pipeline import ffmpeg as ff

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
        out.with_suffix(".cek-kebijakan.md").write_text(report.to_markdown(), encoding="utf-8")
        write_upload_sheet(
            out.with_suffix(".upload.txt"),
            title=title,
            description=description,
            tags=DEFAULT_TAGS,
        )
        console.print(f"\n[bold]{out.name}[/bold]")
        _print_report(report)


# --------------------------------------------------------------------------
# long-form
# --------------------------------------------------------------------------


@cuan_app.command()
def longform(
    job_id: str = typer.Argument(...),
    title: str = typer.Option("", "--title"),
) -> None:
    """Gabungkan klip job ini jadi satu video 16:9 dengan narasi pembuka, jembatan, penutup."""
    from .longform import build_longform, chapters_text
    from .metadata import DEFAULT_TAGS, build_description, write_upload_sheet
    from .narration import NarrationScript
    from .policy import VideoFacts, evaluate
    from .tts import TTSError, synthesize

    job, source, _t, items = _job_bundle(job_id)
    settings = _settings()
    record = rights_mod.load(source.id)
    if settings.cuan.require_rights_record and record is None:
        console.print("[red]Sumber belum punya catatan izin.[/red]")
        raise typer.Exit(1)

    export_dir = paths.exports_dir() / job_id
    script_file = export_dir / "longform.naskah.txt"
    if not script_file.exists():
        console.print(
            "[red]Belum ada naskah.[/red] Jalankan `autoclip cuan script <job> --longform`."
        )
        raise typer.Exit(1)
    narr = NarrationScript.from_text(script_file.read_text(encoding="utf-8"))
    work = export_dir / "longform_work"
    work.mkdir(exist_ok=True)

    try:
        intro = synthesize(narr.intro, work / "intro.wav", settings) if narr.intro else None
        outro = synthesize(narr.outro, work / "outro.wav", settings) if narr.outro else None
        bridges = [
            synthesize(b, work / f"bridge{i + 1}.wav", settings)
            for i, b in enumerate(narr.bridges)
            if b.strip()
        ]
    except TTSError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc

    with console.status("[cyan]Merakit video panjang..."):
        result = build_longform(
            [v for _, v in items],
            intro=intro,
            bridges=bridges,
            outro=outro,
            output=export_dir / "longform.mp4",
            clip_titles=[c.title or f"Bagian {c.rank}" for c, _ in items],
            work_dir=work,
        )

    chapters = chapters_text(result.chapters)
    final_title = title or source.title
    description = build_description(
        summary=final_title,
        records=[record] if record else [],
        chapters=chapters,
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
    result.path.with_suffix(".cek-kebijakan.md").write_text(report.to_markdown(), encoding="utf-8")
    write_upload_sheet(
        result.path.with_suffix(".upload.txt"),
        title=final_title,
        description=description,
        tags=DEFAULT_TAGS,
    )
    console.print(f"[green]Selesai[/green] {result.path} ({result.duration_s / 60:.1f} menit)")
    _print_report(report)


# --------------------------------------------------------------------------
# standalone check
# --------------------------------------------------------------------------


@cuan_app.command()
def check(
    video: Path = typer.Argument(..., exists=True),
    source_id: list[str] = typer.Option(..., "--source-id", "-s"),
    kind: str = typer.Option("shorts", "--kind", help="shorts atau longform"),
    narration_s: float = typer.Option(..., "--narration-s", help="Total detik narasimu."),
    longest_original_s: float = typer.Option(0.0, "--longest-original-s"),
    title: str = typer.Option("", "--title"),
    description_file: Path | None = typer.Option(None, "--description"),
) -> None:
    """Cek kebijakan untuk video yang kamu edit sendiri di luar tool ini."""
    from ..pipeline import ffmpeg as ff
    from .policy import VideoFacts, evaluate

    info = ff.probe(video)
    report = evaluate(
        VideoFacts(
            kind=kind,  # type: ignore[arg-type]
            duration_s=info.duration_s,
            narration_s=narration_s,
            longest_original_s=longest_original_s or info.duration_s,
            width=info.width or 0,
            height=info.height or 0,
            title=title,
            description=description_file.read_text(encoding="utf-8") if description_file else "",
            rights=[rights_mod.load(s) for s in source_id],
        )
    )
    _print_report(report)
    if report.blocked:
        raise typer.Exit(1)

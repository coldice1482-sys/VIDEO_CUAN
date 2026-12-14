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

from .. import config, db
from . import rights as rights_mod

cuan_app = typer.Typer(
    help="VIDEO_CUAN: izin kreator, narasi TTS Indonesia, cek kebijakan, long-form.",
    no_args_is_help=True,
)
rights_app = typer.Typer(help="Catatan izin kreator per sumber video.", no_args_is_help=True)
cuan_app.add_typer(rights_app, name="rights")
creators_app = typer.Typer(help="Daftar kreator yang mengizinkan clipping.", no_args_is_help=True)
cuan_app.add_typer(creators_app, name="creators")
console = Console()


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _settings():
    from .service import settings

    return settings()


def _print_findings(findings, verdict: str) -> None:
    style = {"block": "red", "warn": "yellow", "ok": "green"}
    for f in findings:
        console.print(f"[{style[f.level]}]{f.level.upper():5}[/] {f.area}: {f.message}")
    console.print(f"\n[bold]{verdict}[/bold]")


def _print_report(report) -> None:
    _print_findings(report.findings, report.verdict)


# --------------------------------------------------------------------------
# mode
# --------------------------------------------------------------------------


@cuan_app.command()
def mode(
    value: str = typer.Argument("", help="offline atau online. Kosongkan untuk melihat."),
    llm: str = typer.Option(
        "", "--llm", help="LLM untuk mode online: gemini (default) atau anthropic (Claude)."
    ),
    model: str = typer.Option(
        "",
        "--model",
        help="Ganti model untuk LLM online, mis. gemini-3.5-flash-lite atau claude-opus-5-5.",
    ),
    fallback_model: str = typer.Option(
        None,
        "--fallback-model",
        help="Model Gemini cadangan saat model utama sibuk (503/429). Isi 'none' untuk mematikan.",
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
    if model:
        model = model.strip().removeprefix("models/")
        settings.provider(settings.cuan.online_provider).model = model
    if fallback_model is not None:
        fb = fallback_model.strip().removeprefix("models/")
        settings.provider("gemini").fallback_model = "" if fb.lower() in ("", "none") else fb
    if value or llm or model or fallback_model is not None:
        config.save(settings)
    c = settings.cuan
    llm = c.online_provider if c.mode == "online" else c.offline_provider
    llm_model = settings.provider(llm).model or "default"
    tts = "Google Cloud TTS" if c.mode == "online" else "Piper"
    console.print(f"Mode: [bold]{c.mode}[/bold] — LLM: {llm} ({llm_model}), TTS: {tts}")
    if c.online_provider == "gemini":
        gem = settings.provider("gemini")
        console.print(
            f"[dim]Transkripsi Gemini juga memakai {gem.model}; "
            f"cadangan: {gem.fallback_model or 'tidak ada'}.[/dim]"
        )


@cuan_app.command()
def transcription(
    value: str = typer.Argument("", help="auto | local | gemini | google_stt"),
) -> None:
    """Pilih tempat transkripsi: lokal (Whisper) atau cloud (Gemini / Google STT)."""
    from .cloud_asr import backend_name

    settings = config.load()
    if value:
        if value not in ("auto", "local", "gemini", "google_stt"):
            console.print("[red]Pilih auto, local, gemini, atau google_stt.[/red]")
            raise typer.Exit(2)
        settings.cuan.transcription = value  # type: ignore[assignment]
        config.save(settings)
    console.print(
        f"Transkripsi: [bold]{settings.cuan.transcription}[/bold] "
        f"(dipakai sekarang: {backend_name(settings)})"
    )
    if backend_name(settings) != "local":
        from .cloud_asr import EXPERIMENTAL_NOTE

        console.print(f"[yellow]{EXPERIMENTAL_NOTE}[/yellow]")


@cuan_app.command()
def whisper(
    model: str = typer.Option("", "--model", help="tiny | base | small | medium"),
    compute_type: str = typer.Option(
        "", "--compute-type", help="int8 | float32 | (kosong = otomatis). Coba float32 kalau crash."
    ),
    vad: bool | None = typer.Option(None, "--vad/--no-vad", help="Matikan VAD kalau crash."),
    language: str = typer.Option("", "--language", help="Kode bahasa, mis. id. 'auto' = deteksi."),
) -> None:
    """Atur Whisper lokal (untuk PC lama yang crash saat transkripsi)."""
    settings = config.load()
    w = settings.whisper
    if model:
        w.model = model
    if compute_type:
        w.compute_type = "" if compute_type == "auto" else compute_type
    if vad is not None:
        w.vad_filter = vad
    if language:
        w.language = "" if language == "auto" else language
    if model or compute_type or vad is not None or language:
        config.save(settings)
    console.print(
        f"Whisper: model={w.model} compute_type={w.compute_type or 'otomatis'} "
        f"vad={'on' if w.vad_filter else 'off'} bahasa={w.language or 'otomatis'}"
    )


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
# script / narrate / long-form (thin wrappers over service.py)
# --------------------------------------------------------------------------


def _fail(exc: Exception) -> None:
    console.print(f"[red]{exc}[/red]")
    raise typer.Exit(1) from exc


@cuan_app.command()
def script(
    job_id: str = typer.Argument(...),
    longform: bool = typer.Option(False, "--longform", help="Satu naskah untuk semua klip."),
    topic: str = typer.Option("", "--topic", help="Catatan topik untuk penulis naskah."),
    overwrite: bool = typer.Option(False, "--overwrite"),
) -> None:
    """Buat draf naskah narasi (.naskah.txt) yang WAJIB kamu edit sebelum narrate."""
    from .service import ServiceError, draft_scripts

    try:
        written = draft_scripts(job_id, longform=longform, topic=topic, overwrite=overwrite)
    except ServiceError as exc:
        _fail(exc)
    for path in written:
        console.print(f"[green]Draf[/green] {path}")
    if not written:
        console.print("Semua naskah sudah ada (pakai --overwrite untuk menulis ulang).")
    console.print("\n[yellow]Edit naskahnya dengan kata-katamu sendiri sebelum narrate.[/yellow]")


@cuan_app.command()
def narrate(
    job_id: str = typer.Argument(...),
    title_prefix: str = typer.Option("", "--title-prefix"),
) -> None:
    """Suarakan naskah, campur ke tiap klip, lalu tulis laporan kebijakan + lembar upload."""
    from .service import ServiceError
    from .service import narrate as run
    from .tts import TTSError

    try:
        results = run(job_id, title_prefix=title_prefix)
    except (ServiceError, TTSError) as exc:
        _fail(exc)
    for r in results:
        console.print(f"\n[bold]{r.video.name}[/bold]")
        _print_findings(r.findings, r.verdict)


@cuan_app.command()
def longform(
    job_id: str = typer.Argument(...),
    title: str = typer.Option("", "--title"),
) -> None:
    """Gabungkan klip job ini jadi satu video 16:9 dengan narasi pembuka, jembatan, penutup."""
    from .service import ServiceError
    from .service import longform as run
    from .tts import TTSError

    try:
        with console.status("[cyan]Merakit video panjang..."):
            r = run(job_id, title=title)
    except (ServiceError, TTSError) as exc:
        _fail(exc)
    console.print(f"[green]Selesai[/green] {r.video}")
    _print_findings(r.findings, r.verdict)


# --------------------------------------------------------------------------
# creators (permission list) and trends
# --------------------------------------------------------------------------


@creators_app.command("add")
def creators_add(
    name: str = typer.Argument(..., help="Nama kreator/channel persis seperti di YouTube."),
    channel_id: str = typer.Option("", "--channel-id", help="UC... (paling akurat)."),
    handle: str = typer.Option("", "--handle", help="@handle"),
    monetize: bool = typer.Option(False, "--monetize/--no-monetize"),
    terms: str = typer.Option("", "--terms"),
    proof: str = typer.Option("", "--proof"),
) -> None:
    """Tambah/ubah kreator di daftar izin."""
    from .creators import Creator, upsert

    path = upsert(
        Creator(
            name=name,
            channel_id=channel_id,
            handle=handle,
            monetization_allowed=monetize,
            terms=terms,
            proof=proof,
        )
    )
    console.print(f"[green]Tersimpan[/green] {path}")


@creators_app.command("list")
def creators_list() -> None:
    """Tampilkan daftar izin kreator."""
    from .creators import load_all

    table = Table(header_style="bold")
    for col in ("Nama", "Channel ID", "Monetisasi", "Syarat"):
        table.add_column(col)
    for c in load_all():
        table.add_row(
            c.name,
            c.channel_id or c.handle,
            "ya" if c.monetization_allowed else "tidak",
            c.terms[:50],
        )
    console.print(table)


@cuan_app.command()
def trends(
    keyword: list[str] = typer.Option(
        [], "--keyword", "-k", help="Kata kunci (100 unit kuota/kata)."
    ),
    hours: int = typer.Option(48, "--hours", help="Jendela waktu untuk pencarian kata kunci."),
    region: str = typer.Option("ID", "--region"),
    category: str = typer.Option("", "--category", help="ID kategori, mis. 25 = Berita."),
    angles: bool = typer.Option(False, "--angles", help="Minta LLM mengusulkan sudut pandang."),
) -> None:
    """Analisis tren YouTube Indonesia + tandai kreator yang ada di daftar izin."""
    from .service import trends as run
    from .trends import TrendError

    try:
        path, data = run(
            region=region, keywords=keyword, hours=hours, category=category, angles=angles
        )
    except TrendError as exc:
        _fail(exc)
    console.print("[bold]Topik naik:[/bold] " + ", ".join(t["topic"] for t in data["topics"]))
    table = Table(header_style="bold")
    for col in ("#", "Skor", "Views/jam", "Judul", "Channel", "Izin"):
        table.add_column(col)
    for i, v in enumerate(data["videos"][:15], 1):
        table.add_row(
            str(i),
            f"{v['score']:.2f}",
            f"{v['views_per_hour']:,.0f}",
            v["title"][:50],
            v["channel_title"][:20],
            "[green]ya[/green]" if v["permitted_creator"] else "-",
        )
    console.print(table)
    console.print(f"\nKuota terpakai: {data['quota_used']} unit. Laporan: {path}")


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

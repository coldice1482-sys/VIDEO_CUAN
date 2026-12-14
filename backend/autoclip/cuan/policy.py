"""Pre-upload policy gate.

Checks a finished video against the YouTube rules that most often sink clip
channels: copyright/permission, reused content (no added value), inauthentic
"mass-produced" content, misleading metadata, and synthetic-media disclosure.

Honesty note: YouTube publishes **no numeric thresholds** for "enough added
value". The ratios below are this project's own conservative rules of thumb,
not YouTube's. Passing this gate lowers risk; it does not guarantee YPP approval.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from .rights import RightsRecord
from .rights import check as check_rights

Level = Literal["block", "warn", "ok"]

#: Shorts may be up to 3 minutes (YouTube, since Oct 2024).
SHORTS_MAX_S = 180.0
#: Rules of thumb (ours, not YouTube's).
SHORTS_MIN_NARRATION_RATIO = 0.15
SHORTS_MIN_NARRATION_S = 3.0
LONGFORM_BLOCK_NARRATION_RATIO = 0.10
LONGFORM_WARN_NARRATION_RATIO = 0.25
LONGFORM_WARN_SEGMENT_S = 120.0

_CLICKBAIT = re.compile(
    r"\b(terbongkar|gempar|heboh|mengejutkan|dijamin|100%|pasti viral|bikin nangis)\b",
    re.IGNORECASE,
)


@dataclass
class VideoFacts:
    kind: Literal["shorts", "longform"]
    duration_s: float
    narration_s: float
    longest_original_s: float
    width: int = 0
    height: int = 0
    title: str = ""
    description: str = ""
    rights: list[RightsRecord | None] = field(default_factory=list)
    synthetic_voice: bool = True
    voice_imitates_real_person: bool = False
    made_real_person_say_things: bool = False


@dataclass
class Finding:
    level: Level
    area: str
    message: str


@dataclass
class PolicyReport:
    findings: list[Finding]

    @property
    def blocked(self) -> bool:
        return any(f.level == "block" for f in self.findings)

    @property
    def verdict(self) -> str:
        if self.blocked:
            return "DITOLAK — jangan diunggah sebelum poin BLOCK diperbaiki."
        if any(f.level == "warn" for f in self.findings):
            return "BOLEH DENGAN CATATAN — tinjau poin WARN dulu."
        return "LOLOS pemeriksaan otomatis — tetap tonton ulang sebelum unggah."

    def to_markdown(self) -> str:
        icon = {"block": "❌ BLOCK", "warn": "⚠️ WARN", "ok": "✅ OK"}
        lines = [f"# Cek kebijakan YouTube\n\n**{self.verdict}**\n"]
        for f in self.findings:
            lines.append(f"- {icon[f.level]} — **{f.area}**: {f.message}")
        lines.append(
            "\n_Batas angka di atas adalah aturan internal proyek ini, bukan angka resmi "
            "YouTube. YouTube menilai secara manual saat review YPP._"
        )
        lines.append(
            "\nCek manual tambahan: tonton penuh; pastikan tidak ada musik berlisensi di "
            "latar; jangan unggah puluhan video dengan template identik per hari."
        )
        return "\n".join(lines) + "\n"


def evaluate(facts: VideoFacts) -> PolicyReport:
    findings: list[Finding] = []
    add = findings.append

    # --- Permission ------------------------------------------------------
    if not facts.rights:
        add(Finding("block", "Izin", "Tidak ada sumber yang tercatat untuk video ini."))
    for record in facts.rights:
        for issue in check_rights(record):
            add(Finding(issue.level, "Izin", issue.message))
        if record and record.max_segment_s and facts.longest_original_s > record.max_segment_s:
            add(
                Finding(
                    "block",
                    "Izin",
                    f"Potongan asli terpanjang {facts.longest_original_s:.0f}s melebihi batas "
                    f"kreator {record.creator_name} ({record.max_segment_s:.0f}s).",
                )
            )
        if record and record.credit_required:
            needle = record.credit_line().lower()[:40]
            name = record.creator_name.lower()
            desc = facts.description.lower()
            if needle not in desc and name not in desc:
                add(
                    Finding(
                        "block",
                        "Kredit",
                        f"Deskripsi belum mencantumkan kredit untuk {record.creator_name}.",
                    )
                )

    # --- Format ----------------------------------------------------------
    if facts.kind == "shorts":
        if facts.duration_s > SHORTS_MAX_S:
            add(
                Finding("block", "Format", f"Shorts maksimal 3 menit; ini {facts.duration_s:.0f}s.")
            )
        if facts.width and facts.height and facts.width > facts.height:
            add(Finding("warn", "Format", "Video horizontal tidak akan tampil sebagai Shorts."))

    # --- Added value (reused content) ------------------------------------
    ratio = facts.narration_s / facts.duration_s if facts.duration_s else 0.0
    pct = f"{ratio * 100:.0f}%"
    if facts.kind == "shorts":
        if facts.narration_s < SHORTS_MIN_NARRATION_S or ratio < SHORTS_MIN_NARRATION_RATIO:
            add(
                Finding(
                    "warn",
                    "Nilai tambah",
                    f"Narasi/komentar hanya {facts.narration_s:.0f}s ({pct}). Klip tanpa "
                    "komentar berisiko dinilai reused content.",
                )
            )
        else:
            add(Finding("ok", "Nilai tambah", f"Narasi {facts.narration_s:.0f}s ({pct})."))
    else:
        if ratio < LONGFORM_BLOCK_NARRATION_RATIO:
            add(
                Finding(
                    "block",
                    "Nilai tambah",
                    f"Komentar sendiri hanya {pct} dari durasi. Ini kompilasi, bukan karya baru.",
                )
            )
        elif ratio < LONGFORM_WARN_NARRATION_RATIO:
            add(Finding("warn", "Nilai tambah", f"Komentar sendiri {pct}; usahakan ≥25%."))
        else:
            add(Finding("ok", "Nilai tambah", f"Komentar sendiri {pct} dari durasi."))
        if facts.longest_original_s > LONGFORM_WARN_SEGMENT_S:
            add(
                Finding(
                    "warn",
                    "Nilai tambah",
                    f"Ada potongan asli {facts.longest_original_s:.0f}s tanpa jeda komentar. "
                    "Pecah dengan narasi.",
                )
            )

    # --- Synthetic media -------------------------------------------------
    if facts.voice_imitates_real_person or facts.made_real_person_say_things:
        add(
            Finding(
                "block",
                "Konten sintetis",
                "Suara/isi meniru orang sungguhan. Wajib label 'altered or synthetic content' "
                "dan berisiko melanggar kebijakan peniruan. Jangan lakukan.",
            )
        )
    elif facts.synthetic_voice:
        add(
            Finding(
                "warn",
                "Konten sintetis",
                "Narasi memakai suara TTS. Tidak meniru orang nyata, tapi naskah wajib kamu "
                "tulis ulang sendiri; naskah AI generik + suara AI di banyak video adalah pola "
                "'inauthentic content'.",
            )
        )

    # --- Metadata --------------------------------------------------------
    if facts.title:
        letters = [c for c in facts.title if c.isalpha()]
        caps = sum(c.isupper() for c in letters) / len(letters) if letters else 0
        if caps > 0.6 and len(letters) > 10:
            add(Finding("warn", "Metadata", "Judul hampir semua huruf kapital."))
        if _CLICKBAIT.search(facts.title):
            add(
                Finding(
                    "warn",
                    "Metadata",
                    "Judul memakai kata clickbait. Pastikan isi video benar-benar sesuai.",
                )
            )
    else:
        add(Finding("warn", "Metadata", "Judul belum diisi."))

    return PolicyReport(findings)

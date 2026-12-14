"""Creator permission records.

Every source video must come from a creator who allowed clipping. The record is
the evidence you will need if a claim, strike or YPP review ever asks "where did
this footage come from and who said you could use it".

Records are plain JSON files under ``<home>/rights/<source_id>.json`` so they can
be backed up, read and edited without the app.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .. import paths

PermissionType = Literal[
    "written_permission",  # chat/email/DM from the creator saying yes
    "clipping_program",  # creator's public clipping program with published terms
    "own_content",  # you made it
    "creative_commons",  # CC BY on YouTube (attribution required)
]


class RightsRecord(BaseModel):
    source_id: str
    creator_name: str
    channel_url: str = ""
    permission_type: PermissionType
    #: Link or local path to the proof: screenshot, email, terms page.
    proof: str = ""
    #: The creator's terms in your own words (e.g. "max 60s, wajib tag, no reupload full").
    terms: str = ""
    monetization_allowed: bool = False
    credit_required: bool = True
    #: Text to put in the description, e.g. "Sumber: @namakreator (izin clipping)".
    credit_text: str = ""
    #: Longest single original segment the creator allows, in seconds. 0 = no limit given.
    max_segment_s: float = 0.0
    expires: date | None = None
    notes: str = ""

    def credit_line(self) -> str:
        if self.credit_text:
            return self.credit_text
        suffix = f" {self.channel_url}" if self.channel_url else ""
        return f"Sumber video: {self.creator_name}{suffix} (dengan izin kreator)"


class RightsIssue(BaseModel):
    level: Literal["block", "warn"]
    message: str


def rights_dir() -> Path:
    return paths.root() / "rights"


def record_path(source_id: str) -> Path:
    return rights_dir() / f"{source_id}.json"


def save(record: RightsRecord) -> Path:
    path = record_path(record.source_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(record.model_dump_json(indent=2), encoding="utf-8")
    return path


def load(source_id: str) -> RightsRecord | None:
    path = record_path(source_id)
    if not path.exists():
        return None
    return RightsRecord.model_validate(json.loads(path.read_text(encoding="utf-8")))


def check(record: RightsRecord | None, *, today: date | None = None) -> list[RightsIssue]:
    """Return problems with a record. Any ``block`` means do not publish."""
    today = today or date.today()
    if record is None:
        return [
            RightsIssue(
                level="block",
                message=(
                    "Tidak ada catatan izin kreator untuk sumber ini. Jalankan "
                    "`autoclip cuan rights add <source_id>` dulu."
                ),
            )
        ]

    issues: list[RightsIssue] = []
    if record.permission_type != "own_content" and not record.proof.strip():
        issues.append(
            RightsIssue(
                level="block",
                message="Bukti izin kosong. Simpan screenshot/email/link syarat kreator.",
            )
        )
    if not record.monetization_allowed:
        issues.append(
            RightsIssue(
                level="block",
                message=(
                    "Kreator belum mengizinkan monetisasi. Klip boleh dibuat, tapi jangan "
                    "diunggah ke channel yang dimonetisasi."
                ),
            )
        )
    if record.expires is not None and record.expires < today:
        issues.append(
            RightsIssue(level="block", message=f"Izin sudah kedaluwarsa ({record.expires}).")
        )
    if record.permission_type == "creative_commons" and not record.credit_required:
        issues.append(
            RightsIssue(level="warn", message="CC BY selalu mewajibkan atribusi. Isi kredit.")
        )
    if not record.terms.strip():
        issues.append(
            RightsIssue(
                level="warn",
                message="Syarat kreator belum dicatat (durasi maksimal, wajib tag, dll).",
            )
        )
    return issues

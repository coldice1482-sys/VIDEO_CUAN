"""Draft upload metadata: title, description with credit and chapters, tags.

Template-based on purpose: the credit line and disclosure must be exact every
time, which is not something to leave to an LLM.
"""

from __future__ import annotations

from .rights import RightsRecord

DEFAULT_TAGS = ["indonesia", "berita terkini", "komentar", "pembahasan"]


def build_description(
    *,
    summary: str,
    records: list[RightsRecord],
    chapters: str = "",
    hashtags: list[str] | None = None,
    synthetic_voice: bool = True,
) -> str:
    lines = [summary.strip(), ""]
    if chapters:
        lines += ["Daftar isi:", chapters, ""]
    seen: set[str] = set()
    for record in records:
        credit = record.credit_line()
        if credit not in seen:
            lines.append(credit)
            seen.add(credit)
    if synthetic_voice:
        lines.append("Narasi menggunakan suara text-to-speech; naskah ditulis oleh pembuat video.")
    tags = hashtags or ["#shorts"]
    lines += ["", " ".join(t if t.startswith("#") else f"#{t}" for t in tags[:3])]
    return "\n".join(lines).strip() + "\n"


def write_upload_sheet(path, *, title: str, description: str, tags: list[str]) -> None:
    path.write_text(
        f"JUDUL:\n{title}\n\nDESKRIPSI:\n{description}\nTAG:\n{', '.join(tags)}\n",
        encoding="utf-8",
    )

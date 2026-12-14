"""The permission list: creators who allow clipping, and on what terms.

This is the channel-level list ("who may we clip at all"). The per-video proof
lives in :mod:`rights`. The trend analyst uses this list to say which rising
videos you are actually allowed to clip.

Stored as ``<home>/creators.json``.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from .. import paths


class Creator(BaseModel):
    name: str
    #: YouTube channel id (UC...). The most reliable match.
    channel_id: str = ""
    #: @handle, with or without the @.
    handle: str = ""
    allows_clipping: bool = True
    monetization_allowed: bool = False
    terms: str = ""
    proof: str = ""
    notes: str = ""

    def matches(self, channel_id: str, channel_title: str) -> bool:
        if self.channel_id and channel_id and self.channel_id == channel_id:
            return True
        title = channel_title.casefold().strip()
        return bool(title) and title in {
            self.name.casefold().strip(),
            self.handle.casefold().lstrip("@").strip(),
        }


def creators_path() -> Path:
    return paths.root() / "creators.json"


def load_all() -> list[Creator]:
    path = creators_path()
    if not path.exists():
        return []
    return [Creator.model_validate(c) for c in json.loads(path.read_text(encoding="utf-8"))]


def save_all(creators: list[Creator]) -> Path:
    path = creators_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([c.model_dump() for c in creators], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def upsert(creator: Creator) -> Path:
    creators = [c for c in load_all() if c.name.casefold() != creator.name.casefold()]
    creators.append(creator)
    return save_all(creators)


def find(channel_id: str, channel_title: str, creators: list[Creator]) -> Creator | None:
    for creator in creators:
        if creator.matches(channel_id, channel_title):
            return creator
    return None

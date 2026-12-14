"""Web API for the VIDEO_CUAN workflow, plus the /cuan page.

Long steps (narration, long-form, trends) run in a worker thread and the request
waits for them. Fine for one person on one PC; there is no job queue for these.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from .. import config, db, paths
from . import creators as creators_mod
from . import rights as rights_mod
from . import service

router = APIRouter(prefix="/api/cuan", tags=["cuan"])
page_router = APIRouter()

PAGE = Path(__file__).resolve().parent / "static" / "index.html"


def _http(exc: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


async def _run(fn, *args, **kwargs):
    from .trends import TrendError
    from .tts import TTSError

    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except (service.ServiceError, TTSError, TrendError, ValueError) as exc:
        raise _http(exc) from exc


@page_router.get("/cuan", include_in_schema=False)
async def page() -> HTMLResponse:
    return HTMLResponse(PAGE.read_text(encoding="utf-8"))


# --- mode --------------------------------------------------------------------


class ModeIn(BaseModel):
    mode: str | None = None
    llm: str | None = None


@router.get("/mode")
async def get_mode() -> dict:
    c = config.load().cuan
    return {"mode": c.mode, "online_llm": c.online_provider, "offline_llm": c.offline_provider}


@router.post("/mode")
async def set_mode(body: ModeIn) -> dict:
    settings = config.load()
    if body.mode:
        if body.mode not in ("offline", "online"):
            raise HTTPException(400, "mode harus offline atau online")
        settings.cuan.mode = body.mode  # type: ignore[assignment]
    if body.llm:
        if body.llm not in ("gemini", "anthropic", "openai"):
            raise HTTPException(400, "llm harus gemini, anthropic, atau openai")
        settings.cuan.online_provider = body.llm  # type: ignore[assignment]
    config.save(settings)
    return await get_mode()


# --- creators ----------------------------------------------------------------


@router.get("/creators")
async def list_creators() -> list[dict]:
    return [c.model_dump() for c in creators_mod.load_all()]


@router.post("/creators")
async def add_creator(creator: creators_mod.Creator) -> list[dict]:
    creators_mod.upsert(creator)
    return await list_creators()


# --- sources and rights ------------------------------------------------------


@router.get("/sources")
async def list_sources() -> list[dict]:
    from ..db import store

    db.init()
    out = []
    for s in await asyncio.to_thread(store.list_sources, 50):
        record = rights_mod.load(s.id)
        issues = rights_mod.check(record)
        out.append(
            {
                "id": s.id,
                "title": s.title,
                "has_rights": record is not None,
                "blocked": any(i.level == "block" for i in issues),
                "issues": [i.model_dump() for i in issues],
                "jobs": [j.id for j in store.list_jobs(200) if j.source_id == s.id],
            }
        )
    return out


@router.get("/rights/{source_id}")
async def get_rights(source_id: str) -> dict | None:
    record = rights_mod.load(source_id)
    return record.model_dump(mode="json") if record else None


@router.post("/rights")
async def save_rights(record: rights_mod.RightsRecord) -> dict:
    rights_mod.save(record)
    return {"issues": [i.model_dump() for i in rights_mod.check(record)]}


# --- scripts, narration, long-form ------------------------------------------


class DraftIn(BaseModel):
    longform: bool = False
    topic: str = ""
    overwrite: bool = False


class ScriptIn(BaseModel):
    text: str


class LongformIn(BaseModel):
    title: str = ""


def _clip_out(r: service.NarratedClip) -> dict:
    return {
        "video": str(r.video),
        "report": r.report_path.read_text(encoding="utf-8"),
        "upload_sheet": r.upload_sheet.read_text(encoding="utf-8"),
        "verdict": r.verdict,
        "blocked": r.blocked,
    }


@router.get("/jobs/{job_id}/scripts")
async def scripts(job_id: str) -> list[dict]:
    return await _run(service.list_scripts, job_id)


@router.post("/jobs/{job_id}/scripts/draft")
async def draft(job_id: str, body: DraftIn) -> list[dict]:
    await _run(
        service.draft_scripts,
        job_id,
        longform=body.longform,
        topic=body.topic,
        overwrite=body.overwrite,
    )
    return await scripts(job_id)


@router.put("/jobs/{job_id}/scripts/{clip_id}")
async def save_script(job_id: str, clip_id: str, body: ScriptIn) -> dict:
    path = await _run(service.save_script, job_id, clip_id, body.text)
    return {"saved": str(path)}


@router.post("/jobs/{job_id}/narrate")
async def narrate(job_id: str) -> list[dict]:
    results = await _run(service.narrate, job_id)
    return [_clip_out(r) for r in results]


@router.post("/jobs/{job_id}/longform")
async def longform(job_id: str, body: LongformIn) -> dict:
    return _clip_out(await _run(service.longform, job_id, title=body.title))


# --- trends ------------------------------------------------------------------


class TrendsIn(BaseModel):
    keywords: list[str] = []
    hours: int = 48
    region: str = "ID"
    category: str = ""
    angles: bool = False


@router.post("/trends")
async def run_trends(body: TrendsIn) -> dict:
    _path, data = await _run(
        service.trends,
        region=body.region,
        keywords=[k for k in body.keywords if k.strip()],
        hours=body.hours,
        category=body.category,
        angles=body.angles,
    )
    return data


@router.get("/trends/latest")
async def latest_trends() -> dict | None:
    import json

    folder = paths.root() / "trends"
    files = sorted(folder.glob("*.json")) if folder.exists() else []
    if not files:
        return None
    return json.loads(files[-1].read_text(encoding="utf-8"))


# --- files -------------------------------------------------------------------


@router.get("/file")
async def get_file(path: str) -> FileResponse:
    """Download an output file. Only files inside the AutoClip home are served."""
    target = Path(path).resolve()
    root = paths.root().resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise HTTPException(404, "File tidak ditemukan.")
    return FileResponse(target, filename=target.name)

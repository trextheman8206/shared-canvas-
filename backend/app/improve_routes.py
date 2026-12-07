"""HTTP routes and the /improve panel for the automated coder self-improvement loop (desktop host only)."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .gmail import _laptop

PAGE = Path(__file__).with_name("improve_page.html")


class RunBody(BaseModel):
    phase: Literal["seed", "discover", "youtube", "synthetic", "cycle", "self"]
    force: bool = False
    limit: int = Field(default=0, ge=0, le=100000)
    deploy: bool = True
    bench_limit: int = Field(default=0, ge=0, le=100)
    dry_run: bool = False


class YoutubeReviewBody(BaseModel):
    approve: bool


class CredsBody(BaseModel):
    github_token: str | None = Field(default=None, max_length=400)
    kaggle_username: str | None = Field(default=None, max_length=200)
    kaggle_key: str | None = Field(default=None, max_length=400)
    hf_token: str | None = Field(default=None, max_length=400)


def _ok(data) -> JSONResponse:
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


def build_router(get_loop) -> APIRouter:
    """Build /improve and /api/improve/* routes guarded by _laptop."""
    router = APIRouter()
    api = APIRouter(prefix="/api/improve", dependencies=[Depends(_laptop)])

    @router.get("/improve", include_in_schema=False)
    async def page(request: Request):
        _laptop(request)
        return FileResponse(
            PAGE,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'self'",
            },
        )

    @api.get("/status")
    async def status():
        return _ok(get_loop().status())

    @api.post("/settings")
    async def update_settings(body: dict):
        loop = get_loop()
        try:
            loop.update_settings(body)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return _ok(loop.status())

    @api.post("/youtube/{idx}")
    async def review_youtube(idx: int, body: YoutubeReviewBody):
        loop = get_loop()
        try:
            item = loop.review_youtube(idx, body.approve)
        except IndexError:
            raise HTTPException(404, "unknown YouTube item")
        return _ok({"item": item, "status": loop.status()})

    @api.post("/run")
    async def run_phase(body: RunBody):
        loop = get_loop()
        try:
            started = await loop.trigger(
                body.phase,
                force=body.force,
                limit=body.limit,
                deploy=body.deploy,
                bench_limit=body.bench_limit,
                dry_run=body.dry_run,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        return _ok(started)

    @api.post("/rollback")
    async def rollback():
        loop = get_loop()
        try:
            active = await loop.rollback(reason="manual rollback via panel")
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return _ok({"active": active, "status": loop.status()})

    @api.post("/creds")
    async def save_creds(body: CredsBody):
        loop = get_loop()
        loop.save_creds(body.model_dump())
        return _ok({"creds": loop._creds_configured()})

    router.include_router(api)
    return router

"""HTTP routes and the /colab panel for the Google Colab GPU connection (desktop host only)."""
from __future__ import annotations

import asyncio
import contextlib
import re
import time
import webbrowser
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import colab
from .gmail import _laptop

PAGE = Path(__file__).with_name("colab_page.html")
HF_TOKEN = re.compile(r"hf_[A-Za-z0-9]{20,200}")


class TokenBody(BaseModel):
    kind: str = Field(pattern="^(read|write)$")
    token: str = Field(max_length=400)


class ReleaseBody(BaseModel):
    repo: str = Field(max_length=200)
    revision: str = Field(max_length=64)
    variant: str = Field(max_length=200)
    label: str = Field(default="", max_length=80)
    kind: str = Field(default="scratch", max_length=20)
    abilities: list[str] = Field(default_factory=list)
    release_id: str = Field(default="", max_length=300)


class IdBody(BaseModel):
    id: str = Field(max_length=300)


class ConnectBody(BaseModel):
    id: str | None = Field(default=None, max_length=300)
    gpu: str = Field(default="", max_length=10)


class ExperimentBody(BaseModel):
    skill: str = Field(default="stopwatch_intent", pattern="^stopwatch_intent$")
    max_rounds: int = Field(default=2, ge=1, le=6)
    gpu_minutes: float = Field(default=20, ge=2, le=120)
    resume: bool = False


class ModelBody(BaseModel):
    repo: str = Field(max_length=300)
    trust_remote_code: bool = False


def _ok(data) -> JSONResponse:
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


def _fail(e: Exception, code: int = 400) -> HTTPException:
    if isinstance(e, colab.ColabError):
        return HTTPException(code, {"error": str(e), "recover": e.recover})
    return HTTPException(code, {"error": str(e)[:300]})


async def load_selected(gateway, hub, provider: str, model: str) -> None:
    """Picker chose a Sorrel release: connect (or reuse) the runtime and load exactly that Hub revision."""
    s = colab.session()
    try:
        await s.connect(model)
        gateway.set_selection_status(provider, model, "ready")
        detail = f"{model.split('@')[0]} is loaded on {s.gpu.get('name') or 'the Colab GPU'}"
    except colab.ColabError as e:
        gateway.set_selection_status(provider, model, "error", f"{e} {e.recover}".strip())
        detail = f"couldn't load {model.split('@')[0]}: {e}"
    with contextlib.suppress(Exception):
        await hub.broadcast({"type": "telemetry", "stage": "model", "detail": detail, "ts": time.time()})
        await hub.broadcast({"type": "gateway", "gateway": gateway.describe()})


def build_router(get_gateway, get_hub, models_changed=None) -> APIRouter:
    """models_changed: async callable that makes the open app re-read its model list (main._models_changed)."""
    router = APIRouter()
    api = APIRouter(prefix="/api/colab", dependencies=[Depends(_laptop)])
    if models_changed is not None:
        colab.session().on_models_changed = models_changed

    async def push(_state: dict) -> None:
        with contextlib.suppress(Exception):
            await get_hub().broadcast({"type": "colab", "colab": {k: _state[k] for k in ("state", "label", "detail", "recover")}})

    s = colab.session()
    if push not in s.listeners:
        s.listeners.append(push)

    @router.get("/colab", include_in_schema=False)
    async def page(request: Request):
        _laptop(request)
        return FileResponse(PAGE, headers={"Cache-Control": "no-store", "Content-Security-Policy":
                                           "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'self'"})

    @api.get("")
    async def status():
        return _ok(colab.session().describe())

    @api.post("/client")
    async def client(request: Request):
        raw = await request.body()
        if len(raw) > 16384:
            raise HTTPException(413, "too large")
        try:
            colab.session().creds.configure(raw)
        except colab.ColabError as e:
            raise _fail(e)
        return _ok(colab.session().describe())

    @api.post("/signin")
    async def signin():
        try:
            url = colab.session().creds.begin()
        except colab.ColabError as e:
            raise _fail(e)
        with contextlib.suppress(Exception):
            await asyncio.to_thread(webbrowser.open, url)
        return _ok({"authorize_url": url})

    @api.post("/signout")
    async def signout():
        s = colab.session()
        s.creds.sign_out()
        s.state = "signed_out"
        return _ok(s.describe())

    @api.post("/hf-token")
    async def hf_token(body: TokenBody):
        token = body.token.strip()
        if not HF_TOKEN.fullmatch(token):
            raise HTTPException(400, {"error": "That doesn't look like a Hugging Face token (it starts with hf_)."})
        colab.session().creds.save(**{f"hf_{body.kind}": token})
        return _ok(colab.session().describe())  # the token itself is never sent back

    @api.post("/releases")
    async def add_release(body: ReleaseBody):
        try:
            item = colab.session().releases.add(body.model_dump())
        except colab.ColabError as e:
            raise _fail(e)
        await colab.session()._models_changed()
        return _ok({"added": item, **colab.session().describe()})

    @api.post("/models")
    async def add_model(body: ModelBody):
        """Any Hugging Face chat or vision model, by name: only its metadata is read here; Colab downloads it."""
        try:
            item = await colab.session().add_hf_model(body.repo, body.trust_remote_code)
        except colab.ColabError as e:
            raise _fail(e)
        return _ok({"added": item, **colab.session().describe()})

    async def _switch(rel: dict) -> None:
        gw = get_gateway()
        provider = next((n for n, p in gw.providers.items() if p.cfg.get("discovery") == "colab"), None)
        if provider and gw.selection.get("provider") == provider:
            gw.select_model(provider, rel["id"], bool(rel.get("vision")), status="loading", tools=True)
            asyncio.create_task(load_selected(gw, get_hub(), provider, rel["id"]))
            with contextlib.suppress(Exception):
                await get_hub().broadcast({"type": "gateway", "gateway": gw.describe()})
        await colab.session()._models_changed()

    @api.post("/use")
    async def use(body: IdBody):
        try:
            rel = colab.session().releases.use(body.id)
        except colab.ColabError as e:
            raise _fail(e)
        await _switch(rel)
        return _ok(colab.session().describe())

    @api.post("/remove")
    async def remove(body: IdBody):
        try:
            colab.session().releases.remove(body.id)
        except colab.ColabError as e:
            raise _fail(e)
        await colab.session()._models_changed()
        return _ok(colab.session().describe())

    @api.post("/rollback")
    async def rollback():
        try:
            rel = colab.session().releases.rollback()
        except colab.ColabError as e:
            raise _fail(e)
        await _switch(rel)
        return _ok(colab.session().describe())

    @api.get("/compare")
    async def compare(a: str, b: str):
        try:
            return _ok(colab.session().releases.compare(a, b))
        except colab.ColabError as e:
            raise _fail(e)

    @api.post("/connect")
    async def connect(body: ConnectBody):
        s = colab.session()
        if not s.creds.status()["signed_in"]:
            raise _fail(colab.ColabError("Sign in to Google for Colab first.", colab.SIGN_IN_STEP))
        rid = body.id or (s.releases.active or {}).get("id")
        if not rid:
            raise _fail(colab.ColabError("Add a Sorrel release or a Hugging Face model first.", "Releases → Add, or /colab model <name>"))
        try:
            rel = s.releases.get(rid)
        except colab.ColabError as e:
            raise _fail(e)
        s.prefer_gpu = body.gpu
        gw = get_gateway()
        provider = next((n for n, p in gw.providers.items() if p.cfg.get("discovery") == "colab"), None)
        if provider:
            gw.select_model(provider, rid, bool(rel.get("vision")), status="loading", tools=True)
            asyncio.create_task(load_selected(gw, get_hub(), provider, rid))
            with contextlib.suppress(Exception):  # the app's model menu shows "loading" straight away
                await get_hub().broadcast({"type": "gateway", "gateway": gw.describe()})
        return _ok(s.describe())

    @api.post("/stop")
    async def stop():
        try:
            return _ok(await colab.session().stop_runtime())
        except colab.ColabError as e:
            raise _fail(e)

    @api.post("/selftest")
    async def selftest():
        """A real reply and a real tool request on the loaded release; capabilities turn on only when they pass."""
        s = colab.session()
        try:
            out = await s.selftest()
        except colab.ColabError as e:
            raise _fail(e)
        return _ok({"selftest": out, **s.describe()})

    @api.post("/experiment")
    async def experiment(body: ExperimentBody):
        try:
            return _ok(await colab.session().run_experiment(body.max_rounds, body.gpu_minutes, resume=body.resume))
        except colab.ColabError as e:
            raise _fail(e)

    @api.post("/experiment/stop")
    async def experiment_stop():
        try:
            return _ok(await colab.session().stop_experiment())
        except colab.ColabError as e:
            raise _fail(e)

    router.include_router(api)
    return router

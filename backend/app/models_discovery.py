"""Live discovery of local models (built-in, LM Studio, Ollama) plus the configured cloud models, and
loading LM Studio models on demand through its `lms` CLI."""
from __future__ import annotations

import asyncio
import os
import shutil
import time
from pathlib import Path

import httpx

from .gateway import ModelGateway
from .gateway.device import list_devices

LABELS = {"lmstudio": "LM Studio", "ollama": "Ollama", "anthropic": "Anthropic", "openai": "OpenAI",
          "gemini": "Google Gemini", "mock": "Offline", "colab": "Google Colab"}


async def _lmstudio(base_url: str) -> list[dict]:
    root = base_url.removesuffix("/v1")
    async with httpx.AsyncClient(timeout=4) as client:
        try:  # native REST API: knows load state, vision ("vlm") and tool support
            r = await client.get(f"{root}/api/v0/models")
            r.raise_for_status()
            return [
                {"id": m["id"], "loaded": m.get("state") == "loaded", "vision": m.get("type") == "vlm",
                 "tools": "tool_use" in (m.get("capabilities") or [])}
                for m in r.json().get("data", []) if m.get("type") != "embeddings"
            ]
        except (httpx.HTTPStatusError, KeyError, ValueError):
            r = await client.get(f"{base_url}/models")  # older versions: ids only
            r.raise_for_status()
            return [{"id": m["id"], "loaded": None, "vision": None, "tools": None}
                    for m in r.json().get("data", []) if "embed" not in m["id"]]


async def _ollama(base_url: str) -> list[dict]:
    root = base_url.removesuffix("/v1")
    async with httpx.AsyncClient(timeout=4) as client:
        tags = (await client.get(f"{root}/api/tags")).json().get("models", [])
        running = {m["name"] for m in (await client.get(f"{root}/api/ps")).json().get("models", [])}

        async def capabilities(name: str) -> list[str] | None:
            try:
                return (await client.post(f"{root}/api/show", json={"model": name})).json().get("capabilities")
            except Exception:
                return None

        caps = await asyncio.gather(*(capabilities(m["name"]) for m in tags))
    models = []
    for m, c in zip(tags, caps):
        if c is not None and "completion" not in c:
            continue  # embedding-only model
        models.append({"id": m["name"], "loaded": m["name"] in running,
                       "vision": None if c is None else "vision" in c,
                       "tools": None if c is None else "tools" in c})
    return models


async def _gemini(provider) -> list[dict]:
    """Read supported model IDs without exposing the API key in a URL."""
    cached = getattr(provider, '_catalogue', None)
    if cached and time.monotonic() - cached[0] < 60:
        return cached[1]
    models, token = [], None
    async with httpx.AsyncClient(timeout=8) as client:
        for _ in range(20):
            response = await client.get(provider.base_url.removesuffix('/openai') + '/models',
                                        params={'pageSize':1000, **({'pageToken':token} if token else {})},
                                        headers={'x-goog-api-key':provider.api_key})
            response.raise_for_status()
            page = response.json()
            models.extend({'id':m['name'].removeprefix('models/'),'loaded':None,'vision':provider.vision,'tools':True}
                          for m in page.get('models',[]) if 'generateContent' in m.get('supportedGenerationMethods',[]))
            token = page.get('nextPageToken')
            if not token:
                provider._catalogue = (time.monotonic(), models)
                return models
    raise RuntimeError('Gemini model listing exceeded its page limit')


async def _openai_models(provider, refresh: bool = False) -> list[dict]:
    """An OpenAI-style GET /models, kept for 10 minutes. The key goes in a header, never the URL."""
    cached = getattr(provider, '_catalogue', None)
    if cached and not refresh and time.monotonic() - cached[0] < 600:
        return cached[1]
    headers = {"Authorization": f"Bearer {provider.api_key}"} if provider.api_key else {}
    async with httpx.AsyncClient(timeout=8) as client:
        response = await client.get(provider.base_url.rstrip('/') + '/models', headers=headers)
        response.raise_for_status()
        models = sorted(({"id": m["id"], "loaded": None, "vision": provider.vision, "tools": True}
                         for m in response.json().get("data", []) if isinstance(m, dict) and m.get("id")),
                        key=lambda m: m["id"].lower())
    provider._catalogue = (time.monotonic(), models)
    return models


async def discover(gateway: ModelGateway, only: str | None = None, *, refresh: bool = False) -> list[dict]:
    async def group(name: str, provider) -> dict:
        kind = provider.cfg.get("discovery")
        label = provider.cfg.get("label") or LABELS.get(kind or name, name.capitalize())
        entry = {"provider": name, "kind": provider.kind, "label": label,
                 "reachable": True, "error": None, "models": []}
        if kind == "local":
            runner = provider.runner
            models = await asyncio.to_thread(runner.library.scan, refresh=refresh) if runner else []
            current = runner.model["id"] if runner and runner.state == "ready" and runner.alive() and runner.model else None
            entry["models"] = [{"id": m["id"], "label": m["name"] + ({"laptop": " (on Google Drive: copies to the laptop when picked)",
                                                                       "storage": " (on Google Drive: storage only, too big for this laptop)"}
                                                                      .get(m.get("tier"), "") if m.get("on_drive") else ""),
                                "loaded": m["id"] == current, "vision": bool(m["vision_file"]), "tools": True,
                                **({"on_drive": True, "tier": m.get("tier")} if m.get("on_drive") else {})}
                               for m in models]
        elif kind == "devices":
            for device in await list_devices(None):
                if device["online"]:
                    entry["models"] += [{"id": f"{device['id']}::{m['id']}", "label": f"{device['name']}: {m['name']}", "loaded": None,
                                         "vision": bool(m.get("vision")), "tools": True, "untrusted": not device["mine"]}
                                        for m in device["models"]]
        elif kind == "cli":  # one of your AI accounts: its plan's models, usable once it's signed in
            from .gateway import cli
            account = provider.account
            if account:
                refresh_google = refresh and account["brand"] == "gemini" and bool(cli.antigravity())
                status = await cli.ACCOUNTS.status(account["id"], fresh=True) if refresh_google else await cli.ACCOUNTS.status(account["id"])
            else:
                status = {"signed_in": False, "installed": False}
            entry["account"] = True  # listed together, apart from the API providers
            entry["reachable"] = bool(status["signed_in"])
            if not status["signed_in"]:
                entry["error"] = status.get("problem") or ("not signed in: Settings → AI accounts" if status["installed"] else "its program isn't installed")
            if provider.cfg.get("brand") == "gemini" and not cli.antigravity():  # Google refuses Gemini CLI for personal accounts now
                entry["reachable"], entry["error"] = False, "Google stopped this sign-in: it needs Google's Antigravity program"
            # One group per company in the model list ("Claude (sign-in)": Main · Opus, Account 2 · Opus...), with the
            # models that sign-in's program says it offers.
            brand = cli.BRANDS[provider.cfg["brand"]]
            entry["brand_group"] = f"{brand['label']} (sign-in)"
            listed = cli.ACCOUNTS.models_soon(account) if account and status["signed_in"] else brand["models"]
            name_of = account["name"] if account else entry["label"]
            entry["models"] = [{"id": model_id, "label": f"{brand['label']}: {name_of} · {name}", "short": f"{name_of} · {name}",
                                "loaded": None, "vision": True, "tools": True} for model_id, name in listed]
        elif kind == "colab":  # Sorrel releases in your private Hub repo, served from your Colab GPU
            from . import colab
            s = colab.session()
            state = s.current_state()
            signed_in, releases = s.creds.status()["signed_in"], s.releases.data["releases"]
            entry["reachable"] = signed_in and bool(releases)  # the picker greys out a group that isn't reachable
            entry["error"] = (None if entry["reachable"] else "sign in to Google for Colab: type /colab signin" if not signed_in
                              else "add a model: /colab model <Hugging Face name>, or a Sorrel release")
            entry["colab"] = {"state": state, "detail": s.detail, "gpu": s.gpu}
            loaded = (s.loaded or {}).get("release_id") if s.state == "ready" else None
            entry["models"] = [{"id": r["id"], "label": f"{r['label']} · {r['revision'][:8]}", "short": r["label"],
                                "loaded": r["id"] == loaded,
                                "vision": bool(r.get("vision")) and (r.get("capabilities") or {}).get("vision") != "failed",
                                "tools": (r.get("capabilities") or {}).get("tools") == "passed",
                                "capabilities": r.get("capabilities"), "remote": "colab", "kind": r.get("kind")}
                               for r in s.releases.data["releases"]]
        elif kind in ("lmstudio", "ollama"):
            try:
                fetch = _lmstudio if kind == "lmstudio" else _ollama
                entry["models"] = sorted(await fetch(provider.base_url), key=lambda m: m["id"].lower())
            except Exception as e:
                entry["reachable"], entry["error"] = False, f"not running ({type(e).__name__})"
        elif "generativelanguage.googleapis.com" in getattr(provider, 'base_url', ''):
            ok, why = provider.available()
            entry["reachable"], entry["error"] = ok, why or None
            if ok:
                try:
                    if refresh:
                        provider._catalogue = None
                    entry["models"] = await _gemini(provider)
                except (httpx.HTTPError, RuntimeError, ValueError) as e:
                    entry["reachable"], entry["error"] = False, f"Couldn't list Gemini models ({type(e).__name__})"
            else:
                entry["models"] = [{"id":provider.model,"loaded":None,"vision":provider.vision,"tools":True}]
        else:
            ok, why = provider.available()
            entry["reachable"], entry["error"] = ok, (why or None)
            entry["models"] = [{"id": provider.model, "loaded": None, "vision": provider.vision,
                                "tools": True}]
            if provider.cfg.get("list_models"):  # e.g. Dahl Inference: its /models list is public, so show them all
                try:
                    listed = await _openai_models(provider, refresh)
                    entry["models"] = listed or entry["models"]
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    pass  # keep the configured model; the list comes back on the next refresh
        return entry

    providers = {n: p for n, p in gateway.providers.items() if only is None or n == only}
    groups = await asyncio.gather(*(group(n, p) for n, p in providers.items()))
    return [g for g in groups if g["models"] or gateway.providers[g["provider"]].cfg.get("discovery") != "devices"]


def lms_path() -> str | None:
    found = shutil.which("lms")
    if found:
        return found
    candidate = Path.home() / ".lmstudio" / "bin" / ("lms.exe" if os.name == "nt" else "lms")
    return str(candidate) if candidate.exists() else None


async def lmstudio_load(model_id: str, unload_others: bool = True) -> None:
    exe = lms_path()
    if not exe:
        raise RuntimeError("LM Studio's `lms` CLI wasn't found — load the model in LM Studio instead")

    async def run(timeout: float, *args: str) -> None:
        proc = await asyncio.create_subprocess_exec(exe, *args, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError(f"`lms {args[0]}` timed out")
        if proc.returncode != 0:
            raise RuntimeError((err or out).decode(errors="replace").strip()[-300:])

    if unload_others:  # two big models fighting over VRAM makes both crawl
        await run(60, "unload", "--all")
    await run(900, "load", model_id, "--yes")

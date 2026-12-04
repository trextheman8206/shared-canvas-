"""Per-person API: chats, tools, APIs, MCP servers, files and preferences.

These routes run on the loopback-only canvas server. `actor` names a phone user and is set by the
control server after it has checked their sign-in; with no actor, the caller is the host.
"""
from __future__ import annotations

import asyncio
import time
import re
from types import SimpleNamespace

from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response

from .apis import APIRegistry
from .assets import INLINE_TYPES, kind_of
from .chats import CHAT_ID, PHONE_HOST
from .tools import HOST_ONLY_TOOLS

APP_SERVERS = {"Blender", "Godot", "Obsidian"}
from .settings import _clean_server

ACTOR = re.compile(r"[a-f0-9]{32}")
MAX_AVATAR = 3 * 1024 * 1024
LATER: set = set()  # conversations waiting to be linked once their app stops writing to them


def picture_type(data: bytes) -> str | None:
    """Judged by the file's own bytes, so an upload can't pass off a web page as a picture."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"GIF8":
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def who(actor: str | None = Query(None)) -> str | None:
    if actor is None or actor == "host":
        return None
    if not ACTOR.fullmatch(actor):
        raise HTTPException(403, "unknown account")
    return actor


def is_host(actor: str | None) -> bool:
    return not actor or actor == PHONE_HOST


def host_only(actor: str | None = Depends(who)) -> None:
    if not is_host(actor):
        raise HTTPException(403, "Only the host can do that")


def visible_messages(messages: list[dict]) -> list[dict]:
    return [m for m in messages if not m.get("hidden")]


def build_router(ctx: SimpleNamespace) -> APIRouter:
    """ctx carries the app's stores: chats, prefs, assets, apis, registry, mcp, user_mcp, settings,
    budget, hub, tell(actor, message) and users_can_add_mcp()."""
    router = APIRouter(prefix="/api/me")

    # -- the tool collective --------------------------------------------------------------------
    async def collective(actor: str | None) -> dict:
        items = []
        for tool in ctx.registry.list(actor):
            app = tool["id"] in HOST_ONLY_TOOLS
            items.append({"id": f"html:{tool['id']}", "kind": tool.get("kind", "html"), "name": tool["name"], "icon": tool.get("icon", "🧩"),
                          "description": tool.get("description", ""), "usable": True, "opens": True, "app": app,
                          "mine": bool(actor and tool.get("owner") == actor) or (not actor and not tool.get("builtin") and not tool.get("ai")),
                          "builtin": bool(tool.get("builtin")), "shared": tool["id"] in ctx.registry.granted if app else tool.get("shared", True), "ref": tool["id"]})
        shared_mcp = set(ctx.settings.get("shared_mcp") or [])
        for server in ctx.mcp.describe():
            if server["name"] in APP_SERVERS:
                continue  # they already have their tools above, and start by themselves
            shared = server["name"] in shared_mcp
            if not is_host(actor) and not shared:
                continue  # may be able to control the laptop: only shown to users once the host shares it
            config = next((s for s in ctx.settings.get("mcp_servers") or [] if s.get("name") == server["name"]), {})
            from .connectors import app_of
            items.append({"id": f"mcp:{server['name']}", "kind": "mcp", "name": server["name"], "icon": "🔌",
                          "description": f"{len(server['tools'])} tools" if server["ok"] else (server["error"] or "not running"),
                          "usable": server["ok"], "mine": is_host(actor), "shared": shared, "ref": server["name"],
                          "launch": bool(is_host(actor) and config and app_of(config))})
        for owner, servers in (ctx.user_mcp.configs if is_host(actor) else {actor: ctx.user_mcp.servers_of(actor)}).items():
            manager = ctx.user_mcp.managers.get(owner)
            for cfg in servers:
                state = next((s for s in manager.describe() if s["name"] == cfg["name"]), None) if manager else None
                items.append({"id": f"mcp:{cfg['name']}", "kind": "mcp", "name": cfg["name"], "icon": "🔌",
                              "description": (f"{len(state['tools'])} tools" if state and state["ok"]
                                              else (state or {}).get("error") or "starts when first used"),
                              "usable": owner == actor, "mine": owner == actor, "shared": False, "ref": cfg["name"],
                              **({} if owner == actor else {"owner": owner})})
        for api in ctx.apis.visible_to(actor):
            items.append({"id": f"api:{api['id']}", "kind": "api", "name": api["name"], "icon": "🌐",
                          "description": api["description"] or api["kind"].upper(),
                          "usable": bool(actor) or api.get("owner") is None,
                          "mine": api.get("owner") == actor, "shared": bool(api.get("shared")), "ref": api["id"],
                          **({"owner": api["owner"]} if is_host(actor) and api.get("owner") not in (None, actor) else {})})
        if is_host(actor):
            for tool in ctx.registry.everything():
                if tool.get("owner"):
                    items.append({"id": f"html:{tool['id']}", "kind": "html", "name": tool["name"], "icon": tool.get("icon", "🧩"),
                                  "description": tool.get("description", ""), "usable": False, "mine": False,
                                  "shared": False, "ref": tool["id"], "owner": tool["owner"]})
        return {"items": items, "can_add_mcp": is_host(actor) or ctx.users_can_add_mcp(), "host": is_host(actor),
                **({"users_can_add_mcp": ctx.users_can_add_mcp()} if is_host(actor) else {})}

    @router.get("/collective")
    async def get_collective(actor: str | None = Depends(who)):
        return await collective(actor)

    async def tools_changed(actor: str | None) -> None:
        tools = ctx.registry.list(actor)
        await ctx.tell(actor, {"type": "tools", "tools": tools})
        if actor is None:
            for owner in {t["owner"] for t in ctx.registry.everything() if t.get("owner")}:
                await ctx.tell(owner, {"type": "tools", "tools": ctx.registry.list(owner)})

    @router.post("/tools")
    async def add_tool(file: UploadFile = File(...), actor: str | None = Depends(who)):
        if not (file.filename or "").lower().endswith((".html", ".htm")):
            raise HTTPException(400, "upload a single .html file")
        try:
            tool = ctx.registry.add(file.filename, await file.read(2 * 1024 * 1024 + 1), owner=actor)
        except (ValueError, UnicodeDecodeError) as e:
            raise HTTPException(400, str(e))
        await tools_changed(actor)
        return tool

    @router.delete("/tools/{tool_id}")
    async def remove_tool(tool_id: str, actor: str | None = Depends(who)):
        owner = (ctx.registry.tools.get(tool_id) or {}).get("owner")
        try:
            ctx.registry.remove(tool_id, None if is_host(actor) else actor)
        except KeyError:
            raise HTTPException(404, "no such tool")
        except PermissionError as e:
            raise HTTPException(403, str(e))
        await tools_changed(actor)
        if owner and owner != actor:
            await tools_changed(owner)
        return {"ok": True}

    @router.get("/tools/{tool_id}/download")
    def download_tool(tool_id: str, actor: str | None = Depends(who)):
        """A tool as a file, to send to someone who has Shared Canvas too. They add it with “Add an HTML tool”."""
        tool = next((t for t in ctx.registry.list(actor) if t["id"] == tool_id), None)
        text = ctx.registry.source(tool_id) if tool else None
        if text is None:
            raise HTTPException(404, "That tool can't be downloaded")
        name = re.sub(r"[^\w .-]+", "", tool["name"]).strip() or "tool"
        return PlainTextResponse(text, media_type="application/octet-stream", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}.html"})

    @router.get("/games/{game}/{path:path}")
    def play_game(game: str, path: str, actor: str | None = Depends(who)):
        """A game someone built, playing in their own browser."""
        if not re.fullmatch(r"[\w-]{1,80}", game) or ".." in path or "\\" in path:
            raise HTTPException(404, "Not found")
        home = (ctx.host_apps.games_folder(actor or "") / game).resolve()
        target = (home / (path or "index.html")).resolve()
        if home not in target.parents or not target.is_file():
            raise HTTPException(404, "Not found")
        return FileResponse(target, media_type={".wasm": "application/wasm", ".pck": "application/octet-stream", ".js": "text/javascript", ".html": "text/html"}.get(target.suffix))

    @router.get("/tools/{tool_id}/html")
    def tool_html(tool_id: str, actor: str | None = Depends(who)):
        if not any(t["id"] == tool_id for t in ctx.registry.list(actor)):
            raise HTTPException(404, "unknown tool")
        return PlainTextResponse(ctx.registry.html(tool_id), headers={"X-Content-Type-Options": "nosniff",
                                                                      "Content-Security-Policy": "sandbox"})

    @router.post("/share")
    async def share(body: dict, _: None = Depends(host_only)):
        """The host decides which of their own tools phone users can use."""
        kind, ref, shared = str(body.get("kind")), str(body.get("ref")), bool(body.get("shared"))
        try:
            if ref in HOST_ONLY_TOOLS:
                names = ctx.registry.granted | {ref} if shared else ctx.registry.granted - {ref}
                ctx.settings.update({"app_access": sorted(names)})
                ctx.registry.granted = set(names)
                await ctx.hub.broadcast({"type": "tools", "tools": ctx.registry.list()})
            elif kind == "html":
                ctx.registry.set_shared(ref, shared)
                for owner in {t.get("owner") for t in ctx.registry.everything()} - {None}:
                    await ctx.tell(owner, {"type": "tools", "tools": ctx.registry.list(owner)})
            elif kind == "api":
                ctx.apis.set_shared(ref, shared)
            elif kind == "mcp":
                names = set(ctx.settings.get("shared_mcp") or [])
                names = names | {ref} if shared else names - {ref}
                ctx.settings.update({"shared_mcp": sorted(names)})
            else:
                raise HTTPException(400, "unknown kind")
        except KeyError:
            raise HTTPException(404, "not found")
        return {"ok": True}

    # -- MCP servers ----------------------------------------------------------------------------
    @router.post("/mcp")
    async def add_mcp(body: dict, actor: str | None = Depends(who)):
        try:
            server = _clean_server({**body, "enabled": True})
            if actor is None:
                servers = [*ctx.settings.get("mcp_servers"), server]
                ctx.settings.update({"mcp_servers": servers})
                await ctx.mcp.configure(ctx.settings.get("mcp_servers"))
            else:
                if not ctx.users_can_add_mcp():
                    raise HTTPException(403, "The host has turned off adding MCP servers")
                existing = [s for s in ctx.user_mcp.servers_of(actor) if s["name"] != server["name"]]
                await ctx.user_mcp.set_servers(actor, [*existing, server])
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e))
        return await collective(actor)

    @router.delete("/mcp/{name}")
    async def remove_mcp(name: str, owner: str | None = Query(None), actor: str | None = Depends(who)):
        target = owner if owner and is_host(actor) else actor  # the host can remove a user's server too
        if target:
            if not ACTOR.fullmatch(target):
                raise HTTPException(404, "not found")
            await ctx.user_mcp.set_servers(target, [s for s in ctx.user_mcp.servers_of(target) if s["name"] != name])
        else:
            ctx.settings.update({"mcp_servers": [s for s in ctx.settings.get("mcp_servers") if s["name"] != name]})
            await ctx.mcp.configure(ctx.settings.get("mcp_servers"))
        return await collective(actor)

    # -- APIs -----------------------------------------------------------------------------------
    @router.get("/apis")
    def list_apis(actor: str | None = Depends(who)):
        return [APIRegistry.public(a) for a in ctx.apis.visible_to(actor)]

    @router.post("/apis")
    async def add_api(body: dict, actor: str | None = Depends(who)):
        try:
            return APIRegistry.public(ctx.apis.add(body, actor))
        except ValueError as e:
            raise HTTPException(400, str(e))

    @router.delete("/apis/{api_id}")
    async def remove_api(api_id: str, actor: str | None = Depends(who)):
        try:
            ctx.apis.remove(api_id, actor)
        except KeyError:
            raise HTTPException(404, "not found")
        except PermissionError as e:
            raise HTTPException(403, str(e))
        return {"ok": True}

    # -- preferences ----------------------------------------------------------------------------
    def read_prefs(actor: str | None) -> dict:
        prefs = ctx.prefs.get(actor)
        if actor is None:
            prefs["thinking"] = ctx.settings.get("thinking")
        if actor != PHONE_HOST and not str((prefs.get("model") or {}).get("provider", "")).startswith("ai-"):
            prefs.pop("model", None)  # a user's own pick of the host's AI sign-ins stays, so their picker shows it
        return prefs

    @router.get("/prefs")
    def get_prefs(actor: str | None = Depends(who)):
        return read_prefs(actor)

    @router.post("/prefs")
    async def set_prefs(body: dict, actor: str | None = Depends(who)):
        try:
            if "model" in body and actor != PHONE_HOST:
                raise ValueError("Only the host chooses a model")
            if actor is None and "thinking" in body:
                ctx.settings.update({"thinking": body["thinking"]})
                await ctx.hub.broadcast({"type": "settings", "settings": ctx.settings.describe()})
            ctx.prefs.update(actor, body)
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e))
        prefs = read_prefs(actor)
        await ctx.tell(actor, {"type": "prefs", "prefs": prefs})
        return prefs

    # -- chats ----------------------------------------------------------------------------------
    async def chats_changed(actor: str | None, reopen: bool = False) -> dict:
        book = ctx.chats.book(actor)
        described = book.describe()
        message = {"type": "chats", "chats": described}
        if reopen:
            message["history"] = visible_messages(book.messages())
        await ctx.tell(actor, message)
        return described

    def checked(call, *args):
        try:
            return call(*args)
        except KeyError:
            raise HTTPException(404, "not found") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @router.get("/chats")
    def list_chats(actor: str | None = Depends(who)):
        return ctx.chats.book(actor).describe()

    @router.post("/chats")
    async def new_chat(body: dict | None = None, actor: str | None = Depends(who)):
        body = body or {}
        try:
            # A chat with one of the host's own AI accounts (Settings → AI accounts); only the host can start one.
            from .chats import PHONE_HOST
            ai = body.get("ai") if actor in (None, PHONE_HOST) and isinstance(body.get("ai"), dict) else None
            if ai and not str(ai.get("provider", "")).startswith("ai-"):
                raise HTTPException(400, "That isn't one of your AI accounts.")
            carry = body.get("continue") if actor in (None, PHONE_HOST) and isinstance(body.get("continue"), dict) else None
            if carry:  # carrying on a conversation from Claude Code, Codex or Antigravity
                return await continue_outside(actor, carry, ai)
            ctx.chats.book(actor).new(body.get("title", ""), body.get("folder"), body.get("private") is True,
                                     parent=body.get("parent"), ai=ai)
        except KeyError:
            raise HTTPException(404, "The parent chat no longer exists.") from None
        return await chats_changed(actor, reopen=True)

    # -- carrying on another AI app's conversation (outside_chats.py), for the host ------------------------
    @router.get("/outside_chats")
    async def outside_chats_list(_: None = Depends(host_only)):
        from . import outside_chats
        items = await asyncio.to_thread(outside_chats.listing)
        for item in items:
            found = outside_chats.find(item["source"], item["id"])
            item["busy"] = bool(found and outside_chats.busy(found))
        return {"chats": items}

    async def continue_outside(actor: str | None, carry: dict, ai: dict | None) -> dict:
        from . import outside_chats
        from .gateway import cli
        item = outside_chats.find(str(carry.get("source") or ""), str(carry.get("id") or ""))
        if not item:
            raise HTTPException(404, "That conversation isn't there any more.")
        link = carry.get("mode") == "link"
        if link:
            if not item["can_link"]:
                raise HTTPException(400, "That one can only be copied in (its app or its folder isn't one Shared Canvas can carry on).")
            brand = cli.LINK_BRANDS[item["source"]]
            account = cli.ACCOUNTS.get(str((ai or {}).get("provider", ""))[3:]) if cli.ACCOUNTS else None
            if not account or account["brand"] != brand:
                raise HTTPException(400, f"Pick one of your {cli.BRANDS[brand]['label']} sign-ins to carry it on.")
            if outside_chats.busy(item):
                if not carry.get("when_free"):
                    raise HTTPException(409, f"It's still being written to in {item['app']}: close it there (or wait a few minutes), or copy it in instead.")
                # Link when free: it's linked by itself once its app has stopped writing to it (two writers would mix it up)
                async def wait_then_link() -> None:
                    for _ in range(1200):  # up to an hour: linked the moment its app finishes its reply
                        await asyncio.sleep(3)
                        if not outside_chats.busy(item):
                            await carry_in(actor, item, True, ai)
                            return
                LATER.add(task := asyncio.create_task(wait_then_link()))
                task.add_done_callback(LATER.discard)
                return {"waiting": True}
        return await carry_in(actor, item, link, ai)

    async def carry_in(actor: str | None, item: dict, link: bool, ai: dict | None) -> dict:
        from . import outside_chats
        history = await asyncio.to_thread(outside_chats.messages, item)
        book = ctx.chats.book(actor)
        chat = book.new(f"↪ {item['title'][:70]}", ai=ai)
        if link:
            chat["link"] = {"source": item["source"], "id": item["id"], "cwd": item["cwd"], "path": item["path"],
                            **({"ai": dict(ai)} if ai else {})}  # the AI doing the work in it, whatever helps with prompts
        chat["from"] = {"app": item["app"], "linked": link}
        book._save_index()
        said = book.messages(chat["id"])
        said.append({"role": "user", "hidden": True, "ts": time.time(), "content":
                     f"(This chat carries on a conversation from {item['app']}. Its last messages follow; carry on from them.)"})
        said.extend({**m, "ts": time.time()} for m in history)
        book.save(chat["id"])
        return await chats_changed(actor, reopen=True)

    @router.get("/chats_search")
    async def search_chats(q: str = "", agent: str = "", folder: str | None = None, actor: str | None = Depends(who)):
        return await asyncio.to_thread(ctx.chats.book(actor).search, q[:200], 50, agent[:40], None, folder[:12] if folder is not None else None)

    @router.post("/chats_bulk")
    async def chats_bulk(body: dict, actor: str | None = Depends(who)):
        """Delete or move several chats at once (the person chose them, so no extra card)."""
        ids = body.get("ids")
        if not isinstance(ids, list) or not ids or len(ids) > 1000 or not all(isinstance(i, str) and CHAT_ID.fullmatch(i) for i in ids):
            raise HTTPException(400, "Choose the chats first.")
        book = ctx.chats.book(actor)
        was_active = book.index["active"] in ids
        if body.get("action") == "delete":
            done = book.delete_many(ids)
        elif body.get("action") == "move":
            done = checked(book.move_many, ids, body.get("folder") or None)
        else:
            raise HTTPException(400, "Delete or move?")
        await chats_changed(actor, reopen=was_active and body.get("action") == "delete")
        return {"ok": True, "count": len(done)}

    @router.post("/chats/{chat_id}/to_notebook")
    async def chat_to_notebook(chat_id: str, actor: str | None = Depends(who)):
        book = ctx.chats.book(actor)
        try:
            chat = book.get(chat_id)
        except KeyError:
            raise HTTPException(404, "No such chat")
        text = await asyncio.to_thread(book.text_of, chat_id)
        if not text:
            raise HTTPException(400, "There's nothing in that chat yet.")
        await ctx.notebooks.add_text(actor, chat["title"], text)
        await ctx.open_notebook(actor)
        return {"ok": True}

    @router.post("/chats/{chat_id}/open")
    async def open_chat(chat_id: str, actor: str | None = Depends(who)):
        checked(ctx.chats.book(actor).open, chat_id)
        return await chats_changed(actor, reopen=True)

    @router.post("/chats/{chat_id}")
    async def change_chat(chat_id: str, body: dict, actor: str | None = Depends(who)):
        if not is_host(actor):  # which of the host's AIs a chat uses is the host's to set
            body = {k: v for k, v in body.items() if k not in ("ai", "team", "on_out")}
        checked(ctx.chats.book(actor).update, chat_id, body)
        return await chats_changed(actor)

    @router.delete("/chats/{chat_id}")
    async def delete_chat(chat_id: str, actor: str | None = Depends(who)):
        book = ctx.chats.book(actor)
        was_active = book.index["active"] == chat_id
        checked(book.delete, chat_id)
        return await chats_changed(actor, reopen=was_active)

    @router.post("/folders")
    async def add_folder(body: dict, actor: str | None = Depends(who)):
        checked(ctx.chats.book(actor).add_folder, body.get("name", ""))
        return await chats_changed(actor)

    @router.post("/folders/{folder_id}")
    async def rename_folder(folder_id: str, body: dict, actor: str | None = Depends(who)):
        private = body.get("private")
        checked(ctx.chats.book(actor).rename_folder, folder_id, body.get("name") if "name" in body else None,
                private if isinstance(private, bool) else None)
        return await chats_changed(actor)

    @router.delete("/folders/{folder_id}")
    async def delete_folder(folder_id: str, actor: str | None = Depends(who)):
        ctx.chats.book(actor).delete_folder(folder_id)
        return await chats_changed(actor)

    # -- files ----------------------------------------------------------------------------------
    @router.get("/assets")
    def list_assets(actor: str | None = Depends(who)):
        return ctx.assets.list(actor)

    @router.post("/assets")
    async def upload_asset(file: UploadFile = File(...), actor: str | None = Depends(who)):
        room = ctx.assets.room_for(actor)
        part, final = ctx.assets.begin(actor, file.filename or "file")
        size = 0
        try:
            with part.open("wb") as out:
                while chunk := await file.read(1024 * 1024):
                    size += len(chunk)
                    if size > room:
                        raise HTTPException(413, "That file is too big, or your storage is full")
                    out.write(chunk)
            part.replace(final)
        finally:
            part.unlink(missing_ok=True)
        asset = ctx.assets._describe(final)
        await ctx.tell(actor, {"type": "assets", "assets": ctx.assets.list(actor)})
        return asset

    @router.delete("/assets/{asset_id}")
    async def delete_asset(asset_id: str, actor: str | None = Depends(who)):
        checked(ctx.assets.delete, actor, asset_id)
        await ctx.tell(actor, {"type": "assets", "assets": ctx.assets.list(actor)})
        return {"ok": True}

    @router.get("/assets/{asset_id}/file")
    def get_asset(asset_id: str, inline: bool = False, actor: str | None = Depends(who)):
        path = checked(ctx.assets.path, actor, asset_id)
        name = path.name.partition("__")[2]
        media = INLINE_TYPES.get(path.suffix.lower())
        # Anything that could run in a browser (HTML, SVG …) is only ever a download.
        show_inline = inline and media is not None and kind_of(name) in ("image", "video", "audio")
        return FileResponse(path, media_type=media if show_inline else "application/octet-stream", filename=name,
                            content_disposition_type="inline" if show_inline else "attachment",
                            headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})

    # -- profile picture ------------------------------------------------------------------------
    @router.get("/avatar")
    def get_avatar(actor: str | None = Depends(who)):
        path = ctx.prefs.avatar_path(actor)
        data = path.read_bytes() if path.exists() else b""
        if not data:
            raise HTTPException(404, "no picture")
        return Response(data, media_type=picture_type(data), headers={"X-Content-Type-Options": "nosniff",
                                                                      "Content-Security-Policy": "sandbox"})

    @router.post("/avatar")
    async def set_avatar(file: UploadFile = File(...), actor: str | None = Depends(who)):
        data = await file.read(MAX_AVATAR + 1)
        if len(data) > MAX_AVATAR:
            raise HTTPException(413, "Pictures can be up to 3 MB")
        if not picture_type(data):
            raise HTTPException(400, "Use a PNG, JPEG, GIF or WebP picture")
        path = ctx.prefs.avatar_path(actor)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        prefs = read_prefs(actor)
        await ctx.tell(actor, {"type": "prefs", "prefs": prefs})
        return prefs

    @router.delete("/avatar")
    async def remove_avatar(actor: str | None = Depends(who)):
        ctx.prefs.avatar_path(actor).unlink(missing_ok=True)
        prefs = read_prefs(actor)
        await ctx.tell(actor, {"type": "prefs", "prefs": prefs})
        return prefs

    # -- bug reports ----------------------------------------------------------------------------
    async def bugs_changed(owner: str | None = None) -> None:
        await ctx.hub.broadcast({"type": "bugs", "open": ctx.bugs.open_count()})  # no actor: the host's side only
        if owner:
            await ctx.tell(owner, {"type": "bugs"})

    @router.get("/bugs")
    def list_bugs(actor: str | None = Depends(who)):
        return {"bugs": ctx.bugs.list(None if is_host(actor) else actor), "host": is_host(actor), "open": ctx.bugs.open_count() if is_host(actor) else 0}

    @router.post("/bugs")
    async def report_bug(body: dict, reporter: str = Query(""), actor: str | None = Depends(who)):
        try:
            bug = ctx.bugs.add(actor, reporter[:40], body.get("text", ""), body.get("where", ""), body.get("errors") or [])
        except ValueError as e:
            raise HTTPException(400, str(e))
        await bugs_changed(actor)
        return bug

    @router.post("/bugs/{bug_id}")
    async def change_bug(bug_id: str, body: dict, _: None = Depends(host_only)):
        bug = checked(ctx.bugs.set_status, bug_id, body.get("status"))
        await bugs_changed(bug.get("actor"))
        return bug

    @router.delete("/bugs/{bug_id}")
    async def delete_bug(bug_id: str, _: None = Depends(host_only)):
        owner = checked(ctx.bugs.delete, bug_id).get("actor")
        await bugs_changed(owner)
        return {"ok": True}

    @router.post("/bugs/{bug_id}/fix")
    async def fix_bug(bug_id: str, _: None = Depends(host_only)):
        """Only the host can start a fix: a report alone never makes the AI do anything."""
        outcome = await ctx.fix_bug(checked(ctx.bugs.get, bug_id))
        if outcome.get("started"):
            bug = ctx.bugs.set_status(bug_id, "fixing")
            await bugs_changed(bug.get("actor"))
        return outcome

    # -- Claude spending ------------------------------------------------------------------------
    @router.get("/claude")
    def claude_usage(_: None = Depends(host_only)):
        return ctx.budget.describe()

    @router.post("/claude")
    async def set_claude(body: dict, _: None = Depends(host_only)):
        try:
            ctx.settings.update({"claude_budget": body})
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e))
        return ctx.budget.describe()

    return router

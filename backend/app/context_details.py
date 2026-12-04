"""The whole of what an AI has in mind for a chat, for Context's details: each part and its size, and what's in it.

- A chat carrying on a Claude Code conversation: Claude Code's own count (its /context), for that very conversation:
  system prompt, system and MCP tools (and deferred ones), MCP server instructions, custom agents, skills, memory files,
  messages, free space and the autocompact buffer, with each tool, agent, skill and memory file listed. Asked on a
  throwaway copy of the conversation, so the conversation itself isn't changed. It's counted locally: it costs no usage.
- A chat carrying on a Codex conversation: what Codex last noted in it (tokens used, of how many).
- Everything else (local AIs, API models, ChatGPT, Claude and Gemini through Shared Canvas): Shared Canvas's own latest
  request for the chat, taken apart: system prompt (with its text), app tools, MCP tools, messages, tool results.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from .gateway.base import estimate_tokens

_CACHE: dict[str, tuple[float, dict]] = {}
KEEP_SECONDS = 45


def tokens_of(text: str) -> int:
    """ "2.9k" -> 2900, "1.2m" -> 1200000, "631" -> 631."""
    found = re.match(r"\s*([\d.,]+)\s*([km]?)", str(text or ""), re.I)
    if not found:
        return 0
    number = float(found.group(1).replace(",", ""))
    return int(number * {"k": 1_000, "m": 1_000_000}.get(found.group(2).lower(), 1))


def _table(lines: list[str]) -> tuple[list[str], list[list[str]]]:
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines if line.strip().startswith("|")]
    rows = [r for r in rows if not all(re.fullmatch(r":?-+:?", c) for c in r if c)]
    return (rows[0], rows[1:]) if rows else ([], [])


def parse_claude(markdown: str) -> dict:
    """Claude Code's /context answer (markdown) as parts and lists."""
    out: dict = {"source": "Claude Code", "categories": [], "sections": []}
    if found := re.search(r"\*\*Model:\*\*\s*(\S+)", markdown):
        out["model"] = found.group(1)
    if found := re.search(r"\*\*Tokens:\*\*\s*([\d.,]+[km]?)\s*/\s*([\d.,]+[km]?)", markdown, re.I):
        out["used"], out["limit"] = tokens_of(found.group(1)), tokens_of(found.group(2))
    for block in re.split(r"(?m)^###\s+", markdown)[1:]:
        title, _, body = block.partition("\n")
        columns, rows = _table(body.splitlines())
        if not columns:
            continue
        if title.strip().lower().startswith("estimated usage"):
            out["categories"] = [{"name": r[0], "tokens": tokens_of(r[1]) if len(r) > 1 else 0} for r in rows if r and r[0]]
        else:
            out["sections"].append({"title": title.strip(), "columns": columns, "rows": rows[:400]})
    return out


async def claude_context(cli, account: dict, link: dict) -> dict:
    """Claude Code's own count for the linked conversation (cached a little: it takes a few seconds)."""
    key = f"claude:{account['id']}:{link['id']}"
    if (hit := _CACHE.get(key)) and time.monotonic() - hit[0] < KEEP_SECONDS:
        return hit[1]
    run = cli.CliRun(account=account, link=link)
    cli._link_file(run)
    cmd = [*cli.program("claude"), "-p", "/context", "--output-format", "json", "--resume", link["id"], "--fork-session",
           "--no-session-persistence"]
    cwd = link["cwd"] if Path(link.get("cwd") or "").is_dir() else None
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=cwd, env=cli.ACCOUNTS.env(account), stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                creationflags=cli.NO_WINDOW)
    try:
        raw, _ = await asyncio.wait_for(proc.communicate(), 90)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError("Claude Code took too long to count its context")
    text = raw.decode("utf-8", "replace")
    start = text.find("{")
    try:
        result = json.loads(text[start:])["result"] if start >= 0 else ""
    except (ValueError, KeyError):
        result = ""
    if "Context Usage" not in result:
        raise RuntimeError("Claude Code didn't say what's in its context")
    details = parse_claude(result)
    _CACHE[key] = (time.monotonic(), details)
    return details


def codex_context(link: dict) -> dict:
    """What Codex last noted in the conversation's file: tokens in its context, of how many."""
    path = Path(link.get("path") or "")
    info = None
    try:
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size - 2_000_000))
            for line in f:
                if b'"token_count"' in line:
                    try:
                        payload = json.loads(line).get("payload") or {}
                    except ValueError:
                        continue
                    info = payload.get("info") or info
    except OSError:
        pass
    out = {"source": "Codex", "categories": [], "sections": [],
           "note": "Codex only says how full its context is, not what each part holds."}
    if info:
        last = info.get("last_token_usage") or {}
        used = int(last.get("input_tokens") or 0) + int(last.get("output_tokens") or 0)
        out.update(used=used, limit=int(info.get("model_context_window") or 0) or None)
        out["categories"] = [{"name": "Conversation so far", "tokens": used}]
        if out["limit"]:
            out["categories"].append({"name": "Free space", "tokens": max(0, out["limit"] - used)})
    return out


def own_context(messages: list[dict], tools: list[dict], snapshot: dict | None, agents: list[str]) -> dict:
    """Shared Canvas's own latest request for the chat, taken apart."""
    system = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
    app_tools, mcp_tools = [], []
    for tool in tools or []:
        size = estimate_tokens(json.dumps(tool, ensure_ascii=False))
        name = str(tool.get("name") or "")
        if name.startswith("mcp__"):
            server, _, short = name[5:].partition("__")
            mcp_tools.append([short or name, server, f"{size:,}"])
        else:
            app_tools.append([name, f"{size:,}"])
    roles: dict[str, list[int]] = {}
    for m in messages:
        if m.get("role") == "system":
            continue
        size = estimate_tokens(str(m.get("content") or "")) + sum(
            estimate_tokens(json.dumps(getattr(c, "arguments", {}), ensure_ascii=False)) for c in m.get("tool_calls") or [])
        roles.setdefault({"tool": "Tool results"}.get(m["role"], m["role"].capitalize()), [0, 0])
        roles[{"tool": "Tool results"}.get(m["role"], m["role"].capitalize())][0] += 1
        roles[{"tool": "Tool results"}.get(m["role"], m["role"].capitalize())][1] += size
    counts = (snapshot or {}).get("counts") or {}
    used = (snapshot or {}).get("input") or sum(counts.values())
    limit = (snapshot or {}).get("limit")
    categories = [{"name": "System prompt", "tokens": counts.get("system", estimate_tokens(system))},
                  {"name": "App tools", "tokens": counts.get("tools", 0)},
                  {"name": "MCP tools", "tokens": counts.get("mcp", 0)},
                  {"name": "Messages", "tokens": counts.get("messages", 0)},
                  {"name": "Tool results", "tokens": counts.get("results", 0)}]
    if limit:
        categories.append({"name": "Free space", "tokens": max(0, limit - used)})
    sections = [{"title": "Messages", "columns": ["Who", "Count", "Tokens"], "rows": [[k, str(v[0]), f"{v[1]:,}"] for k, v in roles.items()]},
                {"title": "App tools", "columns": ["Tool", "Tokens"], "rows": sorted(app_tools, key=lambda r: -int(r[1].replace(",", "")))},
                {"title": "MCP tools", "columns": ["Tool", "Server", "Tokens"], "rows": mcp_tools},
                {"title": "Agents", "columns": ["Agent"], "rows": [[a] for a in agents]}]
    return {"source": "Shared Canvas", "model": (snapshot or {}).get("model"), "used": used, "limit": limit,
            "categories": categories, "sections": [s for s in sections if s["rows"]], "system_prompt": system[:60_000]}

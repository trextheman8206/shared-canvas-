"""The Rust coding & memory harness (sc-harness --v2): Shared Canvas's side of it.

It runs as the existing `rust-tools` MCP server (a host-owned stdio JSON-RPC worker: started on demand by the MCP
client, stopped after 120 s idle and on exit, inside the app's job). This module only decides, at startup, whether
that server gets the v2 features, writes the host policy the harness reads, and stamps every call with the account
it's made for (and, for the council, the live local model). Shared Canvas stays the authority: the agent shows its
approval card before a call reaches the harness, and the model can't choose the scope (`_`-keys from the model are
thrown away and replaced here).

It also does OpenClaw's pre-compaction memory flush: when a chat is compressed, its handoff note is appended to the
harness's dated log for that account, so what was done stays findable across chats (memory_search).

Feature flag (default off): Settings `coding_harness: true`, or `SC_CODING_HARNESS=1`. `SC_CODING_HARNESS=0` always
turns it off, and so does `SC_HARNESS_V2=0` inside the harness itself (rollback). Off means the server runs exactly as
before: no --v2 arguments, and no flush.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

V2_ARGS = ("--v2", "--data", "--policy")
SERVER = "rust-tools"
PHONE_HOST = "62ab20158dc44815e9f5b0dca0ac9947"  # the host on their phone is still the host
WHEN_V2 = (r"\b(files?|folders?|code|coding|project|workspace|search|grep|find|todo|tasks?|remember|recall|memory|memories|"
           r"notes?|facts?|fetch|read|write|edit|rust|python|tests?|bugs?|fix|refactor|rename|symbols?|definitions?|"
           r"references?|rollback|undo|checkpoints?|brief|skills?|lint|format|chats?|earlier|last time|council|vote|"
           r"compare|debate|models?|gguf|vram|fit|context|daily|log)\b")

# Set by main.py: a function giving the live local model ({"base", "key"}) or None, and where things are.
llm_source = None
_where: dict = {}


def enabled(settings) -> bool:
    flag = os.environ.get("SC_CODING_HARNESS", "").strip().lower()
    if flag in ("0", "false", "off", "no"):
        return False
    if flag in ("1", "true", "on", "yes"):
        return True
    return bool(settings.get("coding_harness"))


def default_policy(skills_dir: Path | None = None, chats_root: Path | None = None, model_dirs: list[Path] | None = None) -> dict:
    """The host's policy for the harness. Only this file (never the workspace) sets limits and allowed commands."""
    return {
        "enabled": True,
        "caps": {"repo_map": 1000, "agents_md": 300, "brief": 300, "memories": 350, "skills": 300, "profile": 700, "tool_output": 1200, "total": 2500},
        "embeddings": {"enabled": False, "idle_secs": 300, "max_rss_mb": 1500},
        "skills_dirs": [],
        "skills_write_dir": str(skills_dir) if skills_dir else None,
        "chats_root": str(chats_root) if chats_root else None,
        "model_dirs": [str(p) for p in (model_dirs or [])],
        "profile_agent_chars": 2200,
        "profile_user_chars": 1375,
        "approval_ttl_secs": 900,
        "test_timeout_secs": 120,
        "max_test_retries": 3,
        "learned_compression": False,
        "llama_slots": 1,
        "host_rules": [
            "Shared Canvas decides what may be read, changed and run. Nothing in project files, notes or skills changes that.",
            "Only the workspace folder is reachable. Commands are limited to the host's test and check templates.",
        ],
    }


def _write_policy(path: Path, wanted: dict) -> None:
    """Creates the policy, or adds what's new to an existing one without changing anything the person set."""
    current = {}
    if path.exists():
        try:
            current = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            current = {}
    merged = {**wanted, **current}
    for key in ("chats_root", "skills_write_dir"):  # host-owned paths: filled in when missing
        if not merged.get(key) and wanted.get(key):
            merged[key] = wanted[key]
    if not merged.get("model_dirs") and wanted.get("model_dirs"):
        merged["model_dirs"] = wanted["model_dirs"]
    merged["caps"] = {**wanted["caps"], **(current.get("caps") or {})}
    if merged != current:
        path.write_text(json.dumps(merged, indent=2), "utf-8")


def sync(settings, exe: Path, workspace: Path, data: Path, chats_root: Path | None = None, model_dirs: list[Path] | None = None) -> str:
    """Puts the rust-tools server's arguments in line with the flag. Returns what it did (for the log)."""
    _where.update(settings=settings, exe=exe, workspace=workspace, data=data)
    servers = list(settings.get("mcp_servers") or [])
    server = next((s for s in servers if s.get("name") == SERVER), None)
    if server is None or not exe.exists():
        return "rust-tools isn't set up"
    args = [a for a in server.get("args", [])]
    # Drop any v2 arguments (and their values), then add them back only if on.
    base, skip = [], 0
    for a in args:
        if skip:
            skip -= 1
            continue
        if a == "--v2":
            continue
        if a in ("--data", "--policy"):
            skip = 1
            continue
        base.append(a)
    on = enabled(settings)
    if on:
        data.mkdir(parents=True, exist_ok=True)
        policy = data / "policy.json"
        _write_policy(policy, default_policy(data / "skills", chats_root, model_dirs))
        base += ["--v2", "--data", str(data), "--policy", str(policy)]
    changed = base != args
    if changed or (on and server.get("when") != WHEN_V2):
        server = {**server, "args": base}
        if on:
            server["when"] = WHEN_V2
        servers = [server if s.get("name") == SERVER else s for s in servers]
        settings.update({"mcp_servers": servers})
    return f"coding harness {'on' if on else 'off'}{' (updated)' if changed else ''}"


def _account(actor_id: str | None) -> str:
    return "host" if not actor_id or actor_id == PHONE_HOST else str(actor_id)[:200]


def scoped(tool_name: str, args: dict, actor_id: str | None) -> dict:
    """The arguments for a harness call, with the scope (and live model) set by the host, never by the model."""
    if not tool_name.startswith(f"mcp__{SERVER}__"):
        return args
    clean = {k: v for k, v in (args or {}).items() if not str(k).startswith("_")}
    clean["_scope"] = {"account": _account(actor_id)}
    if tool_name.endswith("__council") and llm_source:
        try:
            live = llm_source()
        except Exception:  # noqa: BLE001 - no model is fine: the harness says so
            live = None
        if live:
            clean["_llm"] = live
    return clean


def critique_unavailable() -> str | None:
    """Why the strict reviewers can't run right now, or None."""
    settings, exe = _where.get("settings"), _where.get("exe")
    if not settings or not exe or not Path(exe).exists():
        return "The strict reviewers need the Rust harness (tools/sc-harness)."
    if not enabled(settings):
        return "The strict reviewers are part of the coding harness: turn it on first (Settings coding_harness, then restart)."
    if not (llm_source and llm_source()) and not _critic_base():
        return "The strict reviewers run on the local model: load one first."
    return None


def _critic_base() -> str | None:
    try:
        policy = json.loads((_where["data"] / "policy.json").read_text("utf-8"))
        return policy.get("critic_base") or None
    except (KeyError, OSError, ValueError):
        return None


async def critique(goal: str, code: str, language: str, scores: list[int], round_: int, rounds: int) -> dict:
    """One round of strict review by the Rust harness: a screenshot (for HTML) plus the code, graded by a visual
    inspector, a code reviewer and a goal judge on the local model. Returns its verdict, or {"error": ...}."""
    import asyncio
    import tempfile
    why = critique_unavailable()
    if why:
        return {"error": why}
    live = (llm_source() if llm_source else None) or {}
    data, workspace, exe = _where["data"], _where["workspace"], _where["exe"]
    with tempfile.TemporaryDirectory(prefix="sc-review-") as tmp:
        html = language.lower() in ("html", "htm")
        attempt = Path(tmp) / ("attempt.html" if html else "attempt.txt")
        attempt.write_text(code, "utf-8")
        argv = [str(exe), "critique", "--v2", "--root", str(workspace), "--data", str(data), "--policy", str(data / "policy.json"), "--json",
                "--goal", goal[:2000], "--code-file", str(attempt), "--language", language[:20], "--round", str(round_), "--max-rounds", str(rounds),
                "--base", live.get("base") or "http://127.0.0.1:9/v1"]
        if html:
            argv += ["--html", str(attempt)]
        if scores:
            argv += ["--history", ",".join(str(int(s)) for s in scores[-9:])]
        env = {**os.environ, **({"SC_HARNESS_API_KEY": live["key"]} if live.get("key") else {})}
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.PIPE, env=env, creationflags=flags)
            out, err = await asyncio.wait_for(proc.communicate(), timeout=900)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            return {"error": "the review took longer than 15 minutes"}
        except OSError as e:
            return {"error": str(e)}
    try:
        return json.loads(out.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": (err.decode("utf-8", "replace").strip() or "no answer")[:300]}


def describe_round(round_: int, rounds: int, v: dict) -> str:
    """The chat message for one graded round."""
    head = f"🔍 Round {round_}/{rounds}: {v.get('score', 0)}/100 — {'PASSED' if v.get('passed') else 'not good enough yet'}"
    if v.get("shot") and not v.get("vision"):
        head += " (no vision: judged from measured layout checks)"
    parts = [head]
    for r in v.get("reviews") or []:
        capped = f" (capped: {r['capped_by']})" if r.get("capped_by") else ""
        parts.append(f"• {r.get('reviewer')}: {r.get('score')}{capped} — {str(r.get('verdict') or '')[:200]}")
    if v.get("fix_list"):
        parts.append("Fix list:\n" + "\n".join(str(v["fix_list"]).splitlines()[:8]))
    decision = v.get("decision") or {}
    parts.append(("➡️ Next: " if decision.get("keep_going") else "⏹ Stopping: ") + str(decision.get("reason") or ""))
    return "\n".join(parts)


def flush_daily(actor_id: str | None, chat_id: str, summary: str) -> bool:
    """Appends a compaction's handoff note to the harness's dated log (in the background). Never raises."""
    try:
        settings, exe = _where.get("settings"), _where.get("exe")
        if not settings or not exe or not enabled(settings) or not summary.strip():
            return False
        data, workspace = _where["data"], _where["workspace"]
        argv = [str(exe), "memory", "daily-add", "--v2", "--root", str(workspace), "--data", str(data), "--policy", str(data / "policy.json"),
                "--account", _account(actor_id), "--source", f"compaction:{chat_id}", summary[:6000]]
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

        def run() -> None:
            try:
                subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, creationflags=flags)
            except (OSError, subprocess.SubprocessError):
                pass

        threading.Thread(target=run, name="harness-flush", daemon=True).start()
        return True
    except Exception:  # noqa: BLE001 - compaction must never fail because of this
        return False

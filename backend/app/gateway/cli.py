"""Your Claude, ChatGPT and Gemini subscriptions, used through each company's own program.

None of these companies lets another app sign in to a paid plan, so Shared Canvas runs their programs (Claude Code,
Codex, Gemini CLI) on this laptop, and you sign in to each one yourself in the browser. Each account keeps its sign-in
in a folder of its own, so two accounts from the same company work side by side.

Tools: the program is given one MCP server, `canvas` (cli_mcp_bridge.py), offering exactly the tools Shared Canvas
offers the model on that step. When the program calls one, the call comes back here and is handed to the agent as an
ordinary tool call; the program waits. The agent runs it as it would for any model (approvals and all), and the next
step passes the result back, so the same program carries on. The programs' own tools (shell, file editing, web) are
switched off: everything goes through Shared Canvas's.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

from .antigravity_status import AccountMonitor, model_choices
from .base import BaseModelProvider, Completion, ProviderError, ToolCall, count_tokens, reply_stream, request_actor, stream_text

WINDOWS = os.name == "nt"
NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BRIDGE_SCRIPT = Path(__file__).with_name("cli_mcp_bridge.py")
IDLE_LIMIT = 600.0  # a program that says nothing for this long has stalled
LEFT_WAITING = 1800.0  # a run whose tool result never came back (the turn was abandoned)

BRANDS: dict[str, dict] = {
    "claude": {"label": "Claude", "maker": "Anthropic", "home_env": "CLAUDE_CONFIG_DIR",
               "models": [["default", "Your plan's usual model"], ["opus", "Opus"], ["sonnet", "Sonnet"], ["haiku", "Haiku"]]},
    "chatgpt": {"label": "ChatGPT", "maker": "OpenAI", "home_env": "CODEX_HOME",
                "models": [["default", "Your plan's usual model"]]},
    "gemini": {"label": "Gemini", "maker": "Google", "home_env": "GEMINI_CLI_HOME",
               "models": [["default", "Your plan's usual model"]]},
}


def antigravity() -> Path | None:
    """Google's Antigravity CLI, which took over from Gemini CLI for personal Google accounts (Google AI Pro included)."""
    exe = programs_dir() / "antigravity" / ("agy.exe" if WINDOWS else "agy")
    return exe if exe.exists() else None


def programs_dir() -> Path:
    return Path(os.environ.get("CW_AI_PROGRAMS") or Path.home() / "SharedCanvasData" / "ai-programs")


def accounts_dir() -> Path:
    return Path(os.environ.get("CW_AI_ACCOUNTS_DIR") or Path.home() / "SharedCanvasData" / "ai-accounts")


def program(brand: str) -> list[str] | None:
    """The command that starts a brand's program, or None when it isn't installed."""
    modules = programs_dir() / "node_modules"
    if brand == "claude":
        exe = modules / "@anthropic-ai" / "claude-code" / "bin" / ("claude.exe" if WINDOWS else "claude")
        return [str(exe)] if exe.exists() else None
    if brand == "chatgpt":
        vendor = modules / "@openai" / "codex-win32-x64" / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe"
        if WINDOWS and vendor.exists():
            return [str(vendor)]
        script = modules / "@openai" / "codex" / "bin" / "codex.js"
    else:
        if agy := antigravity():
            return [str(agy)]
        script = modules / "@google" / "gemini-cli" / "bundle" / "gemini.js"
    node = shutil.which("node")
    return [node, str(script)] if node and script.exists() else None


def _private_browser() -> Path:
    """A tiny script that opens a link in a private Edge window. Your normal browser is already signed in to your
    first account, so a second account's sign-in would just approve that one again."""
    path = accounts_dir() / "open-private.cmd"
    text = '@echo off\r\nstart "" msedge.exe --inprivate %1\r\n'
    if not path.exists() or path.read_text("utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
    return path


# -- accounts -------------------------------------------------------------------------------------

class AiAccounts:
    """The accounts you've added: a name, a brand, and a folder that holds that account's sign-in."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._status: dict[str, tuple[float, dict]] = {}
        self._usage: dict[str, tuple[float, dict]] = {}
        self._antigravity: dict[str, AccountMonitor] = {}
        try:
            self.items: list[dict] = json.loads(path.read_text("utf-8")).get("accounts", [])
        except (OSError, ValueError):
            self.items = []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"accounts": self.items}, indent=1), "utf-8")
        tmp.replace(self.path)

    def get(self, account_id: str) -> dict | None:
        return next((a for a in self.items if a["id"] == account_id), None)

    def home(self, account: dict) -> Path:
        return accounts_dir() / account["id"]

    def _monitor(self, account: dict) -> AccountMonitor:
        key = "windows-sign-in" if WINDOWS else account["id"]
        if key not in self._antigravity:
            self._antigravity[key] = AccountMonitor()
        return self._antigravity[key]

    async def _gemini_snapshot(self, account: dict, fresh: bool = False) -> dict:
        # Windows Antigravity uses the same Google identity across CLI homes. Use a profile in
        # which the person has already completed Google's own welcome screens for the quota read.
        homes = [self.home(a) for a in self.items if a["brand"] == "gemini"] + [Path.home()] if WINDOWS else [self.home(account)]
        return await self._monitor(account).get(antigravity(), self.env(account), self.home(account), homes, fresh)

    def add(self, brand: str, name: str = "") -> dict:
        if brand not in BRANDS:
            raise ValueError("Pick Claude, ChatGPT or Gemini")
        same = sum(1 for a in self.items if a["brand"] == brand)
        name = re.sub(r"\s+", " ", name).strip()[:40] or ("Main" if not same else f"Account {same + 1}")
        account = {"id": uuid.uuid4().hex[:10], "brand": brand, "name": name, "added": int(time.time())}
        self.items.append(account)
        self.home(account).mkdir(parents=True, exist_ok=True)
        self._save()
        return account

    def rename(self, account_id: str, name: str) -> dict:
        account = self.get(account_id)
        if not account:
            raise KeyError(account_id)
        account["name"] = re.sub(r"\s+", " ", name).strip()[:40] or account["name"]
        self._save()
        return account

    def remove(self, account_id: str) -> None:
        """Forgets the account and its sign-in on this laptop. The account itself is untouched."""
        account = self.get(account_id)
        if not account:
            raise KeyError(account_id)
        self.items.remove(account)
        self._save()
        self._status.pop(account_id, None)
        home = self.home(account)
        if home.parent == accounts_dir() and home.name == account_id:  # never anything but that account's own folder
            shutil.rmtree(home, ignore_errors=True)

    def env(self, account: dict) -> dict:
        home = self.home(account)
        home.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k not in ("CW_INTERNAL_TOKEN", "CW_CONTROL_URL", "CONTROL_TOKEN",
                                                                  "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")}
        env[BRANDS[account["brand"]]["home_env"]] = str(home)
        if account["brand"] == "gemini" and antigravity():
            # Its settings, MCP servers and transcripts stay in this account's folder, away from the Antigravity app's.
            env.update(USERPROFILE=str(home), HOME=str(home), ANTIGRAVITY_GEMINI_DIR=str(home / ".gemini"))
        elif account["brand"] == "gemini":
            self._gemini_settings(home)
        return env

    @staticmethod
    def _gemini_settings(home: Path) -> None:
        """Gemini CLI signs in with Google when its settings say so; otherwise it asks which way, every time."""
        path = home / ".gemini" / "settings.json"
        try:
            settings = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            settings = {}
        want = {"security": {"auth": {"selectedType": "oauth-personal"}, "folderTrust": {"enabled": False}},
                "privacy": {"usageStatisticsEnabled": False}, "general": {"disableAutoUpdate": True}}
        merged = {**settings, **{k: {**settings.get(k, {}), **v} for k, v in want.items()}}
        if merged != settings:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(merged, indent=1), "utf-8")

    def sign_in(self, account_id: str) -> None:
        """Opens a window where the company's own program signs you in, in your browser. Shared Canvas never sees the password."""
        account = self.get(account_id)
        if not account:
            raise KeyError(account_id)
        command = program(account["brand"])
        if not command:
            raise RuntimeError(f"{BRANDS[account['brand']]['label']}'s program isn't installed")
        brand, label = account["brand"], BRANDS[account["brand"]]["label"]
        args = {"claude": ["auth", "login", "--claudeai"], "chatgpt": ["login"], "gemini": []}[brand]
        notes = {
            "claude": ["A private browser window opens, with nobody signed in, so you can pick which Claude account this is.",
                       "Sign in there - Continue with Google is fine - and press Authorize. Then close this window."],
            "chatgpt": ["Your browser opens. Sign in there - Continue with Google is fine. Then close this window."],
            "gemini": ["Gemini starts in this window. When it asks Do you want to continue, press Enter.",
                       "If it asks how to sign in, pick Sign in with Google.",
                       "Your browser opens: choose your Google account and allow it.",
                       "When Gemini says you're signed in, type /quit and press Enter, then close this window."],
        }[brand]
        if brand == "gemini" and antigravity():
            args = []
            notes = ["Antigravity, Google's program for Gemini, starts in this window.",
                     "If it asks you to sign in, follow it: your browser opens, choose your Google account and allow it.",
                     "On Windows all Gemini entries use the same Antigravity sign-in.",
                     "To switch Google accounts, type /logout and follow the Google sign-in steps.",
                     "Finish the welcome screens, then type /quit and press Check in Shared Canvas."]
            self._monitor(account).checked = float("-inf")
        env = self.env(account)
        if brand == "claude":
            env["BROWSER"] = str(_private_browser())  # Claude Code opens its sign-in link with whatever BROWSER names
        self._status.pop(account_id, None)
        home = self.home(account)
        if WINDOWS:
            # A script file, not one long `cmd /c` line: cmd mangles quoted paths with spaces (C:\Program Files\nodejs),
            # which is why Gemini's window opened and then did nothing.
            quoted = " ".join(f'"{part}"' for part in [*command, *args])
            safe = lambda s: re.sub(r"[&|<>^%\"()]", "", s)  # noqa: E731  nothing in a line cmd could read as a command
            script = home / "sign-in.cmd"
            script.write_bytes(("\r\n".join([
                "@echo off", f"title Sign in to {safe(label)}: {safe(account['name'])}", "chcp 65001 >nul",
                *[f"echo {safe(line)}" for line in notes], "echo.", quoted, "echo.", "echo You can close this window now.", "pause >nul",
            ]) + "\r\n").encode("utf-8"))
            subprocess.Popen(["cmd", "/c", str(script)], env=env, cwd=str(home), creationflags=NEW_CONSOLE)
        else:
            subprocess.Popen([*command, *args], env=env, cwd=str(home))

    async def status(self, account_id: str, fresh: bool = False) -> dict:
        """Signed in or not, and as whom when the program says. Checked at most every 30 seconds."""
        account = self.get(account_id)
        if not account:
            raise KeyError(account_id)
        if account["brand"] == "gemini" and antigravity():
            report = await self._gemini_snapshot(account, fresh)
            result = {"installed": True, "signed_in": bool(report["models"]), "who": report["who"],
                      "models": self.models(account)}
            if report.get("problem"):
                result["problem"] = report["problem"]
            self._status[account_id] = (time.monotonic(), result)
            return result
        cached = self._status.get(account_id)
        if cached and not fresh and time.monotonic() - cached[0] < 30:
            return cached[1]
        result = {"installed": bool(program(account["brand"])), "signed_in": False, "who": ""}
        if result["installed"]:
            try:
                result.update(await self._check(account))
            except (OSError, asyncio.TimeoutError, ValueError) as e:
                result["problem"] = f"Couldn't check the sign-in ({type(e).__name__})"
        self._status[account_id] = (time.monotonic(), result)
        return result

    async def _check(self, account: dict) -> dict:
        brand, home = account["brand"], self.home(account)
        if brand == "gemini":
            creds = home / ".gemini" / "oauth_creds.json"
            who = ""
            try:
                who = json.loads((home / ".gemini" / "google_accounts.json").read_text("utf-8")).get("active") or ""
            except (OSError, ValueError):
                pass
            return {"signed_in": creds.exists(), "who": who}
        args = ["auth", "status", "--json"] if brand == "claude" else ["login", "status"]
        proc = await asyncio.create_subprocess_exec(*program(brand), *args, env=self.env(account), cwd=str(home),
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                    creationflags=NO_WINDOW)
        out, err = await asyncio.wait_for(proc.communicate(), 20)
        text = (out or b"").decode("utf-8", "replace")
        if brand == "claude":
            info = json.loads(text or "{}")
            inner = info.get("account") if isinstance(info.get("account"), dict) else {}
            return {"signed_in": bool(info.get("loggedIn")), "who": str(info.get("email") or inner.get("email") or "")}
        said = (text + (err or b"").decode("utf-8", "replace")).strip()
        return {"signed_in": proc.returncode == 0 and "not logged in" not in said.lower(), "who": ""}

    def cached_signed_in(self, account_id: str) -> bool | None:
        cached = self._status.get(account_id)
        return cached[1]["signed_in"] if cached else None

    # -- which models each sign-in offers ---------------------------------------------------------------
    def models(self, account: dict) -> list[list[str]]:
        """[[id, name], ...]: what this sign-in's program last said it offers (asking costs nothing), else the usual few."""
        if account["brand"] == "gemini" and antigravity():
            return [*BRANDS["gemini"]["models"], *model_choices(self._monitor(account).snapshot)]
        cached = getattr(self, "_models", {}).get(account["id"])
        return cached[1] if cached else BRANDS[account["brand"]]["models"]

    def models_soon(self, account: dict) -> list[list[str]]:
        """The model picker already checked the Gemini account. Other catalogues refresh in the background."""
        if account["brand"] == "gemini" and antigravity():
            return self.models(account)
        self._models = getattr(self, "_models", {})
        cached = self._models.get(account["id"])
        if not cached or time.monotonic() - cached[0] >= 3600:
            self._models[account["id"]] = (time.monotonic() - 3600 + 60, cached[1] if cached else BRANDS[account["brand"]]["models"])
            try:  # (asks again in a minute if this one fails)
                asyncio.get_running_loop().create_task(self._refresh_quietly(account))
            except RuntimeError:
                pass
        return self._models[account["id"]][1]

    async def _refresh_quietly(self, account: dict) -> None:
        self._models.pop(account["id"], None)
        await self.refresh_models(account)

    async def refresh_models(self, account: dict) -> list[list[str]]:
        """Ask the program for its current model list without sending a chat."""
        if account["brand"] == "gemini" and antigravity():
            await self._gemini_snapshot(account)
            return self.models(account)
        self._models = getattr(self, "_models", {})
        cached = self._models.get(account["id"])
        if cached and time.monotonic() - cached[0] < 3600:
            return cached[1]
        found: list[list[str]] = []
        try:
            if account["brand"] == "chatgpt" and program("chatgpt"):
                result = await self._app_server(account, "model/list", {})
                found = [[m.get("id") or m.get("model"), (m.get("displayName") or m.get("id")) + (" (its usual)" if m.get("isDefault") else "")]
                         for m in (result or {}).get("data") or [] if not m.get("hidden") and (m.get("id") or m.get("model"))]
        except (OSError, ValueError, asyncio.TimeoutError):
            found = []
        if found:
            found = [["default", "Your plan's usual model"], *found]
        self._models[account["id"]] = (time.monotonic(), found or BRANDS[account["brand"]]["models"])
        return self._models[account["id"]][1]

    async def _app_server(self, account: dict, method: str, params: dict | None = None) -> dict:
        """One request to ChatGPT's program (Codex app-server), which answers for the signed-in account."""
        proc = await asyncio.create_subprocess_exec(*program("chatgpt"), "app-server", env=self.env(account), cwd=str(self.home(account)),
                                                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL, limit=4 * 1024 * 1024, creationflags=NO_WINDOW)
        try:
            for message in ({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "shared-canvas", "version": "1"}}},
                            {"jsonrpc": "2.0", "method": "initialized"},
                            {"jsonrpc": "2.0", "id": 2, "method": method, **({"params": params} if params is not None else {})}):
                proc.stdin.write((json.dumps(message) + "\n").encode())
            await proc.stdin.drain()

            async def answer() -> dict:
                while line := await proc.stdout.readline():
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("id") == 2:
                        return msg
                raise ValueError("no answer")
            msg = await asyncio.wait_for(answer(), 20)
        finally:
            if proc.returncode is None:
                proc.kill()
        if "error" in msg:
            raise ValueError(str((msg["error"] or {}).get("message") or "it said no"))
        return msg.get("result") or {}

    # -- free limit resets -------------------------------------------------------------------------------
    CLAUDE_USAGE_PAGE = "https://claude.ai/settings/usage"

    async def use_reset(self, account_id: str) -> dict:
        """Uses one of the account's free limit resets, the one that runs out first. ChatGPT's program can do it; Claude's
        can't, so its usage page is opened for the person to press it there; Gemini has none."""
        account = self.get(account_id)
        if not account:
            raise KeyError(account_id)
        if account["brand"] == "claude":
            return {"ok": False, "open": self.CLAUDE_USAGE_PAGE, "note": "Claude's program can't use a limit reset, so its usage page opens: press it there."}
        if account["brand"] != "chatgpt":
            return {"ok": False, "note": "Gemini doesn't have limit resets."}
        usage = await self.usage(account_id, fresh=True)
        credits = (usage.get("resets") or {}).get("credits") or []
        if not credits:
            return {"ok": False, "note": "This account has no limit resets right now."}
        credit = sorted(credits, key=lambda c: c.get("expires") or 1e18)[0]
        await self._app_server(account, "account/rateLimitResetCredit/consume", {"creditId": credit["id"], "idempotencyKey": uuid.uuid4().hex})
        self._usage.pop(account_id, None)
        return {"ok": True, "usage": await self.usage(account_id, fresh=True)}

    # -- how much of each plan is used ---------------------------------------------------------------
    def _usage_file(self, account: dict) -> Path:
        return self.home(account) / "shared-canvas-usage.json"

    def note_out_of_quota(self, account_id: str, message: str, model: str = "") -> None:
        """One model's rejection calls for a fresh quota report across the separate model groups."""
        account = self.get(account_id)
        if not account:
            return
        self._monitor(account).checked = float("-inf")
        delay = re.search(r"resets in\s+([\d.]+[dhms](?:\s*[\d.]+[dhms])*)", message, re.I)
        label = model if model and model != "default" else "the requested model"
        note = f"Google reported a limit for {label}." + (f" It resets in {delay[1]}." if delay else "")
        self._usage[account_id] = (time.monotonic(), {"note": note})

    def note_usage(self, account_id: str, usage: dict) -> None:
        """What a program said about its limits during a reply (Claude says so with every reply, at no extra cost)."""
        account = self.get(account_id)
        if account and usage.get("windows"):
            usage = {**usage, "checked": int(time.time())}
            self._usage[account_id] = (time.monotonic(), usage)
            try:
                self._usage_file(account).write_text(json.dumps(usage), "utf-8")
            except OSError:
                pass

    async def usage(self, account_id: str, fresh: bool = False) -> dict:
        """{"windows": [{"name", "used" (percent), "resets" (unix time)}], "limited", "credits", "plan", "blocked", "checked"}.
        ChatGPT's program answers for free. Claude's only says while replying, so the last reply's numbers are shown;
        fresh=True sends it a one-word message to find out (a tiny part of the plan)."""
        account = self.get(account_id)
        if not account:
            raise KeyError(account_id)
        brand = account["brand"]
        if brand == "gemini" and not antigravity():
            return {"windows": [], "blocked": GEMINI_BLOCKED}
        if brand == "gemini":
            report = await self._gemini_snapshot(account, fresh)
            usage = report["usage"]
            cached = self._usage.get(account_id)
            if cached and not usage["windows"] and time.monotonic() - cached[0] < 90:
                return {**usage, "note": f"{usage['note']} {cached[1]['note']}"}
            return usage
        cached = self._usage.get(account_id)
        if brand == "chatgpt" and cached and not fresh and time.monotonic() - cached[0] < 60:
            return cached[1]
        if brand == "claude" and not fresh:
            shown = cached[1] if cached else None
            if shown is None:
                try:
                    shown = json.loads(self._usage_file(account).read_text("utf-8"))
                except (OSError, ValueError):
                    shown = None
            if not shown or time.time() - int(shown.get("checked") or 0) > 120:
                self.claude_refresh_soon(account_id)
            return shown or {"windows": [], "note": "Checking…"}
        if not program(brand):
            return {"windows": [], "note": "Its program isn't installed."}
        try:
            found = await (self._claude_usage(account) if brand == "claude" else self._chatgpt_usage(account))
        except (OSError, ValueError, asyncio.TimeoutError) as e:
            return {"windows": [], "note": f"Couldn't check ({type(e).__name__})."}
        found["checked"] = int(time.time())
        self._usage[account_id] = (time.monotonic(), found)
        if brand == "claude":
            self.note_usage(account_id, found)
        return found

    async def _chatgpt_usage(self, account: dict) -> dict:
        proc = await asyncio.create_subprocess_exec(*program("chatgpt"), "app-server", env=self.env(account), cwd=str(self.home(account)),
                                                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL, limit=4 * 1024 * 1024, creationflags=NO_WINDOW)
        try:
            for message in ({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "shared-canvas", "version": "1"}}},
                            {"jsonrpc": "2.0", "method": "initialized"}, {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"}):
                proc.stdin.write((json.dumps(message) + "\n").encode())
            await proc.stdin.drain()

            async def answer() -> dict:
                while line := await proc.stdout.readline():
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("id") == 2:
                        return msg
                raise ValueError("no answer")
            msg = await asyncio.wait_for(answer(), 20)
        finally:
            if proc.returncode is None:
                proc.kill()
        if "error" in msg:
            return {"windows": [], "note": str((msg["error"] or {}).get("message") or "It didn't say.")[:200]}
        return chatgpt_usage(msg.get("result") or {})

    async def _claude_usage(self, account: dict) -> dict:
        """Claude Code's own /usage report: the plan's real numbers, counting everything on this account (the Claude
        app, the phone, claude.ai), not just Shared Canvas's replies. A local command: it uses none of the plan."""
        proc = await asyncio.create_subprocess_exec(
            *program("claude"), "-p", "/usage", "--output-format", "json", "--no-session-persistence",
            env=self.env(account), cwd=str(self.home(account)), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=16 * 1024 * 1024, creationflags=NO_WINDOW)
        out, _ = await asyncio.wait_for(proc.communicate(), 90)
        text = out.decode("utf-8", "replace")
        try:
            report = json.loads(text[text.find("{"):]).get("result") or ""
        except ValueError:
            report = ""
        found = claude_usage_report(report)
        return found if found["windows"] else {"windows": [], "note": "Claude didn't say this time."}

    def claude_refresh_soon(self, account_id: str) -> None:
        """Claude's numbers move whenever the plan is used anywhere: shown numbers older than two minutes are checked
        again in the background (free), so Settings stays current without a press of Refresh."""
        if account_id in _REFRESHING:
            return
        _REFRESHING.add(account_id)

        async def go() -> None:
            try:
                await self.usage(account_id, fresh=True)
            finally:
                _REFRESHING.discard(account_id)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(go())

    def public(self) -> list[dict]:
        return [{**a, "label": BRANDS[a["brand"]]["label"], "maker": BRANDS[a["brand"]]["maker"],
                 "provider": provider_name(a["id"]), "models": self.models(a)} for a in self.items]


GEMINI_BLOCKED = ("Google stopped letting its Gemini CLI program use personal Google accounts, Google AI Pro included, in June "
                  "2026, so this sign-in can't answer any more. Gemini can come back through Google's newer Antigravity program.")
GEMINI_REFUSED = re.compile(r"IneligibleTier|no longer supported for Gemini Code Assist|UNSUPPORTED_CLIENT|migrate to the Antigravity", re.I)
WINDOW_NAMES = {"five_hour": "5-hour limit", "seven_day": "Weekly limit", "seven_day_opus": "Weekly Opus limit",
                "seven_day_sonnet": "Weekly Sonnet limit", "overage": "Extra usage"}


def _percent(value) -> int:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0
    return round(v * 100 if v <= 1.0 else v)  # Claude says 0.66 for 66%


def claude_usage(info: dict) -> dict:
    """Claude Code's rate_limit_event: how much of each of the plan's windows is used, and when it starts over."""
    windows = [{"name": WINDOW_NAMES.get(k, k.replace("_", " ")), "used": _percent(v.get("utilization")), "resets": v.get("resetsAt")}
               for k, v in (info.get("unifiedWindows") or {}).items() if isinstance(v, dict)]
    if not windows and info.get("rateLimitType"):
        windows = [{"name": WINDOW_NAMES.get(info["rateLimitType"], info["rateLimitType"]), "used": _percent(info.get("utilization")),
                    "resets": info.get("resetsAt")}]
    return {"windows": windows, "limited": info.get("status") == "rejected"}


_REFRESHING: set[str] = set()
_USAGE_LINE = re.compile(r"^\s*Current (session|week)(?:\s*\(([^)]+)\))?:\s*(\d+)%\s*used(?:\s*·\s*resets\s+([^(\n]+?))?\s*(?:\(|$)", re.I | re.M)


def _when(text: str) -> int | None:
    """ "Nov 12, 8:50pm" or "Nov 17, 4am" (this laptop's time) as a unix time; the next one of those if it's passed."""
    import datetime as dt
    text = re.sub(r"\s+", " ", (text or "").strip().rstrip(","))
    for fmt in ("%b %d, %I:%M%p", "%b %d, %I%p", "%b %d %I:%M%p", "%b %d %I%p"):
        try:
            found = dt.datetime.strptime(text.upper(), fmt)
        except ValueError:
            continue
        now = dt.datetime.now()
        when = found.replace(year=now.year)
        if when < now - dt.timedelta(days=1):
            when = when.replace(year=now.year + 1)
        return int(when.timestamp())
    return None


def claude_usage_report(report: str) -> dict:
    """Claude Code's /usage text: "Current session: 87% used · resets Nov 12, 8:50pm", "Current week (all models): 77%
    used · …", "Current week (Fable): 0% used · …" as the plan's windows."""
    windows = []
    for kind, which, used, resets in _USAGE_LINE.findall(report or ""):
        name = "5-hour limit" if kind.lower() == "session" else (
            "Weekly limit" if not which or which.lower() == "all models" else f"Weekly {which} limit")
        windows.append({"name": name, "used": int(used), "resets": _when(resets)})
    return {"windows": windows, "limited": any(w["used"] >= 100 for w in windows if w["name"] != "Extra usage")}


def chatgpt_usage(result: dict) -> dict:
    """Codex's account/rateLimits/read: the 5-hour and weekly windows, and credits bought on top."""
    limits = result.get("rateLimits") or {}
    windows = []
    for key in ("primary", "secondary"):
        w = limits.get(key) or {}
        if not w:
            continue
        mins = int(w.get("windowDurationMins") or 0)
        name = "5-hour limit" if mins == 300 else "Weekly limit" if mins == 10080 else f"{mins // 60}-hour limit" if mins else "Limit"
        used = w.get("usedPercent")
        windows.append({"name": name, "used": round(used) if isinstance(used, (int, float)) else 0, "resets": w.get("resetsAt")})
    credits = limits.get("credits") or {}
    resets = result.get("rateLimitResetCredits") or {}
    listed = [{"id": c.get("id") or c.get("creditId"), "expires": c.get("expiresAt") or c.get("expires_at") or c.get("expiry")}
              for c in resets.get("credits") or [] if isinstance(c, dict) and (c.get("id") or c.get("creditId"))]
    return {"windows": windows, "limited": result.get("ordinaryUsageAllowed") is False, "plan": limits.get("planType") or "",
            "credits": "unlimited" if credits.get("unlimited") else str(credits.get("balance") or "0") if credits else "",
            "resets": {"available": int(resets.get("availableCount") or len(listed)), "credits": listed}}


def provider_name(account_id: str) -> str:
    return f"ai-{account_id}"


def provider_config(account: dict) -> dict:
    return {"type": "cli", "account": account["id"], "brand": account["brand"], "discovery": "cli",
            "label": f"{BRANDS[account['brand']]['label']}: {account['name']}", "model": "default",
            "timeout": IDLE_LIMIT, "max_time": 3600, "vision": True}  # all three read screenshots (computer use)


EVERYONE = "*"  # a rule for all the host's users who haven't been given one of their own


_THINKING_SUFFIX = re.compile(
    r"\s+\((?:thinking(?:[ :/-]+(?:minimal|low|medium|high|max|xhigh))?|minimal|low|medium|high|max|xhigh)\)$",
    re.IGNORECASE,
)


def credit_model(account: dict | None, model: str) -> str:
    # Antigravity passes its display labels as model keys. Preserve every other provider's IDs.
    if not account or account.get("brand") != "gemini":
        return model
    return _THINKING_SUFFIX.sub("", model).strip() or model


class Allowances:
    """What each of the host's users may use of the host's AI accounts: per account on/off and daily credits, and per model
    on/off and its own daily credits. Off until the host turns it on. Credits are estimated tokens of what they send and
    what the AI writes back (4 characters each), counted per UTC day.

    {"rules": {user: {account: {"on", "daily", "models": {model: {"on", "daily"}}}}}, "used": {user: {account: {"day", "total", "models"}}}}
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            data = {}
        self.rules: dict = data.get("rules") or {}
        self.used: dict = data.get("used") or {}
        self.bonus: dict = data.get("bonus") or {}  # user -> account -> {"day", "amount"}: given to them today
        self.pots = None  # people.People: teams' shared pots, drawn on when someone's own credits run out

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"rules": self.rules, "used": self.used, "bonus": self.bonus}), "utf-8")
        tmp.replace(self.path)

    def _bonus(self, user: str, account_id: str) -> int:
        b = (self.bonus.get(user) or {}).get(account_id) or {}
        return int(b.get("amount") or 0) if b.get("day") == self._day() else 0

    def add_bonus(self, user: str, account_id: str, amount: int) -> None:
        """Credits someone gave this person for today."""
        self.bonus.setdefault(user, {})[account_id] = {"day": self._day(), "amount": self._bonus(user, account_id) + int(amount)}
        self._save()

    def cap(self, user: str, account_id: str) -> int | None:
        """Today's total: their daily amount plus what was given to them. None: no daily cap."""
        r = self.rule(user, account_id)
        return r["daily"] + self._bonus(user, account_id) if r["daily"] else None

    def left(self, user: str, account_id: str) -> int | None:
        cap = self.cap(user, account_id)
        return None if cap is None else max(0, cap - self._today(user, account_id)["total"])

    @staticmethod
    def _day() -> str:
        return time.strftime("%Y-%m-%d", time.gmtime())

    def rule(self, user: str, account_id: str) -> dict:
        """This person's rule for the account; if the host hasn't set one for them, the one for everyone ("*")."""
        mine = self.rules.get(user) or {}
        r = mine[account_id] if account_id in mine else (self.rules.get(EVERYONE) or {}).get(account_id) or {}
        return {"on": bool(r.get("on")), "daily": int(r.get("daily") or 0), "models": dict(r.get("models") or {})}

    def own_rule(self, user: str, account_id: str) -> bool:
        """Has the host set this account for this person themselves (so Everyone's rule doesn't apply to them)?"""
        return account_id in (self.rules.get(user) or {})

    def forget_own(self, user: str, account_id: str) -> None:
        """Back to Everyone's rule for this person."""
        (self.rules.get(user) or {}).pop(account_id, None)
        self._save()

    def _model_rule(self, account, rules, model):
        key = credit_model(account, model)
        variants = [rule for name, rule in rules.items() if credit_model(account, name) == key]
        positive = [int(rule["daily"]) for rule in variants if int(rule.get("daily") or 0) > 0]
        return {"on": all(rule.get("on", True) for rule in variants), "daily": min(positive, default=0)}

    def _model_usage(self, account, used):
        combined = {}
        for name, count in used.items():
            key = credit_model(account, name)
            combined[key] = combined.get(key, 0) + count
        return combined

    def set_rule(self, user: str, account_id: str, change: dict) -> dict:
        """change: {"on"?, "daily"?, "model"?: id, "model_on"?, "model_daily"?}. daily 0 means no daily cap of its own.
        user "*" is everyone the host hasn't set this account for one by one."""
        if not (user == EVERYONE or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", user or "")) or not ACCOUNTS or not ACCOUNTS.get(account_id):
            raise ValueError("unknown person or account")
        r = self.rule(user, account_id)
        if "on" in change:
            r["on"] = bool(change["on"])
        if "daily" in change:
            r["daily"] = max(0, min(100_000_000, int(change["daily"] or 0)))
        if change.get("model"):
            account = ACCOUNTS.get(account_id)
            model = credit_model(account, str(change["model"])[:80])
            m = self._model_rule(account, r["models"], model)
            for name in list(r["models"]):
                if credit_model(account, name) == model:
                    r["models"].pop(name)
            if "model_on" in change:
                m["on"] = bool(change["model_on"])
            if "model_daily" in change:
                m["daily"] = max(0, min(100_000_000, int(change["model_daily"] or 0)))
            r["models"][model] = m
        self.rules.setdefault(user, {})[account_id] = r
        self._save()
        return self.view(user, account_id)

    def _today(self, user: str, account_id: str) -> dict:
        u = (self.used.get(user) or {}).get(account_id) or {}
        return u if u.get("day") == self._day() else {"day": self._day(), "total": 0, "models": {}}

    def check(self, user: str, account_id: str, model: str) -> tuple[bool, str]:
        account = ACCOUNTS.get(account_id) if ACCOUNTS else None
        if not account:
            return False, "that account is gone"
        name = f"{BRANDS[account['brand']]['label']}: {account['name']}"
        r = self.rule(user, account_id)
        if not r["on"]:
            return False, f"The host hasn't turned on {name} for you."
        m = self._model_rule(account, r["models"], model)
        if not m.get("on", True):
            return False, f"The host hasn't allowed that model of {name} for you."
        today = self._today(user, account_id)
        cap = self.cap(user, account_id)
        if cap is not None and today["total"] >= cap and not (self.pots and self.pots.pot_for(user, account_id) > 0):
            return False, f"You've used today's {cap:,} credits on {name}. They come back tomorrow, or ask the host for more."
        if m.get("daily") and self._model_usage(account, today["models"]).get(credit_model(account, model), 0) >= m["daily"]:
            return False, f"You've used today's {m['daily']:,} credits on that model of {name}. Pick another, or ask the host."
        return True, ""

    def charge(self, user: str, account_id: str, model: str, credits: int) -> None:
        today = self._today(user, account_id)
        cap = self.cap(user, account_id)
        if cap is not None and self.pots and model not in ("given", "to team"):
            over = max(0, today["total"] + int(credits) - max(cap, today["total"]))
            if over:  # past their own credits: the rest comes out of their teams' pots
                credits = int(credits) - self.pots.draw(user, account_id, over)
        today["total"] += max(0, int(credits))
        today["models"][model] = today["models"].get(model, 0) + max(0, int(credits))
        self.used.setdefault(user, {})[account_id] = today
        self._save()

    def refund(self, user: str, account_id: str, model: str, credits: int) -> None:
        """Gives back what was taken for something that then didn't happen (a picture that failed)."""
        today = self._today(user, account_id)
        today["total"] = max(0, today["total"] - int(credits))
        today["models"][model] = max(0, today["models"].get(model, 0) - int(credits))
        self.used.setdefault(user, {})[account_id] = today
        self._save()

    def view(self, user: str, account_id: str) -> dict:
        r, today = self.rule(user, account_id), self._today(user, account_id)
        return {**r, "used": today["total"], "used_models": today["models"]}

    def for_user(self, user: str) -> list[dict]:
        """Every account, with this person's rules and today's use (for the host's Users screen)."""
        out = []
        for a in ACCOUNTS.items if ACCOUNTS else []:
            v = self.view(user, a["id"])
            choices = {}
            for model_id, label in ACCOUNTS.models(a):
                key = credit_model(a, model_id)
                choices.setdefault(key, key if a["brand"] == "gemini" and model_id != "default" else label)
            rules = {key: self._model_rule(a, v["models"], key) for key in choices}
            out.append({"account": a["id"], "label": f"{BRANDS[a['brand']]['label']}: {a['name']}", "brand": a["brand"],
                        "choices": list(choices.items()), "on": v["on"], "daily": v["daily"], "model_rules": rules,
                        "used": v["used"], "used_models": self._model_usage(a, v["used_models"]),
                        "own": user == EVERYONE or self.own_rule(user, a["id"])})  # False: Everyone's rule applies to them
        return out

    def usable(self, user: str) -> list[dict]:
        """What this person may pick right now: [{"provider", "model", "label", "left"}]."""
        out = []
        for a in ACCOUNTS.items if ACCOUNTS else []:
            r = self.rule(user, a["id"])
            if not r["on"] or a["brand"] == "gemini" and not antigravity():
                continue
            today = self._today(user, a["id"])
            for model_id, name in ACCOUNTS.models(a):
                if self.check(user, a["id"], model_id)[0]:
                    left = r["daily"] - today["total"] if r["daily"] else None
                    out.append({"provider": provider_name(a["id"]), "model": model_id, "label": f"{BRANDS[a['brand']]['label']}: {a['name']} · {name}",
                                "left": left})
        return out


ACCOUNTS: AiAccounts | None = None  # set by main
ALLOWANCES: Allowances | None = None  # set by main
# Set for a turn in a chat that keeps its own AI (a helper's subchat): {"provider", "model", "label", "agent"?}.
# The agent's own model doesn't take over then.
chat_account: contextvars.ContextVar[dict | None] = contextvars.ContextVar("chat_account", default=None)
BRIDGE_URL = ""  # http://127.0.0.1:<port>/internal/cli_bridge, set by main
# Set by main: shows what a program does with its own tools. ("step", text) for the activity log, ("image", {media_type,
# data}) for a screenshot it took, ("file", path) for a file it made or changed. Runs in the turn's own context.
ON_STEP: Callable[[str, Any], Awaitable[None]] | None = None
MIRROR = None  # linked_mirror.LinkedMirror, set by main: told which conversations Shared Canvas is waiting on itself


# -- one run of a program, which may span several of the agent's steps ------------------------------------

@dataclass
class _Call:
    id: str
    name: str
    arguments: dict
    answer: asyncio.Future


@dataclass
class CliRun:
    account: dict
    key: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    events: asyncio.Queue = field(default_factory=asyncio.Queue)
    waiting: dict[str, _Call] = field(default_factory=dict)
    proc: asyncio.subprocess.Process | None = None
    folder: Path | None = None
    tool_names: set[str] = field(default_factory=set)
    reader: asyncio.Task | None = None
    last: float = field(default_factory=time.monotonic)
    text: list[str] = field(default_factory=list)
    antigravity_stream: bool = False  # Antigravity reads and writes one JSON event per line
    link: dict | None = None  # carrying on a Claude Code or Codex conversation itself: {"source", "id", "cwd", "path"}
    written: list[str] = field(default_factory=list)  # files its own tools made or changed, shown in the chat at the end

    def stop(self) -> None:
        if self.proc and self.proc.returncode is None:
            try:
                if WINDOWS:  # the program may have started helpers (the bridge); end them all
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True, timeout=10,
                                   creationflags=NO_WINDOW)
                else:
                    self.proc.kill()
            except (OSError, subprocess.SubprocessError):
                pass
        for call in self.waiting.values():
            if not call.answer.done():
                call.answer.set_result({"content": [{"type": "text", "text": "Stopped."}], "isError": True})
        if self.reader:
            self.reader.cancel()
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)
            self.folder = None
        _RUNS.pop(self.key, None)
        for call_id in list(self.waiting):
            _BY_CALL.pop(call_id, None)


_RUNS: dict[str, CliRun] = {}
_BY_CALL: dict[str, CliRun] = {}


def valid_key(key: str) -> bool:
    return bool(key) and key in _RUNS


async def bridge_call(key: str, name: str, arguments: dict) -> dict:
    """A tool call from a program, through its MCP bridge. Waits for the agent to run it, and returns the MCP result."""
    run = _RUNS.get(key)
    if not run:
        return {"content": [{"type": "text", "text": "This run has ended."}], "isError": True}
    name = str(name or "")
    if name not in run.tool_names:
        return {"content": [{"type": "text", "text": f"There's no tool called {name} on this step."}], "isError": True}
    call = _Call("cli_" + uuid.uuid4().hex[:16], name, arguments if isinstance(arguments, dict) else {},
                 asyncio.get_running_loop().create_future())
    run.waiting[call.id] = call
    _BY_CALL[call.id] = run
    await run.events.put(("call", call))
    try:
        return await call.answer
    finally:
        run.waiting.pop(call.id, None)
        _BY_CALL.pop(call.id, None)


def _sweep() -> None:
    now = time.monotonic()
    for run in list(_RUNS.values()):
        if now - run.last > LEFT_WAITING:
            run.stop()


# -- what the program is told ---------------------------------------------------------------------

def render(messages: list[dict]) -> tuple[str, str]:
    """The system text, and the conversation as one message (each program starts fresh, so it reads it all)."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system" and m.get("content"))
    convo = [m for m in messages if m["role"] != "system"]
    if len(convo) == 1 and convo[0]["role"] == "user":
        return system, convo[0]["content"]
    parts = []
    for m in convo:
        if m["role"] == "user":
            parts.append(f"[User]\n{m.get('content', '')}" + ("\n[a picture was attached; it can't be shown here]" if m.get("images") else ""))
        elif m["role"] == "assistant":
            text = m.get("content") or ""
            calls = "".join(f"\n[called {c.name} {json.dumps(c.arguments, ensure_ascii=False)[:2000]}]" for c in m.get("tool_calls") or [])
            parts.append(f"[You]\n{text}{calls}".rstrip())
        elif m["role"] == "tool":
            parts.append(f"[Result of {m.get('name', 'tool')}]\n{str(m.get('content', ''))[:20000]}")
    last = convo[-1]["role"] if convo else "user"
    ask = ("Carry on from the last tool result." if last == "tool" else "Reply to the last [User] message.")
    return system, "The conversation so far:\n\n" + "\n\n".join(parts) + f"\n\n{ask} Use the Shared Canvas tools when the task needs them."


GUIDE = ("You are the AI inside Shared Canvas, a person's own app on their laptop. Their tools are the MCP tools "
         "from the `canvas` server; use those and nothing else. Follow the instructions below.\n\n")


LINK_BRANDS = {"claude": "claude", "codex": "chatgpt"}  # whose conversations each program can carry on


def _link_file(run: CliRun) -> None:
    """Puts the linked conversation's file where this account's program looks for it: the same file (a hard link, not a
    copy), so what's added lands in the original and the app it came from shows it."""
    link = run.link
    src = Path(link["path"])
    home = ACCOUNTS.home(run.account)
    if link["source"] == "claude":
        dst = home / "projects" / src.parent.name / src.name
    else:  # the same place under sessions/ (YYYY/MM/DD/rollout-....jsonl)
        parts = src.parts
        after = parts[len(parts) - 1 - parts[::-1].index("sessions") + 1:] if "sessions" in parts else (src.name,)
        dst = home / "sessions" / Path(*after)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if dst.exists() and not os.path.samefile(src, dst):
            dst.unlink()
        if not dst.exists():
            os.link(src, dst)
    except OSError as e:
        raise ProviderError(f"couldn't link to that conversation: {e}") from e


LINKED_GATE = Path(__file__).with_name("linked_tool_gate.py")
LINKED_NOTE = """You're being reached through Shared Canvas, the host's own app on this laptop: they're carrying on this
conversation from there and see your replies, steps, thinking, screenshots and the files you make. Work as you normally
would here, in this project. Some actions may need their OK first (an Allow / Deny card in Shared Canvas); if one is
refused, don't retry it, say what you needed. The `canvas` tools are Shared Canvas's own, if they help."""


def persona_of(system: str) -> str:
    """Only who the host's agent is (its name and manner), not Shared Canvas's whole guide, which is for its own tools."""
    found = re.search(r"(?ms)^(You are .{0,1200}?)(?:\n\n|$)", system or "")
    return f"\n\nIn Shared Canvas they talk to you as their agent: {found.group(1).strip()}" if found else ""


def _command(run: CliRun, model: str, system: str, tools: list[dict]) -> tuple[list[str], dict]:
    brand, folder = run.account["brand"], run.folder
    base = program(brand)
    env = ACCOUNTS.env(run.account)
    env["CW_CLI_BRIDGE_KEY"] = run.key
    bridge = [sys.executable, str(BRIDGE_SCRIPT), str(folder / "tools.json"), BRIDGE_URL]
    (folder / "system.md").write_text(GUIDE + system, "utf-8")
    if brand == "claude" and run.link:
        # Carrying on a Claude Code conversation itself (see _link_file): it works as in its own app, in the conversation's
        # project folder, with its own tools, prompt, skills and settings. What isn't looking or editing the project asks
        # the host first (linked_tool_gate.py). Shared Canvas's own tools come along too.
        hook = f'"{sys.executable}" "{LINKED_GATE}"'
        (folder / "linked.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "*", "hooks": [{"type": "command", "command": hook, "timeout": 210}]}]}}), "utf-8")
        env.update(CW_CLI_BRIDGE_URL=BRIDGE_URL, CW_LINKED_PROJECT=str(run.link.get("cwd") or ""))
        cmd = [*base, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
               "--resume", run.link["id"], "--settings", str(folder / "linked.json"),
               "--append-system-prompt", LINKED_NOTE + persona_of(system)]
        if tools:
            (folder / "mcp.json").write_text(json.dumps({"mcpServers": {"canvas": {
                "type": "stdio", "command": bridge[0], "args": bridge[1:], "env": {"CW_CLI_BRIDGE_KEY": run.key}}}}), "utf-8")
            cmd += ["--mcp-config", str(folder / "mcp.json")]
        if model != "default":
            cmd += ["--model", model]
        env["MCP_TOOL_TIMEOUT"] = "3600000"
        return cmd, env
    if brand == "claude":
        cmd = [*base, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
               "--no-session-persistence", "--disable-slash-commands", "--system-prompt-file", str(folder / "system.md"),
               "--tools", "", "--strict-mcp-config"]
        if tools:
            (folder / "mcp.json").write_text(json.dumps({"mcpServers": {"canvas": {
                "type": "stdio", "command": bridge[0], "args": bridge[1:], "env": {"CW_CLI_BRIDGE_KEY": run.key}}}}), "utf-8")
            cmd += ["--mcp-config", str(folder / "mcp.json"), "--allowedTools", "mcp__canvas"]
        if model != "default":
            cmd += ["--model", model]
        env["MCP_TOOL_TIMEOUT"] = "3600000"
        return cmd, env
    if brand == "chatgpt":
        toml = lambda s: json.dumps(s)  # a TOML basic string is written like a JSON one  # noqa: E731
        settings = ["-c", 'approval_policy="never"', "-c", "features.shell_tool=false", "-c", "tools.web_search=false",
                    # its own picture maker would leave the picture in its folder: make_image with ChatGPT puts it in the chat
                    "-c", "features.image_generation=false"]
        if run.link:
            # Carrying on a Codex conversation itself, in its own folder, as Codex works there on its own: its shell and
            # file changes in that folder's sandbox (nothing outside it), and no stopping to ask, since nobody's at its prompt.
            cmd = [*base, "exec", "resume", "--json", "--skip-git-repo-check", "-c", 'sandbox_mode="workspace-write"',
                   "-c", 'approval_policy="never"', "-c", "features.image_generation=false"]
        else:
            cmd = [*base, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-C", str(folder), *settings]
        if tools:
            cmd += ["-c", f"mcp_servers.canvas.command={toml(bridge[0])}",
                    "-c", f"mcp_servers.canvas.args=[{', '.join(toml(a) for a in bridge[1:])}]",
                    "-c", f"mcp_servers.canvas.env={{CW_CLI_BRIDGE_KEY={toml(run.key)}}}",
                    "-c", "mcp_servers.canvas.tool_timeout_sec=3600",
                    "-c", 'mcp_servers.canvas.default_tools_approval_mode="approve"']
        if model != "default":
            cmd += ["-m", model]
        return [*cmd, *([run.link["id"]] if run.link else []), "-"], env
    if antigravity():
        return _antigravity_command(run, model, tools, bridge, env), env
    # Gemini reads the MCP server from this folder's own settings, and its system text from a file.
    settings = {"tools": {"core": ["__shared_canvas_tools_only__"]}}
    if tools:
        settings["mcpServers"] = {"canvas": {"command": bridge[0], "args": bridge[1:], "env": {"CW_CLI_BRIDGE_KEY": run.key},
                                             "trust": True, "timeout": 3600000}}
    (folder / ".gemini").mkdir(exist_ok=True)
    (folder / ".gemini" / "settings.json").write_text(json.dumps(settings), "utf-8")
    env["GEMINI_SYSTEM_MD"] = str(folder / "system.md")
    cmd = [*base, "-p", "Reply as the instructions above say.", "-o", "stream-json", "--approval-mode", "yolo"]
    if tools:
        cmd += ["--allowed-mcp-server-names", "canvas"]
    if model != "default":
        cmd += ["-m", model]
    return cmd, env


GATE_SCRIPT = Path(__file__).with_name("cli_tool_gate.py")


def _antigravity_home(run: CliRun, tools: list[dict], bridge: list[str], images: bool = False) -> Path:
    """A home folder for this one run: the canvas MCP server (with this run's key), and a hook that blocks every tool of
    Antigravity's own, so Gemini works only through Shared Canvas. The sign-in itself is Windows', so it still works."""
    home = run.folder / "home"
    (home / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
    servers = {"canvas": {"command": bridge[0], "args": bridge[1:], "env": {"CW_CLI_BRIDGE_KEY": run.key}}} if tools else {}
    (home / ".gemini" / "config" / "mcp_config.json").write_text(json.dumps({"mcpServers": servers}), "utf-8")
    gate = f'"{sys.executable}" "{GATE_SCRIPT}"'
    (run.folder / ".agents").mkdir(exist_ok=True)
    (run.folder / ".agents" / "hooks.json").write_text(json.dumps(
        {"shared-canvas-only": {"PreToolUse": [{"matcher": "*", "hooks": [{"command": gate, "timeout": 10}]}]}}), "utf-8")
    return home


def _antigravity_command(run: CliRun, model: str, tools: list[dict], bridge: list[str], env: dict) -> list[str]:
    home = _antigravity_home(run, tools, bridge)
    env.update(USERPROFILE=str(home), HOME=str(home), ANTIGRAVITY_GEMINI_DIR=str(home / ".gemini"))
    run.antigravity_stream = True
    cmd = [str(antigravity()), "--input-format", "stream-json", "--output-format", "stream-json",
           "--dangerously-skip-permissions", "--disable-slash-commands"]
    if model != "default":
        catalogue = ACCOUNTS._monitor(run.account).snapshot.get("models", {})
        model_id = next((mid for mid, label in catalogue.items() if label == model), model)
        cmd += ["--model", model_id]
    return cmd


def _events_antigravity(event: dict) -> list[tuple[str, Any]]:
    kind = event.get("event")
    if kind == "step_update":
        step = event.get("step_update") or {}
        if step.get("step_type") == "agent_response" and step.get("text_delta"):
            return [("text", str(step["text_delta"]))]
        if step.get("step_type") in ("agent_thinking", "thinking") and step.get("text_delta"):
            return [("thinking", str(step["text_delta"]))]
    elif kind == "result":
        result = event.get("result") or {}
        if result.get("status") != "SUCCESS":
            return [("error", str(result.get("error") or "Gemini stopped"))]
        return [("done", str(result.get("response") or ""))]
    return []


# -- reading what the program says ----------------------------------------------------------------

SIGNED_OUT = re.compile(r"not logged in|please run /login|invalid api key|401 unauthorized|missing bearer|login required|"
                        r"authentication (?:required|failed)|must sign in|oauth.*expired", re.I)


async def _keep_words(text: list[str]) -> None:
    """The program said something, then went on to use a tool: what it said stays in the chat as its own message
    (the reply stream's reset keeps it), instead of piling up in one bubble that's replaced at the end."""
    stream = reply_stream.get()
    if stream is not None and getattr(stream, "on_keep", None):
        await stream.reset()
        text.clear()


def step_label(name: str, args: dict) -> str:
    """One line for the activity log: what the AI program is doing with its own tools."""
    pick = lambda *keys: next((str(args[k]) for k in keys if args.get(k)), "")  # noqa: E731
    if name == "Bash":
        return f"Ran: {pick('command')[:300]}"
    if name in ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit"):
        return f"{ {'Read': 'Read', 'Write': 'Wrote'}.get(name, 'Edited') } {pick('file_path', 'notebook_path')}"
    if name in ("Grep", "Glob"):
        return f"Searched for {pick('pattern')[:120]}"
    if name in ("WebSearch", "WebFetch"):
        return f"{'Searched the web' if name == 'WebSearch' else 'Read a page'}: {pick('query', 'url')[:200]}"
    if name in ("Task", "Agent"):
        return f"Started a helper: {pick('description', 'prompt')[:160]}"
    if name.startswith("mcp__"):
        server, _, tool = name[5:].partition("__")
        return f"Used {server}: {tool}"
    return f"Used {name}"


def _events_claude(event: dict) -> list[tuple[str, Any]]:
    kind = event.get("type")
    if kind == "stream_event":
        inner = event.get("event") or {}
        delta = inner.get("delta") or {}
        if inner.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
            return [("text", delta.get("text", ""))]
        if inner.get("type") == "content_block_delta" and delta.get("type") == "thinking_delta":
            return [("thinking", delta.get("thinking", ""))]
    elif kind == "assistant":  # its own tool steps (in a linked conversation), shown as they happen
        out = []
        for block in (event.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use" and not str(block.get("name", "")).startswith("mcp__canvas__"):
                args = block.get("input") or {}
                out.append(("step", step_label(str(block.get("name")), args)))
                if block.get("name") in ("Write", "NotebookEdit", "Edit", "MultiEdit") and (args.get("file_path") or args.get("notebook_path")):
                    out.append(("wrote", str(args.get("file_path") or args.get("notebook_path"))))
        return out
    elif kind == "user":  # what its tools gave back: pictures (screenshots) are shown in the chat
        out = []
        for block in (event.get("message") or {}).get("content") or []:
            inner = block.get("content") if isinstance(block, dict) and block.get("type") == "tool_result" else None
            for part in inner if isinstance(inner, list) else []:
                if not isinstance(part, dict):
                    continue
                source = part.get("source") or {}
                if part.get("type") == "image" and source.get("type") == "base64" and source.get("data"):
                    out.append(("image", {"media_type": source.get("media_type") or "image/png", "data": source["data"]}))
        return out
    elif kind == "rate_limit_event":
        return [("usage", claude_usage(event.get("rate_limit_info") or {}))]
    elif kind == "result":
        if event.get("is_error") or event.get("subtype") not in (None, "success"):
            return [("error", str(event.get("result") or event.get("subtype") or "Claude stopped"))]
        return [("done", str(event.get("result") or ""))]
    return []


def _events_codex(event: dict) -> list[tuple[str, Any]]:
    kind = event.get("type")
    item = event.get("item") or {}
    if kind == "item.completed" and item.get("type") == "agent_message":
        return [("text", (item.get("text") or "") + "\n\n")]
    if kind == "item.completed" and item.get("type") == "reasoning":
        return [("thinking", item.get("text") or "")]
    if kind == "item.started" and item.get("type") == "command_execution":
        return [("step", f"Ran: {str(item.get('command') or '')[:300]}")]
    if kind == "item.completed" and item.get("type") == "file_change":
        changes = [c for c in item.get("changes") or [] if isinstance(c, dict) and c.get("path")]
        return [("step", "Changed " + ", ".join(Path(c["path"]).name for c in changes[:6]))] + \
            [("wrote", c["path"]) for c in changes if c.get("kind") in ("add", "update")]
    if kind == "item.started" and item.get("type") == "web_search":
        return [("step", f"Searched the web: {str(item.get('query') or '')[:200]}")]
    if kind == "item.started" and item.get("type") == "mcp_tool_call" and item.get("server") != "canvas":
        return [("step", f"Used {item.get('server')}: {item.get('tool')}")]
    if kind == "turn.completed":
        return [("done", None)]
    if kind == "turn.failed":
        return [("error", str((event.get("error") or {}).get("message") or "ChatGPT stopped"))]
    if kind == "error" and not str(event.get("message", "")).startswith("Reconnecting"):
        return [("error", str(event.get("message") or "ChatGPT stopped"))]
    return []


def _events_gemini(event: dict) -> list[tuple[str, Any]]:
    kind = event.get("type")
    if kind == "message" and event.get("role") == "assistant":
        return [("text", str(event.get("content") or ""))]
    if kind == "result":
        if event.get("status") not in (None, "success"):
            return [("error", str((event.get("error") or {}).get("message") or "Gemini stopped"))]
        return [("done", None)]
    if kind == "error":
        return [("error", str(event.get("message") or "Gemini stopped"))]
    return []


PARSERS = {"claude": _events_claude, "chatgpt": _events_codex, "gemini": _events_gemini}


async def _read(run: CliRun) -> None:
    parse = _events_antigravity if run.antigravity_stream else PARSERS[run.account["brand"]]
    proc = run.proc
    noise: list[str] = []

    async def errors() -> None:
        async for line in proc.stderr:
            text = line.decode("utf-8", "replace").strip()
            if text and len(noise) < 40:
                noise.append(text[:300])

    err_task = asyncio.create_task(errors())
    finished = False
    try:
        async for line in proc.stdout:
            run.last = time.monotonic()
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            for kind, value in parse(event):
                if kind == "usage":
                    if ACCOUNTS:
                        ACCOUNTS.note_usage(run.account["id"], value)
                    continue
                await run.events.put((kind, value))
                finished = finished or kind in ("done", "error")
        await proc.wait()
        await asyncio.wait_for(err_task, 2)
    except asyncio.TimeoutError:
        pass
    finally:
        err_task.cancel()
    if not finished:
        said = " ".join(noise[-4:]) or f"it stopped (code {proc.returncode})"
        await run.events.put(("error", said))


# -- the provider ----------------------------------------------------------------------------------

class CliProvider(BaseModelProvider):
    kind = "cloud"

    def __init__(self, name: str, cfg: dict) -> None:
        super().__init__(name, cfg)
        self.max_time = float(cfg.get("max_time", 3600))
        self.timeout = float(cfg.get("timeout", IDLE_LIMIT))

    @staticmethod
    def for_actor(actor: str | None) -> bool:
        """Your subscriptions are yours: only the host (at the laptop, or on their phone) is answered by them."""
        from ..chats import PHONE_HOST
        return actor in (None, PHONE_HOST)

    def allowed_for(self, actor: str | None, model: str) -> bool:
        """The host always; one of their users when the host gave them this account (and model) and credits are left."""
        if self.for_actor(actor):
            return True
        return bool(ALLOWANCES and actor and ALLOWANCES.check(actor, self.cfg.get("account", ""), model or "default")[0])

    @property
    def account(self) -> dict | None:
        return ACCOUNTS.get(self.cfg.get("account", "")) if ACCOUNTS else None

    def available(self) -> tuple[bool, str]:
        account = self.account
        if not account:
            return False, "this account was removed"
        if not program(account["brand"]):
            return False, f"{BRANDS[account['brand']]['label']}'s program isn't installed"
        if ACCOUNTS.cached_signed_in(account["id"]) is False:
            return False, "not signed in: press Sign in under Settings → AI accounts"
        return True, ""

    async def chat_completion(self, messages, tools=None, on_progress=None) -> Completion:
        account = self.account
        if not account:
            raise ProviderError("this account was removed")
        actor = request_actor.get()
        user = None if self.for_actor(actor) else actor
        if user:  # one of the host's users, on the host's plan: only what the host allows, and it's counted
            ok, why = ALLOWANCES.check(user, account["id"], self.model or "default") if ALLOWANCES else (False, "not allowed")
            if not ok:
                raise ProviderError(why)
        _sweep()
        tools = tools or []
        results = []
        for m in reversed(messages):
            if m["role"] != "tool":
                break
            results.append(m)
        run = _BY_CALL.get(results[0]["tool_call_id"]) if results else None
        if run:
            for m in results:  # each waiting call gets its answer, and the program carries on
                call = run.waiting.get(m["tool_call_id"])
                if call and not call.answer.done():
                    content = [{"type": "text", "text": str(m.get("content") or "")}]
                    content += [{"type": "image", "data": i["data"], "mimeType": i["media_type"]} for i in m.get("images") or []]
                    call.answer.set_result({"content": content, "isError": False})
            run.tool_names = {t["name"] for t in tools} or run.tool_names
        else:
            link = (chat_account.get() or {}).get("link") if self.for_actor(actor) else None
            if link and link.get("source") == "claude" and account["brand"] == "claude":
                done = await self._through_the_app(link, messages)
                if done is not None:
                    return done
            from .context_usage import begin_context  # Context shows what this account's AI was given, like any model
            await begin_context(messages, tools, f"{account['name']} · {self.model or 'default'}", None, False)
            run = await self._start(account, messages, tools)
            if user:  # what they asked counts once, at the start of the run
                last = next((m for m in reversed(messages) if m["role"] == "user"), {})
                ALLOWANCES.charge(user, account["id"], self.model or "default", len(str(last.get("content") or "")) // 4 + 1)
        try:
            result = await self._until_turn(run)
        except BaseException:
            run.stop()
            raise
        if user:  # and what the AI wrote back, tool calls included
            written = len(result.content or "") + sum(len(json.dumps(c.arguments)) for c in result.tool_calls or [])
            ALLOWANCES.charge(user, account["id"], self.model or "default", written // 4 + 1)
        return result

    async def _through_the_app(self, link: dict, messages: list[dict]) -> Completion | None:
        """The Claude app is showing this conversation: your message goes into the app itself (its own box and Send), so
        you see it there as it happens, and the reply is read from the conversation's file as it's written. None when the
        app isn't showing it: then Shared Canvas carries the conversation on itself, as before."""
        from .. import claude_app, outside_chats
        title = await asyncio.to_thread(outside_chats.claude_title, link["path"])
        prompt = next((str(m.get("content") or "") for m in reversed(messages) if m["role"] == "user"), "")
        if not prompt or not title:
            return None
        path = link["path"]
        offset = outside_chats.size(path)
        if MIRROR:
            MIRROR.answering.add(path)
        try:
            if not await asyncio.to_thread(claude_app.send, title, prompt):
                return None
            text: list[str] = []
            thinking: list[str] = []
            last = time.monotonic()
            seen_prompt = False
            ending: float | None = None  # when its last piece came: the app writes a reply in pieces (thinking, then text)
            while time.monotonic() - last < self.timeout:
                await asyncio.sleep(0.25)
                entries, offset = await asyncio.to_thread(outside_chats.new_entries, path, offset)
                for entry in entries:
                    last = time.monotonic()
                    kind = entry.get("type")
                    if entry.get("isSidechain"):
                        continue
                    if kind == "user" and (said := outside_chats.claude_said(entry)) and said[1].strip():
                        seen_prompt, ending = True, None
                        continue
                    if kind == "system" and ending:  # the app noting the turn is over: nothing more is coming
                        ending = 0.0
                        continue
                    if kind != "assistant" or not seen_prompt:
                        continue
                    for block in (entry.get("message") or {}).get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                            text.append(block["text"].strip())
                            await stream_text(block["text"] + "\n\n", bulk=True)  # read back whole from the file
                        elif isinstance(block, dict) and block.get("type") == "thinking" and block.get("thinking"):
                            thinking.append(block["thinking"].strip())
                            await count_tokens(block["thinking"], bulk=True, kind="thinking")
                        elif isinstance(block, dict) and block.get("type") == "tool_use" and ON_STEP:
                            if text:
                                await _keep_words(text)
                            await ON_STEP("step", f"Claude app: {step_label(str(block.get('name')), block.get('input') or {})}")
                    # Its thinking is saved as a piece of its own marked as the end, a moment before the words: so the
                    # reply is over only when the app says so, or nothing more has come for a little while after it.
                    stop = (entry.get("message") or {}).get("stop_reason")
                    ending = time.monotonic() if stop == "end_turn" else None if stop == "tool_use" else ending
                if ending is not None and (ending == 0.0 or time.monotonic() - ending > 1.5):
                    return Completion(content="\n\n".join(text).strip(), provider=self.name, model=self.model,
                                      thinking="\n\n".join(thinking).strip())
            raise ProviderError("The Claude app stopped answering (nothing new in its conversation for a while)")
        finally:
            if MIRROR:  # what was read here is already in the chat: the mirror carries on after it, never repeating it
                MIRROR.done_answering(path, offset)

    async def _start(self, account: dict, messages: list[dict], tools: list[dict]) -> CliRun:
        status = await ACCOUNTS.status(account["id"])
        if not status["installed"]:
            raise ProviderError(f"{BRANDS[account['brand']]['label']}'s program isn't installed")
        if not status["signed_in"]:
            raise ProviderError(status.get("problem") or f"{account['name']} isn't signed in. Press Sign in under Settings → AI accounts.")
        run = CliRun(account=account, tool_names={t["name"] for t in tools})
        run.folder = Path(tempfile.mkdtemp(prefix="sc-ai-run-"))
        (run.folder / "tools.json").write_text(json.dumps(tools, ensure_ascii=False), "utf-8")
        system, prompt = render(messages)
        link = (chat_account.get() or {}).get("link")
        if link and LINK_BRANDS.get(link.get("source")) == account["brand"] and Path(link.get("path", "")).exists():
            run.link = link
            _link_file(run)
            # That conversation already holds everything said before: it only needs the newest message.
            prompt = next((str(m.get("content") or "") for m in reversed(messages) if m["role"] == "user"), prompt)
        cmd, env = _command(run, self.model or "default", system, tools)
        workdir = run.link["cwd"] if run.link and Path(run.link.get("cwd") or "").is_dir() else str(run.folder)
        if run.link and account["brand"] == "chatgpt":
            prompt = LINKED_NOTE + persona_of(system) + "\n\n---\n\n" + prompt  # it works as Codex itself, not with the canvas guide
        elif account["brand"] == "chatgpt" or run.antigravity_stream:
            prompt = GUIDE + system + "\n\n---\n\n" + prompt  # Codex and Antigravity have no separate place for these
        if run.antigravity_stream:
            prompt = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
        _RUNS[run.key] = run
        try:
            run.proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=workdir, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, limit=16 * 1024 * 1024, creationflags=NO_WINDOW)
        except OSError as e:
            run.stop()
            raise ProviderError(f"couldn't start {BRANDS[account['brand']]['label']}: {e}") from e
        run.reader = asyncio.create_task(_read(run))
        try:
            run.proc.stdin.write(prompt.encode("utf-8"))
            await run.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the reader reports the CLI's actual startup or authentication error
        except BaseException:
            run.stop()
            raise
        finally:
            run.proc.stdin.close()
        return run

    async def _until_turn(self, run: CliRun) -> Completion:
        """Waits for the program's next tool call(s) or its finished reply."""
        text: list[str] = []
        thinking: list[str] = []
        label = BRANDS[run.account["brand"]]["label"]
        while True:
            try:
                kind, value = await asyncio.wait_for(run.events.get(), self.timeout)
            except asyncio.TimeoutError:
                raise ProviderError(f"{label} said nothing for {self.timeout:.0f}s")
            run.last = time.monotonic()
            # Claude Code streams its words as they're written; Codex and Antigravity hand over finished paragraphs
            whole = run.account["brand"] != "claude"
            if kind == "text":
                text.append(value)
                await stream_text(value, bulk=whole)
            elif kind == "thinking":
                thinking.append(value)
                await count_tokens(value, bulk=whole, kind="thinking")
            elif kind in ("step", "image"):
                if kind == "step" and text:
                    await _keep_words(text)
                if ON_STEP:
                    await ON_STEP(kind, f"{label}: {value}" if kind == "step" else value)
            elif kind == "wrote":
                if value not in run.written:
                    run.written.append(value)
            elif kind == "call":
                calls = [value]
                await asyncio.sleep(0.15)  # calls made together arrive together
                while not run.events.empty():
                    more = run.events.get_nowait()
                    if more[0] == "call":
                        calls.append(more[1])
                    else:
                        run.events.put_nowait(more)  # keep it for the next step
                        break
                for c in calls:
                    await count_tokens(json.dumps(c.arguments), bulk=True)
                return Completion(content="".join(text).strip(), provider=self.name, model=self.model,
                                  tool_calls=[ToolCall(id=c.id, name=c.name, arguments=c.arguments) for c in calls],
                                  thinking="".join(thinking).strip())
            elif kind == "done":
                final = "".join(text).strip() or (value or "").strip()
                if ON_STEP:
                    for path in run.written[:20]:
                        await ON_STEP("file", path)
                run.stop()
                return Completion(content=final, provider=self.name, model=self.model, thinking="".join(thinking).strip())
            elif kind == "error":
                message = str(value)
                if GEMINI_REFUSED.search(message):
                    raise ProviderError(GEMINI_BLOCKED)
                if run.account["brand"] == "gemini" and re.search(r"quota reached|RESOURCE_EXHAUSTED", message, re.I):
                    ACCOUNTS.note_out_of_quota(run.account["id"], message, self.model)
                if SIGNED_OUT.search(message):
                    ACCOUNTS._status.pop(run.account["id"], None)
                    if run.antigravity_stream:
                        ACCOUNTS._monitor(run.account).checked = float("-inf")
                    message = f"{run.account['name']} isn't signed in any more. Press Sign in under Settings → AI accounts."
                raise ProviderError(f"{label}: {message[:300]}")

    async def stream_chat(self, messages) -> AsyncIterator[str]:
        result = await self.chat_completion(messages, [])
        yield result.content


# -- pictures from your Gemini plan, through Antigravity's image maker -----------------------------

async def gemini_image(prompt: str, timeout: float = 420) -> tuple[bytes, str]:
    """One picture from Antigravity's generate_image tool (Gemini's image model), on your Google sign-in. Its own tools
    stay blocked except that one. The picture lands somewhere under the run's home folder; the newest one is it."""
    account = next((a for a in (ACCOUNTS.items if ACCOUNTS else []) if a["brand"] == "gemini"), None)
    if not account or not antigravity():
        raise RuntimeError("Add a Gemini account under Settings → AI accounts first.")
    run = CliRun(account=account)
    run.folder = Path(tempfile.mkdtemp(prefix="sc-ai-image-"))
    try:
        home = _antigravity_home(run, [], [])
        env = ACCOUNTS.env(account)
        env.update(USERPROFILE=str(home), HOME=str(home), ANTIGRAVITY_GEMINI_DIR=str(home / ".gemini"), CW_ALLOW_IMAGES="1")
        ask = ("Make exactly one image with your generate_image tool, then reply with one short sentence. Don't ask questions "
               f"first. The image: {prompt}")
        proc = await asyncio.create_subprocess_exec(str(antigravity()), "-p", ask, "--output-format", "stream-json",
                                                    "--dangerously-skip-permissions", cwd=str(run.folder), env=env,
                                                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE, limit=16 * 1024 * 1024, creationflags=NO_WINDOW)
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
        failed = ""
        for line in out.decode("utf-8", "replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("event") == "result" and (event.get("result") or {}).get("status") != "SUCCESS":
                failed = str(event["result"].get("error") or "it stopped")
        made = sorted((p for p in run.folder.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES and "builtin" not in p.parts),
                      key=lambda p: p.stat().st_mtime)
        if made:
            return made[-1].read_bytes(), made[-1].suffix.lower()
        if failed and re.search(r"quota reached|RESOURCE_EXHAUSTED", failed, re.I):
            ACCOUNTS.note_out_of_quota(account["id"], failed, "image generation")
        raise RuntimeError("Gemini couldn't make the picture: " + (failed or (err or b"").decode("utf-8", "replace")[-200:] or "no picture came back"))
    except asyncio.TimeoutError as e:
        raise RuntimeError("Gemini took too long to make the picture.") from e
    finally:
        shutil.rmtree(run.folder, ignore_errors=True)


# -- pictures from your ChatGPT plan ---------------------------------------------------------------

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


def chatgpt_accounts() -> list[dict]:
    """Your ChatGPT accounts, signed-in ones first."""
    found = [a for a in (ACCOUNTS.items if ACCOUNTS else []) if a["brand"] == "chatgpt"]
    return sorted(found, key=lambda a: ACCOUNTS.cached_signed_in(a["id"]) is False)


async def chatgpt_image(prompt: str, timeout: float = 420) -> tuple[bytes, str]:
    """One picture made by ChatGPT's own image maker, through Codex signed in to your plan. Returns (bytes, suffix).
    Codex saves what it makes under its home's generated_images folder; the newest new file there is the picture."""
    accounts = chatgpt_accounts()
    if not accounts or not program("chatgpt"):
        raise RuntimeError("Add a ChatGPT account under Settings → AI accounts first.")
    problems = []
    for account in accounts:
        gen = ACCOUNTS.home(account) / "generated_images"
        before = {p for p in gen.rglob("*") if p.is_file()} if gen.exists() else set()
        folder = Path(tempfile.mkdtemp(prefix="sc-ai-image-"))
        cmd = [*program("chatgpt"), "exec", "--json", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-C", str(folder),
               "-c", 'approval_policy="never"', "-c", "features.shell_tool=false", "-c", "tools.web_search=false",
               "-c", "features.image_generation=true", "-"]
        ask = ("Make exactly one image with your image generation tool, then reply with one short sentence. Don't ask questions "
               f"first. The image: {prompt}")
        failed = ""
        try:
            proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(folder), env=ACCOUNTS.env(account), stdin=asyncio.subprocess.PIPE,
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                                                        limit=64 * 1024 * 1024, creationflags=NO_WINDOW)
            out, _ = await asyncio.wait_for(proc.communicate(ask.encode("utf-8")), timeout)
            inline = None
            for line in out.decode("utf-8", "replace").splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                item = event.get("item") if isinstance(event.get("item"), dict) else {}
                if event.get("type") == "turn.failed":
                    failed = str((event.get("error") or {}).get("message") or "it stopped")
                elif isinstance(item.get("result"), str) and len(item["result"]) > 1000 and "image" in str(item.get("type", "")):
                    inline = item["result"]  # the picture itself, as base64, if this version sends it
            made = sorted((p for p in gen.rglob("*") if p.is_file() and p not in before and p.suffix.lower() in IMAGE_SUFFIXES),
                          key=lambda p: p.stat().st_mtime) if gen.exists() else []
            if made:
                return made[-1].read_bytes(), made[-1].suffix.lower()
            if inline:
                import base64
                return base64.b64decode(inline), ".png"
            problems.append(f"{account['name']}: {failed or 'no picture came back'}")
        except (OSError, asyncio.TimeoutError, ValueError) as e:
            problems.append(f"{account['name']}: {type(e).__name__}")
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    raise RuntimeError("ChatGPT couldn't make the picture. " + "; ".join(problems)[:400])

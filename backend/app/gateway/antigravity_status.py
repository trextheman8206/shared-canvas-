"""Read Antigravity's model catalogue and its documented status-line payload without sending a chat."""
from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path


QUOTA_NAMES = {
    "gemini-5h": "Gemini 5-hour",
    "gemini-weekly": "Gemini weekly",
    "gemini-argon-wtu-weekly": "Argon WTU weekly",
    "3p-5h": "Third-party 5-hour",
    "3p-weekly": "Third-party weekly",
}


def parse_models(output: str) -> dict[str, str]:
    """agy models emits one model ID and display name per tab-separated row."""
    models = {}
    for line in output.splitlines():
        model_id, sep, name = line.strip().partition("\t")
        if sep and re.fullmatch(r"[\w./:+-]+", model_id) and name.strip():
            models[model_id] = name.strip()
    return models


def _reset(bucket: dict, now: int) -> int | None:
    stamp = bucket.get("reset_time")
    if isinstance(stamp, str):
        with contextlib.suppress(ValueError, OverflowError, OSError):
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return int(parsed.timestamp())
    delay = bucket.get("reset_in_seconds")
    if type(delay) in (int, float) and math.isfinite(delay) and delay >= 0:
        return now + int(delay)
    return None


def usage_from_report(report: dict, now: int) -> dict:
    buckets = report.get("quota") or {}
    windows, notes = [], []
    for key in dict.fromkeys([*QUOTA_NAMES, *buckets]):
        bucket = buckets.get(key)
        if not isinstance(bucket, dict):
            continue
        name = QUOTA_NAMES.get(key, key.replace("-", " ").capitalize())
        if bucket.get("disabled"):
            notes.append(f"{name} limit is disabled.")
            continue
        fraction = bucket.get("remaining_fraction")
        if type(fraction) in (float, int) and 0 <= fraction <= 1:
            used = round((1 - fraction) * 100, 1)
            if 0 < fraction < 1:
                used = max(0.1, min(99.9, used))
            windows.append({"id": key, "name": name, "used": used, "resets": _reset(bucket, now)})
        elif type(bucket.get("remaining_amount")) in (float, int):
            notes.append(f"{name} has {bucket['remaining_amount']:g} remaining.")
    if not windows and not notes:
        notes.append("Antigravity hasn't supplied quota figures. Press Refresh to check again.")
    return {"windows": windows, "checked": now, "plan": str(report.get("plan_tier") or ""),
            "note": " ".join(notes)}


def model_choices(snapshot: dict) -> list[list[str]]:
    # Display names are the saved model keys throughout Shared Canvas, including per-user allowances.
    now = time.time()
    full = {w["id"] for w in snapshot.get("usage", {}).get("windows", [])
            if w["used"] == 100 and (not w.get("resets") or w["resets"] > now)}
    choices = {}
    for model_id, name in snapshot.get("models", {}).items():
        label = name
        family = "3p" if model_id.startswith(("claude-", "gpt-")) else "gemini" if model_id.startswith("gemini-") else None
        if family and f"{family}-weekly" in full:
            label += " · weekly quota used up"
        elif family and f"{family}-5h" in full:
            label += " · 5-hour quota used up"
        choices.setdefault(name, label)
    return [[name, label] for name, label in choices.items()]


def onboarded_home(homes: list[Path]) -> Path | None:
    for home in homes:
        marker = home / ".gemini" / "antigravity-cli" / "cache" / "onboarding.json"
        try:
            if json.loads(marker.read_text("utf-8")).get("onboardingComplete") is True:
                return home
        except (OSError, ValueError, AttributeError):
            continue
    return None


def _write_report() -> None:
    # The CLI also passes workspace paths and conversation details. Keep only account and quota fields.
    value = json.load(sys.stdin)
    if value.get("email") or value.get("quota"):
        report = {k: value[k] for k in ("email", "plan_tier", "quota") if k in value}
        path = Path(os.environ["SC_AGY_REPORT"])
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(report), "utf-8")
        tmp.replace(path)
    print("Shared Canvas")


def windows_report(exe: Path, env: dict, home: Path) -> dict:
    """Start a hidden, idle CLI with session-only settings. Its status line supplies quota and identity."""
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    temporary = tempfile.TemporaryDirectory(prefix="sc-agy-quota-", ignore_cleanup_errors=True)
    with temporary as workspace:
        folder = Path(workspace)
        result = folder / "report.json"
        # cmd.exe handles quoted paths inconsistently when the first token of its command contains a space.
        (folder / "sc-usage.cmd").write_bytes(
            b'@echo off\r\nsetlocal DisableDelayedExpansion\r\n"%SC_AGY_PYTHON%" -I "%SC_AGY_READER%"\r\n')
        settings = folder / "session.json"
        settings.write_text(json.dumps({"trustedWorkspaces": [workspace],
                                        "statusLine": {"type": "command", "command": "sc-usage.cmd"}}), "utf-8")
        probe_env = {**env, "HOME": str(home), "USERPROFILE": str(home), "ANTIGRAVITY_GEMINI_DIR": str(home / ".gemini"),
                     "SC_AGY_REPORT": str(result), "SC_AGY_PYTHON": str(python), "SC_AGY_READER": str(Path(__file__).resolve())}
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        report = {}
        with subprocess.Popen([str(exe), "--settings", str(settings)], cwd=workspace, env=probe_env,
                              creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup) as proc:
            try:
                until = time.monotonic() + 10
                while proc.poll() is None and time.monotonic() < until:
                    try:
                        report = json.loads(result.read_text("utf-8"))
                        if report.get("quota") and report.get("email"):
                            break
                    except (OSError, ValueError):
                        pass
                    time.sleep(.15)
            finally:
                if proc.poll() is None:
                    # The status-line cmd and Python processes may still be writing when the CLI exits.
                    # End this probe's process tree before removing its private workspace.
                    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], timeout=5,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
                    if proc.poll() is None:
                        proc.kill()
        # Windows can hold the last file briefly after terminating the console processes.
        for pause in (0, .1, .25, .5, 1):
            time.sleep(pause)
            temporary.cleanup()
            if not folder.exists():
                break
        return report


def read_snapshot(exe: Path, env: dict, home: Path, homes: list[Path]) -> dict:
    try:
        listing = subprocess.run([str(exe), "models"], env=env, cwd=home, stdin=subprocess.DEVNULL,
                                 capture_output=True, timeout=18, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        models = parse_models(listing.stdout.decode("utf-8", "replace")) if listing.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired):
        models = {}
    if not models:
        issue = "Antigravity couldn't confirm access to any models. Check the connection or sign in again, then press Check."
        return {"models": {}, "who": "", "problem": issue, "usage": {"windows": [], "note": issue}}
    report = {}
    approved = onboarded_home(homes) if os.name == "nt" else None
    if approved:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            report = windows_report(exe, env, approved)
    usage = usage_from_report(report, int(time.time()))
    if os.name == "nt":
        if not approved:
            usage["note"] = "Finish Antigravity's welcome screens using Sign in, then press Refresh for quotas."
        usage["note"] = ("Gemini entries share the active Antigravity sign-in on this Windows account. " + usage["note"]).strip()
    if any(key.startswith("3p-") for key in report.get("quota") or {}):
        usage["note"] += " Third-party limits apply to Claude and GPT in Antigravity."
    return {"models": models, "who": str(report.get("email") or ""), "usage": usage}


class AccountMonitor:
    """Share concurrent Check, Refresh and model picker reads for a single Antigravity sign-in."""

    def __init__(self):
        self.snapshot: dict = {}
        self.checked = float("-inf")
        self.lock = asyncio.Lock()

    async def get(self, exe, env, home, homes, fresh=False):
        requested = time.monotonic()
        async with self.lock:
            ttl = 90 if self.snapshot.get("models") else 15
            if self.checked < requested and (fresh or requested - self.checked >= ttl):
                self.snapshot = await asyncio.to_thread(read_snapshot, exe, env, home, homes)
                self.checked = time.monotonic()
            return self.snapshot


if __name__ == "__main__":
    _write_report()

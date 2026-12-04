"""Putting your own datasets and AIs on Hugging Face, under your own account.

It only happens when you press the button, and a new upload is private unless you say otherwise. It uses a Hugging Face
key you paste in yourself, with write permission. Before anything leaves this computer, a dataset is checked for
what looks like a password, key or card number.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Callable

from .safety import SECRET_TEXT, SSN, has_card_number

REPO_NAME = re.compile(r"[A-Za-z0-9][\w.-]{0,95}")
KINDS = {"dataset": "dataset", "text": "model", "image": "model", "voice": "model", "video": "model"}


def default_api(token: str):
    from huggingface_hub import HfApi
    return HfApi(token=token)


def looks_private(text: str) -> str:
    if SECRET_TEXT.search(text):
        return "what looks like a password or secret key"
    if SSN.search(text):
        return "what looks like a government ID number"
    if has_card_number(text):
        return "what looks like a card number"
    return ""


def check_dataset(path: Path) -> list[str]:
    """Which rows look like they hold something private. The first few are enough for you to go and look."""
    found = []
    with path.open(encoding="utf-8") as lines:
        for number, line in enumerate(lines, 1):
            if what := looks_private(line):
                found.append(f"row {number} has {what}")
                if len(found) >= 3:
                    break
    return found


def card(title: str, about: str, is_dataset: bool) -> str:
    tags = "- shared-canvas" + ("" if is_dataset else "\n- gguf" if about.endswith(".gguf") else "")
    return f"---\ntags:\n{tags}\n---\n\n# {title}\n\n{'A dataset' if is_dataset else 'An AI'} made with Shared Canvas.\n"


def dataset_folder(source: Path, folder: Path, title: str) -> None:
    """A copy without paths from this computer: pictures and sound go in files/, and rows point there."""
    target_files = folder / "files"
    with source.open(encoding="utf-8") as rows, (folder / "data.jsonl").open("w", encoding="utf-8") as out:
        for line in rows:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            for key, value in row.items():
                holder = value[0] if isinstance(value, list) and value and isinstance(value[0], dict) else value
                if isinstance(holder, dict) and holder.get("path"):
                    media = Path(str(holder["path"]))
                    if media.is_file():
                        target_files.mkdir(exist_ok=True)
                        shutil.copyfile(media, target_files / media.name)
                        row[key] = f"files/{media.name}"
                    else:
                        row[key] = None
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    (folder / "README.md").write_text(card(title, "", True), "utf-8")


class Publisher:
    def __init__(self, make_api: Callable = default_api) -> None:
        self.make_api = make_api
        self.job: dict = {}
        self.task: asyncio.Task | None = None

    @staticmethod
    def token() -> str:
        return os.environ.get("HF_TOKEN", "")

    def start(self, kind: str, name: str, repo: str, private: bool, source: Path, checked: bool = False) -> dict:
        if self.task and not self.task.done():
            raise ValueError("Something's already uploading.")
        if kind not in KINDS:
            raise ValueError("Unknown kind of upload.")
        if not REPO_NAME.fullmatch(repo) or ".." in repo:
            raise ValueError("Use a name with letters, numbers, dots, dashes and underscores.")
        if not self.token():
            raise ValueError("Add your Hugging Face key first, under API keys on the laptop. It needs write permission.")
        if not source.exists():
            raise ValueError("That isn't here any more.")
        if kind == "dataset" and not checked and (found := check_dataset(source)):
            raise ValueError(f"Stopped before uploading: {'; '.join(found)}. Take it out, or tick that you've checked it.")
        self.job = {"state": "running", "name": name, "repo": repo, "private": private, "note": "Starting the upload", "url": ""}
        self.task = asyncio.create_task(self._run(kind, name, repo, private, source))
        return self.job

    async def _run(self, kind: str, name: str, repo: str, private: bool, source: Path) -> None:
        try:
            url = await asyncio.to_thread(self._upload, kind, name, repo, private, source)
            self.job.update(state="done", url=url, note=f"Uploaded{' privately' if private else ' for anyone to see'}.")
        except Exception as e:
            self.job.update(state="error", note=self.explain(e))

    @staticmethod
    def explain(e: Exception) -> str:
        words = str(e)
        token = os.environ.get("HF_TOKEN", "")
        if token:
            words = words.replace(token, "your key")
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status in (401, 403):
            return "Hugging Face said no. Check that your key is right and has write permission."
        return f"The upload stopped: {words[:240]}"

    def _upload(self, kind: str, name: str, repo: str, private: bool, source: Path) -> str:
        api = self.make_api(self.token())
        self.job["note"] = "Checking your Hugging Face account"
        owner = api.whoami()["name"]
        repo_id, repo_type = f"{owner}/{repo}", KINDS[kind]
        api.create_repo(repo_id=repo_id, repo_type=repo_type, private=private, exist_ok=True)
        self.job["note"] = "Uploading. A big one takes a while."
        message = "Uploaded from Shared Canvas"
        if kind == "dataset":
            with tempfile.TemporaryDirectory() as folder:
                dataset_folder(source, Path(folder), name)
                api.upload_folder(folder_path=folder, repo_id=repo_id, repo_type=repo_type, commit_message=message)
        elif source.is_dir():
            api.upload_folder(folder_path=str(source), repo_id=repo_id, repo_type=repo_type, commit_message=message)
        else:
            api.upload_file(path_or_fileobj=str(source), path_in_repo=source.name, repo_id=repo_id, repo_type=repo_type, commit_message=message)
            api.upload_file(path_or_fileobj=card(name, source.name, False).encode(), path_in_repo="README.md", repo_id=repo_id, repo_type=repo_type, commit_message=message)
        return f"https://huggingface.co/{'datasets/' if repo_type == 'dataset' else ''}{repo_id}"

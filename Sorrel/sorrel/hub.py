"""Private Hugging Face Hub storage: identity and privacy checks before any upload, scoped tokens, pinned releases.

Branches in your private repo:
  release : inference releases (safetensors weights, tokenizer, config, chat template, generation settings)
  train   : complete resumable checkpoints (optimizer, scheduler, RNG, data position, step)
  rsi     : improvement-experiment revisions (adapter or model + its learning policy)
Every release is pinned by its full 40-character commit hash.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path

FULL_SHA = re.compile(r"[0-9a-f]{40}")
PACKAGE_DIR = Path(__file__).resolve().parent


class HubError(RuntimeError):
    pass


def _api(token: str):
    from huggingface_hub import HfApi
    return HfApi(token=token)


def token_info(token: str) -> dict:
    """Who the token belongs to and what it may do. Never returns or logs the token itself.

    `permissions_by_entity` maps each entity a fine-grained token is scoped to (a repo id such as 'me/sorrel', or
    an account / org name) to the permissions granted on it. Use can_write_repo() to ask about one repo."""
    from huggingface_hub import HfApi
    who = HfApi().whoami(token=token)
    access = (who.get("auth") or {}).get("accessToken") or {}
    role = access.get("role", "unknown")
    fine = access.get("fineGrained") or {}
    by_entity: dict[str, set] = {}
    for s in fine.get("scoped") or []:
        name = (s.get("entity") or {}).get("name")
        if name:
            by_entity.setdefault(name, set()).update(s.get("permissions") or [])
    return {"user": who.get("name"), "role": role,
            "permissions": sorted({p for ps in by_entity.values() for p in ps}), "entities": sorted(by_entity),
            "permissions_by_entity": {k: sorted(v) for k, v in by_entity.items()},
            "global_permissions": sorted(fine.get("global") or [])}


def repo_permissions(info: dict, repo_id: str) -> set:
    """Fine-grained permissions that apply to `repo_id`: those scoped to the repo itself plus those scoped to its
    owner (a token scoped to the whole account). Permissions on OTHER repos never count."""
    by = info.get("permissions_by_entity") or {}
    return set(by.get(repo_id) or ()) | set(by.get(repo_id.split("/")[0]) or ())


def can_write_repo(info: dict, repo_id: str) -> bool:
    return info.get("role") == "write" or "repo.write" in repo_permissions(info, repo_id)


def check_write_token(token: str, repo_id: str) -> dict:
    info = token_info(token)
    owner = repo_id.split("/")[0]
    if info["user"] != owner:
        raise HubError(f"this write token belongs to {info['user']!r}, not the repo owner {owner!r}")
    if not can_write_repo(info, repo_id):
        raise HubError(f"the write token cannot write to {repo_id}; create a fine-grained token with write access "
                       "to this repo")
    info["scoped_to_repo"] = repo_id in info["entities"]
    return info


def check_read_token(token: str, repo_id: str) -> dict:
    """Refuses a token that can write to THIS repo (a classic write token, or a fine-grained token with repo.write on
    the repo or its owner). A fine-grained token that can write to some other repo only is still fine for reading."""
    info = token_info(token)
    if can_write_repo(info, repo_id):
        raise HubError("the inference token can write to this repo; use a separate read-only token for inference")
    if info["user"] != repo_id.split("/")[0]:
        raise HubError("the read token belongs to a different account than the repo")
    return info


def ensure_private_repo(write_token: str, repo_id: str) -> dict:
    """Run before any upload. Verifies the account, creates the repo as private if missing, refuses a public one."""
    check_write_token(write_token, repo_id)
    api = _api(write_token)
    from huggingface_hub.utils import RepositoryNotFoundError
    try:
        info = api.repo_info(repo_id, repo_type="model")
    except RepositoryNotFoundError:
        api.create_repo(repo_id, repo_type="model", private=True, exist_ok=True)
        info = api.repo_info(repo_id, repo_type="model")
    if not info.private:
        raise HubError(f"{repo_id} is PUBLIC. Make it private in its Settings before uploading anything.")
    for branch in ("release", "train", "rsi"):
        api.create_branch(repo_id, branch=branch, exist_ok=True)
    return {"repo": repo_id, "private": True, "owner": repo_id.split("/")[0]}


def unauthenticated_read_blocked(repo_id: str, filename: str, revision: str) -> dict:
    """Asks the Hub for a release file with no credentials at all. Private repos answer 401 or 404."""
    import httpx
    url = f"https://huggingface.co/{repo_id}/resolve/{revision}/{filename}"
    r = httpx.head(url, follow_redirects=False, timeout=20, headers={"User-Agent": "sorrel-privacy-check"})
    return {"url_status": r.status_code, "blocked": r.status_code in (401, 403, 404)}


def folder_bytes(folder: str | Path) -> int:
    return sum(p.stat().st_size for p in Path(folder).rglob("*") if p.is_file())


def storage_report(write_token: str, repo_id: str, upload_folder: str | Path, private_quota_gb: float = 100.0) -> dict:
    """Estimated private storage before a large upload (see huggingface.co/docs/hub/en/storage-limits)."""
    api = _api(write_token)
    used = 0
    try:
        info = api.repo_info(repo_id, files_metadata=True)
        used = sum((s.size or 0) for s in info.siblings or [])
    except Exception:
        pass
    adding = folder_bytes(upload_folder)
    return {"repo_main_bytes": used, "upload_bytes": adding, "upload_gb": round(adding / 1e9, 3),
            "private_quota_gb_assumed": private_quota_gb,
            "fits": (used + adding) / 1e9 < private_quota_gb}


def _commit_sha(commit) -> str:
    sha = getattr(commit, "oid", None) or str(commit).rsplit("/", 1)[-1]
    if not FULL_SHA.fullmatch(sha or ""):
        raise HubError(f"Hub did not return a full commit hash ({sha!r})")
    return sha


def upload_folder(write_token: str, repo_id: str, folder: str | Path, branch: str, path_in_repo: str = "",
                  message: str = "") -> str:
    ensure_private_repo(write_token, repo_id)  # privacy check right before every upload
    api = _api(write_token)
    commit = api.upload_folder(repo_id=repo_id, folder_path=str(folder), path_in_repo=path_in_repo or None,
                               revision=branch, commit_message=message or f"upload to {branch}")
    return _commit_sha(commit)


def pinned_versions() -> dict:
    import importlib.metadata as md
    out = {}
    for pkg in ("torch", "tokenizers", "safetensors", "huggingface_hub", "transformers", "peft", "bitsandbytes"):
        try:
            out[pkg] = md.version(pkg)
        except md.PackageNotFoundError:
            pass
    return out


def write_release_folder(folder: str | Path, *, model, tokenizer, variant: str, generation: dict, metadata: dict) -> Path:
    """Everything inference needs, in safetensors, plus a copy of the exact Sorrel code that defines the network."""
    from safetensors.torch import save_model
    from .tokenizer import CHAT_TEMPLATE
    folder = Path(folder)
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    save_model(model, str(folder / "model.safetensors"))
    model.cfg.save(folder / "config.json")
    tokenizer.save(folder / "tokenizer.json")
    (folder / "chat_template.json").write_text(json.dumps(CHAT_TEMPLATE, indent=2), "utf-8")
    (folder / "generation_config.json").write_text(json.dumps(generation, indent=2), "utf-8")
    versions = pinned_versions()
    (folder / "requirements.txt").write_text("".join(f"{k}=={v}\n" for k, v in versions.items()), "utf-8")
    code = folder / "code" / "sorrel"
    code.mkdir(parents=True)
    for py in PACKAGE_DIR.glob("*.py"):
        shutil.copy2(py, code / py.name)
    release = {"family": "Sorrel", "variant": variant, "format": "sorrel-release-v1", "created": time.time(),
               "dependencies": versions, **metadata}
    (folder / "release.json").write_text(json.dumps(release, indent=2), "utf-8")
    return folder


def publish_release(write_token: str, repo_id: str, folder: str | Path, variant: str, message: str = "") -> dict:
    sha = upload_folder(write_token, repo_id, folder, "release", path_in_repo=variant, message=message or f"release {variant}")
    return {"repo": repo_id, "variant": variant, "revision": sha, "release_id": f"{variant}@{sha}"}


def upload_checkpoint(write_token: str, repo_id: str, folder: str | Path, step: int, run: str) -> str:
    return upload_folder(write_token, repo_id, folder, "train", path_in_repo=f"checkpoints/{run}/step-{step:07d}",
                         message=f"checkpoint {run} step {step}")


def latest_checkpoint(token: str, repo_id: str, run: str, dest: str | Path = "/content/resume") -> Path | None:
    """Downloads the newest checkpoint of a run from the train branch into the Colab VM and verifies its manifest."""
    from huggingface_hub import snapshot_download
    from .train import verify_manifest
    api = _api(token)
    files = api.list_repo_files(repo_id, revision="train")
    steps = sorted({f.split("/")[2] for f in files if f.startswith(f"checkpoints/{run}/step-") and f.endswith("manifest.json")})
    if not steps:
        return None
    prefix = f"checkpoints/{run}/{steps[-1]}"
    local = snapshot_download(repo_id, revision="train", allow_patterns=[f"{prefix}/*"], local_dir=str(dest), token=token)
    folder = Path(local) / prefix
    verify_manifest(folder)
    return folder


def resolve_revision(token: str, repo_id: str, branch: str) -> str:
    sha = _api(token).repo_info(repo_id, revision=branch).sha
    if not FULL_SHA.fullmatch(sha or ""):
        raise HubError(f"could not resolve {branch} to a full commit hash")
    return sha


def configure_vm_cache(root: str = "/content/hf_cache") -> str:
    """Keep every Hub download inside the Colab VM."""
    os.makedirs(root, exist_ok=True)
    os.environ["HF_HOME"] = root
    os.environ["HF_HUB_CACHE"] = os.path.join(root, "hub")
    return root


def fetch_release(read_token: str, repo_id: str, revision: str, variant: str) -> Path:
    if not FULL_SHA.fullmatch(revision):
        raise HubError("releases are loaded by full 40-character commit hash only")
    from huggingface_hub import snapshot_download
    local = snapshot_download(repo_id, revision=revision, allow_patterns=[f"{variant}/*"], token=read_token)
    return Path(local) / variant

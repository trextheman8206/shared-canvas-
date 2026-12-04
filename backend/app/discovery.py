"""Phase 1: Multi-platform dataset discovery (Hugging Face, GitHub, Colab, Kaggle).

Only parses data files (JSON/JSONL/CSV). Never executes repository code or extracts untrusted zip paths.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import math
import os
import re
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

from .code_verify import categorize
from .coder_examples import whole_file_row
from .training import USABLE_PAIRS, _flatten, _has_media

ALLOWED_LICENSES = {
    "apache-2.0",
    "mit",
    "bsd-2-clause",
    "bsd-3-clause",
    "cc0-1.0",
    "cc-by-4.0",
    "odc-by",
    "unlicense",
}
_LICENSE_ALIASES = {
    "apache 2.0": "apache-2.0",
    "apache2": "apache-2.0",
    "mit license": "mit",
    "bsd 2-clause": "bsd-2-clause",
    "bsd 3-clause": "bsd-3-clause",
    "cc0": "cc0-1.0",
    "cc0: public domain": "cc0-1.0",
    "cc0-public-domain": "cc0-1.0",
    "cc by 4.0": "cc-by-4.0",
    "attribution 4.0 international (cc by 4.0)": "cc-by-4.0",
    "odc by": "odc-by",
}
DEFAULT_QUERIES = [
    "html css javascript",
    "three.js",
    "webgl",
    "frontend code generation",
    "web development instruction",
    "javascript game",
    "css animation",
]
MAX_HF_ROWS = 600
MAX_GITHUB_FILE_BYTES = 20 * 1024 * 1024
MAX_GITHUB_LINES = 2000
MAX_KAGGLE_TOTAL_BYTES = 200 * 1024 * 1024
MAX_KAGGLE_MEMBER_BYTES = 50 * 1024 * 1024

_COLAB_HF_RE = re.compile(r"""load_dataset\(\s*["']([\w.-]+/[\w.-]+)["']""")
_COLAB_KAGGLE_RE = re.compile(r"""kaggle\s+datasets\s+download\s+-d\s+([\w.-]+/[\w.-]+)""")


def license_ok(value: Any) -> bool:
    """Return True if a license string or list matches the permissive allowlist."""
    if not value:
        return False
    items = value if isinstance(value, list) else [value]
    for item in items:
        norm = str(item or "").strip().lower()
        norm = _LICENSE_ALIASES.get(norm, norm)
        if norm in ALLOWED_LICENSES:
            return True
    return False


def _hf_license(item: dict) -> str:
    card = item.get("cardData") or {}
    lic = card.get("license")
    if isinstance(lic, list):
        return ",".join(str(x) for x in lic)
    if lic:
        return str(lic)
    for tag in item.get("tags") or []:
        if isinstance(tag, str) and tag.startswith("license:"):
            return tag.split(":", 1)[1]
    return ""


def _score(downloads: int = 0, likes: int = 0, stars: int = 0) -> float:
    return round(math.log1p(max(0, downloads)) + 0.1 * max(0, likes) + max(0, stars), 3)


def _slug(ref: str) -> str:
    return re.sub(r"[^\w.-]+", "_", ref).strip("_")[:120] or "dataset"


def row_to_code(raw: dict) -> dict | None:
    """Convert a raw dataset row into a validated Code training row with a category."""
    if not isinstance(raw, dict):
        return None
    ask, answer = "", ""
    if isinstance(raw.get("messages"), list):
        users = [m.get("content") for m in raw["messages"] if isinstance(m, dict) and m.get("role") == "user"]
        assistants = [m.get("content") for m in raw["messages"] if isinstance(m, dict) and m.get("role") == "assistant"]
        if users and assistants:
            ask, answer = str(users[0] or ""), str(assistants[-1] or "")
    elif isinstance(raw.get("conversations"), list):
        users = [m.get("value") or m.get("content") for m in raw["conversations"]
                 if isinstance(m, dict) and (m.get("from") or m.get("role")) in ("human", "user")]
        assistants = [m.get("value") or m.get("content") for m in raw["conversations"]
                      if isinstance(m, dict) and (m.get("from") or m.get("role")) in ("gpt", "assistant")]
        if users and assistants:
            ask, answer = str(users[0] or ""), str(assistants[-1] or "")
    if not ask or not answer:
        for ask_k, ans_k in (*USABLE_PAIRS, ("ask", "answer")):
            if raw.get(ask_k) and raw.get(ans_k):
                ask = str(raw[ask_k])
                if ask_k == "instruction" and raw.get("input"):
                    ask += "\n\n" + str(raw["input"])
                answer = str(raw[ans_k])
                break
    ask, answer = ask.strip(), answer.strip()
    if not ask or not answer:
        return None
    cat = categorize(ask, answer)
    kind = "threejs" if cat == "threejs" else "html"
    row = whole_file_row(kind, {"ask": ask, "answer": answer})
    if row is None:
        return None
    row["category"] = cat
    return row


def _upsert_candidate(candidates: dict[str, dict], key: str, entry: dict) -> bool:
    if key in candidates:
        existing = candidates[key]
        existing["score"] = max(float(existing.get("score") or 0), float(entry.get("score") or 0))
        return False
    candidates[key] = entry
    return True


def _load_kaggle_creds(creds: dict | None) -> tuple[str, str] | None:
    if creds and creds.get("kaggle_username") and creds.get("kaggle_key"):
        return str(creds["kaggle_username"]), str(creds["kaggle_key"])
    kpath = Path.home() / ".kaggle" / "kaggle.json"
    if kpath.is_file():
        try:
            data = json.loads(kpath.read_text("utf-8"))
            if data.get("username") and data.get("key"):
                return str(data["username"]), str(data["key"])
        except (OSError, ValueError):
            pass
    return None


def _github_headers(token: str | None) -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "SharedCanvas-ImproveLoop"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


async def search_hf(client: httpx.AsyncClient, queries: list[str], candidates: dict[str, dict]) -> int:
    added = 0
    for q in queries:
        r = await client.get(
            "https://huggingface.co/api/datasets",
            params={"search": q, "sort": "downloads", "limit": 20, "full": "true"},
        )
        if r.status_code != 200:
            continue
        for item in r.json() or []:
            if item.get("private") or item.get("gated"):
                continue
            ds_id = str(item.get("id") or "").strip()
            if not ds_id:
                continue
            lic = _hf_license(item)
            ok = license_ok(lic)
            key = f"hf:{ds_id}"
            entry = {
                "key": key,
                "source": "hf",
                "id": ds_id,
                "license": lic or "unknown",
                "score": _score(downloads=int(item.get("downloads") or 0), likes=int(item.get("likes") or 0)),
                "status": "new" if ok else "rejected:license",
                "query": q,
            }
            if _upsert_candidate(candidates, key, entry):
                added += 1
    return added


async def search_github(client: httpx.AsyncClient, queries: list[str], candidates: dict[str, dict],
                        github_token: str | None = None) -> tuple[int, str | None]:
    added = 0
    headers = _github_headers(github_token)
    for q in queries:
        r = await client.get(
            "https://api.github.com/search/repositories",
            params={"q": f"{q} topic:dataset", "sort": "stars", "per_page": 15},
            headers=headers,
        )
        if r.status_code in (401, 403, 429):
            return added, f"GitHub API returned {r.status_code}"
        if r.status_code != 200:
            continue
        for item in (r.json() or {}).get("items") or []:
            full_name = str(item.get("full_name") or "").strip()
            if not full_name:
                continue
            spdx = str((item.get("license") or {}).get("spdx_id") or "")
            ok = license_ok(spdx)
            key = f"github:{full_name}"
            entry = {
                "key": key,
                "source": "github",
                "id": full_name,
                "default_branch": str(item.get("default_branch") or "main"),
                "license": spdx or "unknown",
                "score": _score(stars=int(item.get("stargazers_count") or 0)),
                "status": "new" if ok else "rejected:license",
                "query": q,
            }
            if _upsert_candidate(candidates, key, entry):
                added += 1
    return added, None


def extract_colab_refs(notebook_text: str) -> tuple[list[str], list[str]]:
    """Extract Hugging Face and Kaggle dataset IDs from a Colab notebook without executing it."""
    return _COLAB_HF_RE.findall(notebook_text), _COLAB_KAGGLE_RE.findall(notebook_text)


async def search_colab(client: httpx.AsyncClient, queries: list[str], candidates: dict[str, dict],
                       github_token: str | None = None) -> tuple[int, str | None]:
    if not github_token:
        return 0, "needs GitHub token"
    added = 0
    headers = _github_headers(github_token)
    for q in queries[:4]:
        r = await client.get(
            "https://api.github.com/search/code",
            params={"q": f"colab.research.google.com load_dataset extension:ipynb {q}", "per_page": 10},
            headers=headers,
        )
        if r.status_code in (401, 403, 429):
            return added, f"GitHub code search returned {r.status_code}"
        if r.status_code != 200:
            continue
        for item in (r.json() or {}).get("items") or []:
            html_url = str(item.get("html_url") or "")
            raw_url = html_url.replace("https://github.com/", "https://raw.githubusercontent.com/").replace("/blob/", "/")
            if not raw_url.startswith("https://raw.githubusercontent.com/"):
                continue
            nb = await client.get(raw_url)
            if nb.status_code != 200 or len(nb.content) > 2 * 1024 * 1024:
                continue
            hf_refs, kag_refs = extract_colab_refs(nb.text)
            for ds in hf_refs:
                lic = ""
                meta = await client.get(f"https://huggingface.co/api/datasets/{ds}")
                score = 1.0
                if meta.status_code == 200:
                    m = meta.json() or {}
                    lic = _hf_license(m)
                    score = _score(downloads=int(m.get("downloads") or 0), likes=int(m.get("likes") or 0))
                status = "new" if license_ok(lic) else ("rejected:license" if lic else "rejected:license")
                if _upsert_candidate(candidates, f"hf:{ds}", {
                    "key": f"hf:{ds}", "source": "hf", "id": ds, "via": "colab",
                    "license": lic or "unknown", "score": score, "status": status, "query": q,
                }):
                    added += 1
            for kref in kag_refs:
                if _upsert_candidate(candidates, f"kaggle:{kref}", {
                    "key": f"kaggle:{kref}", "source": "kaggle", "id": kref, "via": "colab",
                    "license": "unknown", "score": 1.0, "status": "new", "query": q,
                }):
                    added += 1
    return added, None


async def search_kaggle(client: httpx.AsyncClient, queries: list[str], candidates: dict[str, dict],
                        creds: dict | None = None) -> tuple[int, str | None]:
    kcreds = _load_kaggle_creds(creds)
    if not kcreds:
        return 0, "needs Kaggle key"
    added = 0
    token = base64.b64encode(f"{kcreds[0]}:{kcreds[1]}".encode("utf-8")).decode("ascii")
    headers = {"Authorization": f"Basic {token}"}
    for q in queries:
        r = await client.get(
            "https://www.kaggle.com/api/v1/datasets/list",
            params={"search": q, "sortBy": "votes"},
            headers=headers,
        )
        if r.status_code in (401, 403):
            return added, f"Kaggle auth failed ({r.status_code})"
        if r.status_code != 200:
            return added, f"Kaggle API returned {r.status_code}"
        try:
            items = r.json() or []
        except ValueError:
            return added, "Kaggle returned invalid JSON"
        for item in items:
            ref = str(item.get("ref") or "").strip()
            if not ref:
                continue
            lic = str(item.get("licenseName") or "")
            total_bytes = int(item.get("totalBytes") or 0)
            if not license_ok(lic):
                status = "rejected:license"
            elif total_bytes > MAX_KAGGLE_TOTAL_BYTES:
                status = "rejected:too_large"
            else:
                status = "new"
            key = f"kaggle:{ref}"
            entry = {
                "key": key,
                "source": "kaggle",
                "id": ref,
                "license": lic or "unknown",
                "totalBytes": total_bytes,
                "score": _score(downloads=int(item.get("downloadCount") or 0), likes=int(item.get("voteCount") or 0)),
                "status": status,
                "query": q,
            }
            if _upsert_candidate(candidates, key, entry):
                added += 1
    return added, None


async def _fetch_hf_rows(client: httpx.AsyncClient, dataset: str) -> list[dict]:
    splits = await client.get("https://datasets-server.huggingface.co/splits", params={"dataset": dataset})
    if splits.status_code != 200:
        return []
    found = (splits.json() or {}).get("splits") or []
    if not found:
        return []
    pick = next((s for s in found if s.get("split") == "train"), found[0])
    out: list[dict] = []
    while len(out) < MAX_HF_ROWS:
        reply = await client.get(
            "https://datasets-server.huggingface.co/rows",
            params={
                "dataset": dataset,
                "config": pick["config"],
                "split": pick["split"],
                "offset": len(out),
                "length": min(100, MAX_HF_ROWS - len(out)),
            },
        )
        if reply.status_code != 200:
            break
        rows = (reply.json() or {}).get("rows") or []
        if not rows:
            break
        for entry in rows:
            flat = _flatten(entry.get("row") or {})
            if _has_media(flat):
                continue
            out.append(flat)
    return out


async def _fetch_github_rows(client: httpx.AsyncClient, cand: dict, github_token: str | None) -> list[dict]:
    repo = cand["id"]
    branch = cand.get("default_branch") or "main"
    headers = _github_headers(github_token)
    tree = await client.get(f"https://api.github.com/repos/{repo}/git/trees/{branch}?recursive=1", headers=headers)
    if tree.status_code != 200:
        return []
    files = [
        node for node in (tree.json() or {}).get("tree") or []
        if node.get("type") == "blob"
        and str(node.get("path", "")).lower().endswith((".jsonl", ".json"))
        and int(node.get("size") or 0) <= MAX_GITHUB_FILE_BYTES
    ]
    rows: list[dict] = []
    for node in files[:5]:
        path = node["path"]
        raw_url = f"https://raw.githubusercontent.com/{repo}/{branch}/{path}"
        resp = await client.get(raw_url, headers=headers)
        if resp.status_code != 200 or len(resp.content) > MAX_GITHUB_FILE_BYTES:
            continue
        if path.lower().endswith(".jsonl"):
            for line in resp.text.splitlines()[:MAX_GITHUB_LINES]:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
                if len(rows) >= MAX_GITHUB_LINES:
                    break
        else:
            try:
                data = json.loads(resp.text)
            except ValueError:
                continue
            if isinstance(data, list):
                for obj in data[:MAX_GITHUB_LINES - len(rows)]:
                    if isinstance(obj, dict):
                        rows.append(obj)
        if len(rows) >= MAX_GITHUB_LINES:
            break
    return rows


def parse_kaggle_zip_bytes(data: bytes) -> list[dict]:
    """Read .jsonl/.json/.csv members from a Kaggle zip strictly in memory, rejecting traversal paths."""
    rows: list[dict] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            name = info.filename
            posix = PurePosixPath(name)
            if name.startswith(("/", "\\")) or ".." in posix.parts or ":" in name:
                continue
            lower = name.lower()
            if not lower.endswith((".jsonl", ".json", ".csv")):
                continue
            if info.file_size > MAX_KAGGLE_MEMBER_BYTES:
                continue
            with zf.open(info, "r") as member:
                raw_bytes = member.read(MAX_KAGGLE_MEMBER_BYTES + 1)
            if len(raw_bytes) > MAX_KAGGLE_MEMBER_BYTES:
                continue
            text = raw_bytes.decode("utf-8", errors="replace")
            if lower.endswith(".jsonl"):
                for line in text.splitlines():
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            rows.append(obj)
                    except ValueError:
                        continue
                    if len(rows) >= MAX_GITHUB_LINES:
                        return rows
            elif lower.endswith(".json"):
                try:
                    parsed = json.loads(text)
                except ValueError:
                    continue
                if isinstance(parsed, list):
                    for obj in parsed:
                        if isinstance(obj, dict):
                            rows.append(obj)
                        if len(rows) >= MAX_GITHUB_LINES:
                            return rows
            elif lower.endswith(".csv"):
                reader = csv.DictReader(io.StringIO(text))
                for obj in reader:
                    rows.append(dict(obj))
                    if len(rows) >= MAX_GITHUB_LINES:
                        return rows
    return rows


async def _fetch_kaggle_rows(client: httpx.AsyncClient, cand: dict, creds: dict | None) -> tuple[list[dict], str | None]:
    kcreds = _load_kaggle_creds(creds)
    if not kcreds:
        return [], "needs Kaggle key"
    if not license_ok(cand.get("license")):
        meta = await client.get(
            f"https://www.kaggle.com/api/v1/datasets/view/{cand['id']}",
            headers={"Authorization": "Basic " + base64.b64encode(f"{kcreds[0]}:{kcreds[1]}".encode("utf-8")).decode("ascii")},
        )
        if meta.status_code == 200:
            info = meta.json() or {}
            cand["license"] = info.get("licenseName") or "unknown"
            if int(info.get("totalBytes") or 0) > MAX_KAGGLE_TOTAL_BYTES:
                return [], "rejected:too_large"
        if not license_ok(cand.get("license")):
            return [], "rejected:license"
    token = base64.b64encode(f"{kcreds[0]}:{kcreds[1]}".encode("utf-8")).decode("ascii")
    resp = await client.get(
        f"https://www.kaggle.com/api/v1/datasets/download/{cand['id']}",
        headers={"Authorization": f"Basic {token}"},
    )
    if resp.status_code != 200 or len(resp.content) > MAX_KAGGLE_TOTAL_BYTES:
        return [], f"rejected:download_{resp.status_code}"
    try:
        return parse_kaggle_zip_bytes(resp.content), None
    except zipfile.BadZipFile:
        return [], "rejected:bad_zip"


async def discover_and_ingest(
    improve_dir: Path,
    queries: list[str] | None = None,
    creds: dict | None = None,
    dry_run: bool = False,
    client: httpx.AsyncClient | None = None,
) -> dict:
    """Scan HF, GitHub, Colab, and Kaggle, update candidates.json, and ingest top 3 new candidates."""
    improve_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = improve_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    cand_path = improve_dir / "candidates.json"
    try:
        candidates: dict[str, dict] = json.loads(cand_path.read_text("utf-8")) if cand_path.exists() else {}
    except (OSError, ValueError):
        candidates = {}

    queries = queries or DEFAULT_QUERIES
    creds = creds or {}
    gh_token = creds.get("github_token") or os.environ.get("GITHUB_TOKEN") or None
    notes: list[str] = []
    added = 0

    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(timeout=30, follow_redirects=True)
    try:
        try:
            added += await search_hf(client, queries, candidates)
        except Exception as exc:
            notes.append(f"hf: {exc}")

        try:
            n_gh, note = await search_github(client, queries, candidates, gh_token)
            added += n_gh
            if note:
                notes.append(note)
        except Exception as exc:
            notes.append(f"github: {exc}")

        try:
            n_col, note = await search_colab(client, queries, candidates, gh_token)
            added += n_col
            if note:
                notes.append(note)
        except Exception as exc:
            notes.append(f"colab: {exc}")

        try:
            n_kag, note = await search_kaggle(client, queries, candidates, creds)
            added += n_kag
            if note:
                notes.append(note)
        except Exception as exc:
            notes.append(f"kaggle: {exc}")

        ingested: list[dict] = []
        total_rows = 0
        if not dry_run:
            todo = sorted(
                (c for c in candidates.values() if c.get("status") == "new"),
                key=lambda c: float(c.get("score") or 0),
                reverse=True,
            )[:3]
            for cand in todo:
                src = cand["source"]
                raw_rows: list[dict] = []
                err_status: str | None = None
                try:
                    if src == "hf":
                        raw_rows = await _fetch_hf_rows(client, cand["id"])
                    elif src == "github":
                        raw_rows = await _fetch_github_rows(client, cand, gh_token)
                    elif src == "kaggle":
                        raw_rows, err_status = await _fetch_kaggle_rows(client, cand, creds)
                except Exception as exc:
                    err_status = f"rejected:error:{str(exc)[:80]}"

                if err_status:
                    cand["status"] = err_status
                    continue
                converted = [row for r in raw_rows if (row := row_to_code(r)) is not None]
                if not converted:
                    cand["status"] = "no-usable-rows"
                    continue
                prefix = {"hf": "hf", "github": "gh", "kaggle": "kaggle"}.get(src, src)
                out_path = raw_dir / f"{prefix}-{_slug(cand['id'])}.jsonl"
                out_path.write_text(
                    "\n".join(json.dumps(r, ensure_ascii=False) for r in converted) + "\n",
                    encoding="utf-8",
                )
                cand["status"] = "ingested"
                cand["raw_file"] = out_path.name
                cand["rows"] = len(converted)
                total_rows += len(converted)
                ingested.append({"key": cand["key"], "file": out_path.name, "rows": len(converted)})
    finally:
        if own_client:
            await client.aclose()

    cand_path.write_text(json.dumps(candidates, indent=2), encoding="utf-8")
    return {"added": added, "ingested": ingested, "notes": notes, "rows": total_rows}

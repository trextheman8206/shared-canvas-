"""Tests for backend/app/discovery.py."""
from __future__ import annotations

import io
import json
import zipfile

import httpx
import pytest

from app.discovery import discover_and_ingest, extract_colab_refs, license_ok, parse_kaggle_zip_bytes, row_to_code


def test_license_allowlist():
    assert license_ok("mit")
    assert license_ok("Apache-2.0")
    assert license_ok("BSD-3-Clause")
    assert license_ok("cc0-1.0")
    assert license_ok(["other", "cc-by-4.0"])
    assert not license_ok("gpl-3.0")
    assert not license_ok("cc-by-nc-4.0")
    assert not license_ok("")
    assert not license_ok(None)


def test_row_to_code():
    good = row_to_code({
        "instruction": "build a counter",
        "output": "<!doctype html><html><body><button>+1</button></body></html>",
    })
    assert good is not None
    assert good["category"] == "html-app"
    assert good["messages"][0]["role"] == "system"

    bad_eval = row_to_code({
        "prompt": "bad",
        "response": "<!doctype html><html><script>eval('1+1')</script></html>",
    })
    assert bad_eval is None

    bad_non_html = row_to_code({"instruction": "hi", "output": "print('hello')"})
    assert bad_non_html is None


def test_extract_colab_refs():
    nb = json.dumps({
        "cells": [{
            "cell_type": "code",
            "source": [
                "ds = load_dataset('org/web-code')\n",
                "!kaggle datasets download -d user/css-pack\n",
            ],
        }]
    })
    hf, kag = extract_colab_refs(nb)
    assert hf == ["org/web-code"]
    assert kag == ["user/css-pack"]


def test_kaggle_zip_in_memory_rejects_traversal():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.jsonl", '{"instruction":"x","output":"<!doctype html><html>evil</html>"}\n')
        zf.writestr("/abs/evil.jsonl", '{"instruction":"x","output":"<!doctype html><html>abs</html>"}\n')
        zf.writestr("sub/good.jsonl", '{"instruction":"ok","output":"<!doctype html><html><body>ok</body></html>"}\n')
    rows = parse_kaggle_zip_bytes(buf.getvalue())
    assert len(rows) == 1
    assert rows[0]["instruction"] == "ok"


@pytest.mark.asyncio
async def test_discover_and_ingest_mocked(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("data.jsonl", json.dumps({
            "instruction": "make a css card",
            "output": "<!doctype html><html><style>.c{display:grid}</style><body>card</body></html>",
        }) + "\n")
    zip_bytes = buf.getvalue()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://huggingface.co/api/datasets?"):
            return httpx.Response(200, json=[
                {"id": "user/mit-web", "downloads": 500, "likes": 20, "cardData": {"license": "mit"}},
                {"id": "user/gpl-web", "downloads": 999, "likes": 50, "cardData": {"license": "gpl-3.0"}},
            ])
        if url.startswith("https://datasets-server.huggingface.co/splits"):
            return httpx.Response(200, json={"splits": [{"config": "default", "split": "train"}]})
        if url.startswith("https://datasets-server.huggingface.co/rows"):
            return httpx.Response(200, json={"rows": [
                {"row": {"prompt": "timer", "response": "<!doctype html><html><body><div>Timer</div></body></html>"}}
            ]})
        if url.startswith("https://api.github.com/search/repositories"):
            return httpx.Response(200, json={"items": [
                {"full_name": "octo/webds", "default_branch": "main", "stargazers_count": 40, "license": {"spdx_id": "Apache-2.0"}}
            ]})
        if url.startswith("https://api.github.com/repos/octo/webds/git/trees"):
            return httpx.Response(200, json={"tree": [{"type": "blob", "path": "ds.jsonl", "size": 200}]})
        if url == "https://raw.githubusercontent.com/octo/webds/main/ds.jsonl":
            return httpx.Response(200, text=json.dumps({
                "instruction": "make a game",
                "output": "<!doctype html><html><body>score: 0</body></html>",
            }) + "\n")
        if url.startswith("https://api.github.com/search/code"):
            return httpx.Response(200, json={"items": [
                {"html_url": "https://github.com/u/nb/blob/main/demo.ipynb"}
            ]})
        if url == "https://raw.githubusercontent.com/u/nb/main/demo.ipynb":
            return httpx.Response(200, text="load_dataset('colab/ds')")
        if url == "https://huggingface.co/api/datasets/colab/ds":
            return httpx.Response(200, json={"id": "colab/ds", "downloads": 10, "likes": 1, "cardData": {"license": "mit"}})
        if url.startswith("https://www.kaggle.com/api/v1/datasets/list"):
            return httpx.Response(200, json=[
                {"ref": "kag/ds", "licenseName": "MIT", "totalBytes": 1024, "downloadCount": 100, "voteCount": 10}
            ])
        if url.startswith("https://www.kaggle.com/api/v1/datasets/download/kag/ds"):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await discover_and_ingest(
            tmp_path,
            queries=["html"],
            creds={"github_token": "gh_test", "kaggle_username": "u", "kaggle_key": "k"},
            dry_run=False,
            client=client,
        )

    cands = json.loads((tmp_path / "candidates.json").read_text("utf-8"))
    assert cands["hf:user/gpl-web"]["status"] == "rejected:license"
    assert cands["hf:colab/ds"]["via"] == "colab"
    assert len(res["ingested"]) == 3
    assert res["rows"] >= 3

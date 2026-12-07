"""The AI's file maker (app/file_maker.py), downloads (app/file_download.py) and GitHub tool (app/github_tool.py), offline."""
import asyncio
import io
import json
import zipfile

import pytest

from app import file_download, file_maker
from app.github_tool import GitHub

FILES = {"behavior_pack/items/ruby.json": {"format_version": "1.21.0", "minecraft:item": {"description": {"identifier": "sc:ruby"}}},
         "resource_pack/textures/items/ruby.png": {"png": {"size": 16, "color": "#d22"}},
         "resource_pack/texts/en_US.lang": "item.sc:ruby=Ruby\n"}


def test_an_mcaddon_has_two_packs_that_load_together():
    _, data = file_maker.make("ruby.mcaddon", {"files": FILES, "title": "Ruby"})
    outer = zipfile.ZipFile(io.BytesIO(data))
    packs = {n: zipfile.ZipFile(io.BytesIO(outer.read(n))) for n in outer.namelist()}
    assert sorted(packs) == ["Ruby_BP.mcpack", "Ruby_RP.mcpack"]
    bp, rp = (json.loads(packs[n].read("manifest.json")) for n in ("Ruby_BP.mcpack", "Ruby_RP.mcpack"))
    assert bp["modules"][0]["type"] == "data" and rp["modules"][0]["type"] == "resources"
    assert bp["dependencies"][0]["uuid"] == rp["header"]["uuid"] and rp["dependencies"][0]["uuid"] == bp["header"]["uuid"]
    assert packs["Ruby_RP.mcpack"].read("textures/items/ruby.png")[:4] == b"\x89PNG"


def test_office_files_and_zips():
    import docx
    from openpyxl import load_workbook
    from pptx import Presentation
    _, d = file_maker.make("a.docx", {"content": "# Title\n\n- one\n\n| A | B |\n|---|---|\n| 1 | 2 |"})
    doc = docx.Document(io.BytesIO(d))
    assert doc.paragraphs[0].style.name == "Heading 1" and [[c.text for c in r.cells] for r in doc.tables[0].rows] == [["A", "B"], ["1", "2"]]
    _, x = file_maker.make("a.xlsx", {"sheets": {"S": [["n", "v"], ["a", "3"]]}})
    assert [[c.value for c in r] for r in load_workbook(io.BytesIO(x))["S"].iter_rows()] == [["n", "v"], ["a", 3]]
    _, p = file_maker.make("a.pptx", {"slides": [{"title": "Hi", "bullets": ["x"]}]})
    assert [s.shapes.title.text for s in Presentation(io.BytesIO(p)).slides] == ["Hi"]
    _, z = file_maker.make("pack.zip", {"files": {"data/x/function/a.mcfunction": "say hi"}})
    assert "pack.mcmeta" in zipfile.ZipFile(io.BytesIO(z)).namelist()
    assert file_maker.make("raw.bin", {"base64": "AAH/"})[1] == b"\x00\x01\xff"


@pytest.mark.parametrize("name, args", [("m.jar", {"files": {"a": "b"}}), ("b.mcpack", {"files": {"behavior_pack/x.json": "{oops"}}),
                                        ("z.zip", {"files": {"../escape.txt": "x"}}), ("empty.txt", {})])
def test_bad_requests_are_refused_with_a_reason(name, args):
    with pytest.raises(file_maker.MakeError):
        file_maker.make(name, args)


@pytest.mark.parametrize("url", ["http://127.0.0.1:8000/", "http://localhost/x.zip", "http://192.168.1.1/", "ftp://example.com/x", "file:///C:/x"])
def test_downloads_never_reach_this_computer_or_the_home_network(url):
    with pytest.raises(file_download.DownloadError):
        asyncio.run(file_download.download(url, "", lambda n, p: None, 10**9, lambda label: True))


def test_github_changes_need_a_token_and_an_ok():
    asked = []

    async def deny(action, args, label, danger):
        asked.append((label, danger))
        return False
    assert "needs a token" in asyncio.run(GitHub(lambda: "", deny).run({"action": "create_issue", "repo": "a/b", "title": "x"}))["error"]
    out = asyncio.run(GitHub(lambda: "ghp_" + "x" * 30, deny).run({"action": "merge_pull_request", "repo": "a/b", "number": 3}))
    assert out == {"ok": False, "error": "The person didn't allow it."} and asked == [("MERGE pull request #3 in a/b", True)]
    assert "owner/name" in asyncio.run(GitHub(lambda: "", deny).run({"action": "repo", "repo": "not a repo"}))["error"]

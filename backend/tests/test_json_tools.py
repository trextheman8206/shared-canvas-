"""The AI's JSON tools: on text with no window, and on .json files through the files tool."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from app import jsontools  # noqa: E402
from app.files import FileError, Files  # noqa: E402

DOC = '{"users": [{"name": "Loona", "tags": ["fox"]}, {"name": "Nova"}], "theme": {"dark": true}, "odd key": 1}'


def run(**args):
    return jsontools.run(args)


def test_it_says_where_broken_json_breaks():
    bad = run(op="validate", text='{\n  "a": 1,\n  "b": \n}')
    assert bad["ok"] is False and "line 4" in bad["error"]
    assert run(op="validate", text=DOC) == {"ok": True, "valid": True, "type": "object"}


def test_paths_read_both_ways():
    assert run(op="get", text=DOC, path="users[0].tags[0]")["value"] == "fox"
    assert run(op="get", text=DOC, path="/users/1/name")["value"] == "Nova"
    assert run(op="get", text=DOC, path='["odd key"]')["value"] == 1
    missing = run(op="get", text=DOC, path="users[5]")
    assert missing["ok"] is False and "2 items" in missing["error"]


def test_set_delete_and_merge_return_the_new_text():
    out = json.loads(run(op="set", text=DOC, path="theme.accent", value='"#22d3ee"')["text"])
    assert out["theme"] == {"dark": True, "accent": "#22d3ee"}
    out = json.loads(run(op="set", text=DOC, path="users[2]", value='{"name": "Pixel"}')["text"])
    assert [u["name"] for u in out["users"]] == ["Loona", "Nova", "Pixel"]  # one past the end appends
    out = json.loads(run(op="delete", text=DOC, path="users[0].tags")["text"])
    assert out["users"][0] == {"name": "Loona"}
    out = json.loads(run(op="merge", text=DOC, path="theme", value='{"dark": null, "size": 2}')["text"])
    assert out["theme"] == {"size": 2}  # null removes, the rest merges


def test_format_minify_summary():
    assert run(op="minify", text=DOC)["text"].startswith('{"users":[{')
    assert run(op="format", text='{"b":1,"a":2}', sort_keys=True)["text"] == '{\n  "a": 2,\n  "b": 1\n}'
    assert run(op="summary", text=DOC)["summary"]["users"] == {"list of": 2, "first item": {"name": "text", "tags": {"list of": 1, "first item": "text"}}}


def test_json_files_change_just_one_part_and_keep_their_layout(tmp_path):
    (tmp_path / "settings.json").write_text('{\n    "theme": "dark",\n    "size": 12\n}\n', "utf-8")
    files = Files([str(tmp_path)])
    assert files.run("json_read", {"path": "settings.json", "at": "size"})["value"] == 12
    files.run("json_write", {"path": "settings.json", "op": "set", "at": "theme", "value": '"light"'})
    assert (tmp_path / "settings.json").read_text("utf-8") == '{\n    "theme": "light",\n    "size": 12\n}\n'
    files.run("json_write", {"path": "settings.json", "op": "delete", "at": "size"})
    assert json.loads((tmp_path / "settings.json").read_text("utf-8")) == {"theme": "light"}
    (tmp_path / "broken.json").write_text("{nope", "utf-8")
    with pytest.raises(FileError, match="broken.json"):
        files.run("json_write", {"path": "broken.json", "op": "set", "at": "a", "value": "1"})
    assert (tmp_path / "broken.json").read_text("utf-8") == "{nope"  # never half-written


def test_the_ai_gets_the_json_tool_when_json_comes_up():
    from app.agent import JSON_WORDS, READ_ONLY_TOOLS
    assert JSON_WORDS.search("make me a json file of my contacts") and JSON_WORDS.search("fix config.json")
    assert not JSON_WORDS.search("make a calculator")
    assert "json" in READ_ONLY_TOOLS  # it only works on text, so it never needs your OK


def test_the_json_canvas_tool_is_a_builtin():
    page = (Path(__file__).resolve().parent.parent / "sample_tools" / "json.html").read_text("utf-8")
    for action in ("validate", "get", "set", "delete", "format", "sort_keys"):
        assert f'CW.onAction("{action}"' in page

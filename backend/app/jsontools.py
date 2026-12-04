"""JSON work the AI does by itself, with no window: check it, tidy it, and read or change values at a path.

Used three ways: the `json` tool on text (nothing outside the chat changes, so it never needs your OK), the files tool's
json_read and json_write on .json files (those follow the files tool's ask-first rules), and the JSON canvas tool.

Paths: `a.b[0].c`, `items[2]`, `["key with spaces"]`, or a JSON Pointer like `/a/b/0`. An empty path is the whole document.
"""
from __future__ import annotations

import json
import re

MAX_TEXT = 2_000_000
OPS = ["validate", "format", "minify", "get", "set", "delete", "merge", "keys", "summary"]


class JsonError(ValueError):
    pass


def parse(text: str):
    if len(text) > MAX_TEXT:
        raise JsonError(f"That's {len(text):,} characters; JSON up to {MAX_TEXT:,} can be worked on here.")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise JsonError(f"Not valid JSON: {e.msg} at line {e.lineno}, column {e.colno}") from None


def path_parts(path: str) -> list:
    """`a.b[0]["x y"]` or `/a/b/0` -> ["a", "b", 0, "x y"]."""
    path = (path or "").strip()
    if not path or path in ("$", "/", "."):
        return []
    if path.startswith("/"):  # JSON Pointer
        return [int(p) if p.isdigit() else p.replace("~1", "/").replace("~0", "~") for p in path[1:].split("/")]
    path = path.removeprefix("$").removeprefix(".")
    parts, i = [], 0
    for m in re.finditer(r'\[(\d+)\]|\[\s*"((?:[^"\\]|\\.)*)"\s*\]|\[\s*\'([^\']*)\'\s*\]|\.?([^.\[\]]+)', path):
        if m.start() != i:
            raise JsonError(f"Can't read the path near {path[i:i + 20]!r}")
        i = m.end()
        if m.group(1) is not None:
            parts.append(int(m.group(1)))
        elif m.group(2) is not None:
            parts.append(json.loads(f'"{m.group(2)}"'))
        elif m.group(3) is not None:
            parts.append(m.group(3))
        else:
            parts.append(m.group(4))
    if i != len(path):
        raise JsonError(f"Can't read the path near {path[i:i + 20]!r}")
    return parts


def _step(node, key, path):
    if isinstance(node, list):
        if not isinstance(key, int) and not (isinstance(key, str) and key.lstrip("-").isdigit()):
            raise JsonError(f"{path}: that's a list, so it needs a number like [0]")
        index = int(key)
        if not -len(node) <= index < len(node):
            raise JsonError(f"{path}: the list has {len(node)} items")
        return index
    if isinstance(node, dict):
        if str(key) not in node:
            raise JsonError(f"{path}: there's no {key!r} here (it has: {', '.join(list(node)[:15]) or 'nothing'})")
        return str(key)
    raise JsonError(f"{path}: that's a {type_name(node)}, which has nothing inside it")


def get(data, path: str):
    node = data
    for key in path_parts(path):
        node = node[_step(node, key, path)]
    return node


def set_value(data, path: str, value):
    """A copy with the value at path set. Missing object keys are made; for a list, an index one past the end appends."""
    parts = path_parts(path)
    if not parts:
        return value
    data = json.loads(json.dumps(data))
    node = data
    for n, key in enumerate(parts[:-1]):
        nxt = parts[n + 1]
        if isinstance(node, dict) and str(key) not in node:
            node[str(key)] = [] if isinstance(nxt, int) else {}
        node = node[_step(node, key, path)]
    last = parts[-1]
    if isinstance(node, list) and isinstance(last, int) and last == len(node):
        node.append(value)
    elif isinstance(node, dict):
        node[str(last)] = value
    else:
        node[_step(node, last, path)] = value
    return data


def delete(data, path: str):
    parts = path_parts(path)
    if not parts:
        raise JsonError("Give the path of what to delete")
    data = json.loads(json.dumps(data))
    parent = get(data, _join(parts[:-1]))
    del parent[_step(parent, parts[-1], path)]
    return data


def _join(parts: list) -> str:
    return "".join(f"[{p}]" if isinstance(p, int) else f"[{json.dumps(p)}]" for p in parts)


def merge(base, patch):
    """JSON Merge Patch (RFC 7386): objects merge key by key, null removes a key, anything else replaces."""
    if not isinstance(patch, dict):
        return patch
    out = dict(base) if isinstance(base, dict) else {}
    for key, value in patch.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = merge(out.get(key), value)
    return out


def type_name(value) -> str:
    return {dict: "object", list: "list", str: "text", bool: "true/false", type(None): "null"}.get(type(value), "number")


def summary(data, depth: int = 0, limit: int = 40) -> dict | str:
    """Its shape at a glance: types, keys and list lengths, a few levels deep."""
    if isinstance(data, dict):
        if depth >= 3:
            return f"object with {len(data)} keys"
        return {k: summary(v, depth + 1, limit) for k, v in list(data.items())[:limit]}
    if isinstance(data, list):
        first = summary(data[0], depth + 1, limit) if data else None
        return {"list of": len(data), "first item": first} if data else "empty list"
    return type_name(data)


def dumps(data, indent: int | None = 2, sort_keys: bool = False) -> str:
    return json.dumps(data, indent=indent, sort_keys=sort_keys, ensure_ascii=False, separators=None if indent else (",", ":"))


def value_of(raw):
    """A value given as JSON text ("42", "{\"a\": 1}", "\"hi\"") or already a value; plain words stay text."""
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return raw
    return raw


def run(args: dict) -> dict:
    """The `json` tool on text."""
    op = str(args.get("op") or args.get("action") or "validate")
    if op not in OPS:
        return {"ok": False, "error": f"op must be one of {', '.join(OPS)}"}
    text = args.get("text")
    if not isinstance(text, str):
        text = json.dumps(text)
    path = str(args.get("path") or "")
    indent = args.get("indent", 2)
    indent = None if indent in (0, None, "") else max(1, min(8, int(indent)))
    try:
        data = parse(text)
        if op == "validate":
            return {"ok": True, "valid": True, "type": type_name(data)}
        if op == "format":
            return {"ok": True, "text": dumps(data, indent or 2, bool(args.get("sort_keys")))}
        if op == "minify":
            return {"ok": True, "text": dumps(data, None)}
        if op == "get":
            return {"ok": True, "value": get(data, path)}
        if op == "keys":
            node = get(data, path)
            return {"ok": True, "keys": list(node) if isinstance(node, dict) else list(range(len(node))) if isinstance(node, list) else []}
        if op == "summary":
            return {"ok": True, "summary": summary(get(data, path))}
        if op == "set":
            return {"ok": True, "text": dumps(set_value(data, path, value_of(args.get("value"))), indent)}
        if op == "delete":
            return {"ok": True, "text": dumps(delete(data, path), indent)}
        patch = value_of(args.get("value"))
        return {"ok": True, "text": dumps(set_value(data, path, merge(get(data, path) if path else data, patch)), indent)}
    except JsonError as e:
        return {"ok": False, "valid": False, "error": str(e)}


TOOL = {
    "name": "json",
    "description": "Work with JSON text by yourself, with no window: validate (says where it breaks), format (pretty, optional "
                   "sort_keys), minify, get / keys / summary at a path, and set, delete or merge at a path (returns the new "
                   "text). Paths look like a.b[0].c or /a/b/0. Nothing outside the chat changes. For .json files on the "
                   "computer use the files tool's json_read and json_write.",
    "parameters": {"type": "object", "properties": {
        "op": {"type": "string", "enum": OPS},
        "text": {"type": "string", "description": "The JSON to work on"},
        "path": {"type": "string", "description": "Where in it, e.g. users[0].name; empty for the whole thing"},
        "value": {"type": "string", "description": "For set and merge: the new value as JSON (\"42\", \"{\\\"a\\\": 1}\", \"\\\"text\\\"\")"},
        "indent": {"type": "integer", "description": "Spaces per level for the returned text, 0 for one line"},
        "sort_keys": {"type": "boolean"}}, "required": ["op", "text"]},
}

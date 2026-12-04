"""Reading tool calls out of raw model text (and writing tool instructions as text).

Open models announce tool calls inside their normal output. Three dialects are
understood:

1. **Qwen3.5 / Qwen3-Coder XML** (the default model's native format)::

       <tool_call>
       <function=run_python>
       <parameter=code>
       print(1 + 1)
       </parameter>
       </function>
       </tool_call>

2. **Hermes JSON** (Qwen2.5, Qwen3, Qwen3-VL, many fine-tunes)::

       <tool_call>
       {"name": "run_python", "arguments": {"code": "print(1 + 1)"}}
       </tool_call>

3. **Loose JSON** - a fenced or bare JSON object such as
   ``{"tool": "run_python", "arguments": {...}}``. Only accepted when the name
   matches a known tool, so ordinary JSON answers are never mistaken for calls.

XML parameter values arrive as strings; when the tool's JSON Schema is known
they are converted to the declared type (integer, number, boolean, array, object).
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..textutil import _balanced_spans, extract_all_code
from .base import ToolCall, ToolSpec

_TOOL_CALL_BLOCK = re.compile(r"<tool_call>(.*?)(?:</tool_call>|\Z)", re.S)
_FUNCTION_XML = re.compile(r"<function\s*=\s*([^>\s]+?)\s*>(.*?)(?:</function>|(?=<function\s*=)|\Z)", re.S)
_PARAM_XML = re.compile(
    r"<parameter\s*=\s*([^>\s]+?)\s*>\n?(.*?)\n?(?:</parameter>|(?=<parameter\s*=)|(?=</function>)|\Z)", re.S
)
_NAME_KEYS = ("name", "tool", "tool_name", "function")
_ARG_KEYS = ("arguments", "parameters", "args", "input", "tool_input")


# --------------------------------------------------------------------------- coercion
def coerce_value(raw: Any, schema: dict | None) -> Any:
    """Convert a string parameter value to the type its JSON Schema declares."""
    if not isinstance(raw, str):
        return raw
    typ = (schema or {}).get("type")
    if isinstance(typ, list):  # e.g. ["integer", "null"]
        typ = next((t for t in typ if t != "null"), None)
    s = raw.strip()
    try:
        if typ == "integer":
            return int(s) if re.fullmatch(r"[+-]?\d+", s) else int(float(s)) if float(s).is_integer() else float(s)
        if typ == "number":
            return int(s) if re.fullmatch(r"[+-]?\d+", s) else float(s)
        if typ == "boolean":
            low = s.lower()
            if low in ("true", "yes", "1", "on"):
                return True
            if low in ("false", "no", "0", "off"):
                return False
            return raw
        if typ in ("array", "object"):
            return json.loads(s)
    except (ValueError, TypeError):
        return raw
    if typ is None and s[:1] in "[{":
        try:
            return json.loads(s)
        except ValueError:
            return raw
    return raw


def _schema_for(tools_by_name: dict[str, ToolSpec], tool: str, param: str) -> dict | None:
    spec = tools_by_name.get(tool)
    if not spec:
        return None
    return (spec.parameters or {}).get("properties", {}).get(param)


def _normalise_args(args: Any) -> dict:
    if isinstance(args, str):  # double-encoded JSON
        try:
            args = json.loads(args)
        except ValueError:
            return {"input": args}
    return args if isinstance(args, dict) else {}


def _from_json_obj(obj: Any, known: set[str] | None) -> ToolCall | None:
    if not isinstance(obj, dict):
        return None
    if "function" in obj and isinstance(obj["function"], dict):  # OpenAI style {"type":"function","function":{...}}
        obj = obj["function"]
    name = next((obj[k] for k in _NAME_KEYS if isinstance(obj.get(k), str)), None)
    if not name or (known is not None and name not in known):
        return None
    args = next((obj[k] for k in _ARG_KEYS if k in obj), {})
    return ToolCall(name=name, arguments=_normalise_args(args))


def _parse_xml_functions(body: str, tools_by_name: dict[str, ToolSpec]) -> list[ToolCall]:
    calls = []
    for fm in _FUNCTION_XML.finditer(body):
        fname = fm.group(1).strip().strip("\"'")
        args = {}
        for pm in _PARAM_XML.finditer(fm.group(2)):
            pname = pm.group(1).strip().strip("\"'")
            args[pname] = coerce_value(pm.group(2), _schema_for(tools_by_name, fname, pname))
        calls.append(ToolCall(name=fname, arguments=args))
    return calls


def _parse_json_body(body: str, tools_by_name: dict[str, ToolSpec]) -> list[ToolCall]:
    body = body.strip()
    if body.startswith("```"):
        blocks = extract_all_code(body)
        body = blocks[0][1] if blocks else body.strip("`")
    candidates: list[Any] = []
    try:
        candidates.append(json.loads(body))
    except ValueError:
        for span in _balanced_spans(body, "{", "}"):
            try:
                candidates.append(json.loads(span))
            except ValueError:
                continue
    calls = []
    for cand in candidates:
        for obj in cand if isinstance(cand, list) else [cand]:
            call = _from_json_obj(obj, known=None)
            if call:
                calls.append(call)
    return calls


# --------------------------------------------------------------------------- main API
def parse_tool_calls(text: str, tools: list[ToolSpec] | None = None) -> tuple[str, list[ToolCall]]:
    """Return ``(text_without_tool_calls, calls)`` for any supported dialect."""
    if not text:
        return "", []
    tools_by_name = {t.name: t for t in (tools or [])}
    calls: list[ToolCall] = []

    # 1 + 2: explicit <tool_call> blocks (XML or JSON inside)
    if "<tool_call>" in text:
        for m in _TOOL_CALL_BLOCK.finditer(text):
            body = m.group(1)
            found = _parse_xml_functions(body, tools_by_name) if "<function" in body else _parse_json_body(body, tools_by_name)
            calls.extend(found)
        clean = _TOOL_CALL_BLOCK.sub("", text)
        return clean.strip(), calls

    # bare <function=...> without the <tool_call> wrapper
    if "<function=" in text or "<function =" in text:
        calls = _parse_xml_functions(text, tools_by_name)
        if calls:
            return _FUNCTION_XML.sub("", text).strip(), calls

    # 3: loose JSON naming a known tool
    if tools_by_name:
        known = set(tools_by_name)
        clean = text
        for lang, code in extract_all_code(text):
            if lang not in ("", "json", "tool_call", "tool"):
                continue
            try:
                obj = json.loads(code)
            except ValueError:
                continue
            found = [c for c in (_from_json_obj(o, known) for o in (obj if isinstance(obj, list) else [obj])) if c]
            if found:
                calls.extend(found)
                clean = clean.replace(code, "")
        if not calls:
            for span in _balanced_spans(text, "{", "}"):
                try:
                    obj = json.loads(span)
                except ValueError:
                    continue
                call = _from_json_obj(obj, known)
                if call:
                    calls.append(call)
                    clean = clean.replace(span, "")
        if calls:
            clean = re.sub(r"```[a-z_]*\s*```", "", clean)
            return clean.strip(), calls
    return text.strip(), []


# --------------------------------------------------------------------------- writing
def render_tools_prompt(tools: list[ToolSpec]) -> str:
    """Tool instructions for a model with no native tool template (Hermes JSON dialect)."""
    if not tools:
        return ""
    lines = "\n".join(json.dumps(t.to_openai(), ensure_ascii=False) for t in tools)
    return (
        "# Tools\n\nYou can call the following tools. Each is described with a JSON Schema:\n"
        f"<tools>\n{lines}\n</tools>\n\n"
        "To call a tool, reply with one or more blocks exactly like this (valid JSON inside):\n"
        '<tool_call>\n{"name": "<tool name>", "arguments": {"<param>": <value>}}\n</tool_call>\n\n'
        "You may write a short sentence before a call, but nothing after it. The result comes back "
        "inside <tool_response> tags. When you have what you need, answer normally with no <tool_call>."
    )


def render_tool_call(call: ToolCall) -> str:
    return "<tool_call>\n" + json.dumps({"name": call.name, "arguments": call.arguments}, ensure_ascii=False) + "\n</tool_call>"


def render_tool_result(content: str, name: str | None = None) -> str:
    head = f"[{name}]\n" if name else ""
    return f"<tool_response>\n{head}{content}\n</tool_response>"

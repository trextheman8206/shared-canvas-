"""BugBrain - how TritMind learns from its own bugs and avoids making the same bug twice.

Every time code fails, BugBrain goes through five steps:

1. **Read the crash.** ``parse_error`` turns raw Python output (a traceback from the sandbox)
   into an ``ErrorInfo``: the error type, the message, the line of *your* code that broke, and a
   **signature**. The signature is the message with the specifics wiped out::

       NameError: name 'totl' is not defined   ->   NameError: name <NAME> is not defined

   so the *same kind of bug* is recognised even when the variable names are different.
2. **Remember the failure** (``observe_failure``). If a lesson already exists for that signature
   and the AI has made this bug before, it is a *repeat* - and the AI feels it
   (``same_bug_again``: mad and ashamed at itself).
3. **Write a lesson once the bug is fixed** (``observe_fix``). It diffs the broken and the fixed
   code and asks the brain for a one- or two-sentence rule ("Always ...", "Never ...") plus,
   if possible, a regex that spots the bad pattern. The regex is kept only when it really
   matches the buggy code and not the fixed code. Without a brain it uses a built-in template.
   Lessons live in long-term memory (kind ``"lesson"``) together with *project tags*, so a
   lesson learned on one Flask app comes back when the next Flask app is written.
4. **Check new code before running it** (``preflight``). Every lesson's check (a regex or one of
   the from-scratch AST rules below) runs on fresh code, so known bug patterns can be fixed
   before they crash anything.
5. **Grow stronger when a lesson helps** (``reinforce``). Lessons that prevented a bug are
   reinforced, and the AI feels proud (``lesson_prevented_bug``).

BugBrain starts with a dozen classic Python pitfalls (``INNATE_LESSONS``), so it is useful from
the first task. Only the standard library is needed.
"""
from __future__ import annotations

import ast
import builtins
import difflib
import re
import sys
import sysconfig
import textwrap
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from .log import LogFn, ensure_log
from .memory import MemoryItem, MemoryStore, detect_tags
from .textutil import extract_json, short_id, similarity, truncate

if TYPE_CHECKING:  # pragma: no cover
    from .brains.base import Brain

__all__ = [
    "ErrorInfo",
    "parse_error",
    "normalize_message",
    "make_signature",
    "Lesson",
    "PreflightWarning",
    "AST_RULES",
    "RULE_SEVERITY",
    "INNATE_LESSONS",
    "BugBrain",
]

WHO = "bugbrain"


# =========================================================================== small helpers
def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _as_str(value: Any) -> str:
    if isinstance(value, str):
        return value
    return "" if value is None else str(value)


def _shorten(text: Any, limit: int) -> str:
    """Collapse whitespace and cut ``text`` to ``limit`` characters (adding "...")."""
    text = " ".join(_as_str(text).split())
    return text if len(text) <= limit else text[: max(0, limit - 3)].rstrip() + "..."


def _append_unique(seq: Any, value: Any, cap: int) -> list:
    items = [x for x in (seq if isinstance(seq, list) else []) if x != value]
    if value:
        items.append(value)
    return items[-cap:]


def _meaningful_tags(tags: Any) -> set:
    """Tags that say something about the *kind of project* ("python" says nothing)."""
    return {str(t) for t in (tags or []) if t and str(t) != "python"}


_SEVERITIES = ("high", "medium", "low")
_SEV_RANK = {"high": 0, "medium": 1, "low": 2}


def _shift_severity(severity: str, steps: int) -> str:
    """``steps`` > 0 makes a warning more serious, < 0 less serious."""
    idx = _SEV_RANK.get(severity, 1) - steps
    return _SEVERITIES[max(0, min(2, idx))]


# =========================================================================== reading errors
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_TB_START = re.compile(r"^\s*Traceback \(most recent call last\):\s*$")
_CHAIN = re.compile(r"^\s*(?:During handling of the above exception|The above exception was the direct cause)")
_FRAME = re.compile(r'^[ \t|]*File "(?P<file>[^"\n]+)", line (?P<line>\d+)(?:, in (?P<func>.+?))?\s*$')
_EXC_LINE = re.compile(r"^(?P<type>[A-Za-z_][\w.]*)(?::[ \t]?(?P<msg>.*))?$")
_CARETS = re.compile(r"^\s*[\^~]+[\s\^~]*$")
_TIMEOUT = re.compile(r"^TimeoutError: (?P<msg>program did not finish within \d+ seconds?)\s*$", re.M)
_LOOSE_EXC = re.compile(r"^(?P<type>(?:[A-Za-z_]\w*\.)*[A-Z]\w*(?:Error|Exception))(?::[ \t]?(?P<msg>.*))?$", re.M)

_CODE_FILES = frozenset({"main.py", "solution.py"})
_PSEUDO_USER_FILES = ("<string>", "<stdin>", "<python-input", "<ipython-input", "<input>", "<console>")
_LIB_HINTS = re.compile(r"(?:site|dist)-packages/|/lib/python\d|/lib/pypy|/python\d+/lib/|/pythoncore-[^/]*/lib/")


def _norm_path(path: str) -> str:
    return str(path).replace("\\", "/").rstrip("/").lower()


def _library_roots() -> tuple:
    roots = set()
    try:
        paths = sysconfig.get_paths()
    except Exception:  # pragma: no cover - exotic interpreters
        paths = {}
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        value = paths.get(key)
        if value:
            roots.add(_norm_path(value) + "/")
    return tuple(sorted(roots))


_LIB_ROOTS = _library_roots()


def _basename(path: str) -> str:
    return re.split(r"[\\/]", _as_str(path))[-1]


def _short_type(error_type: str) -> str:
    """``json.decoder.JSONDecodeError`` -> ``JSONDecodeError``."""
    return _as_str(error_type).strip().rsplit(".", 1)[-1]


def _is_test_file(path: str) -> bool:
    base = _basename(path).lower()
    return base.startswith("test_") or base.endswith("_test.py") or base in ("tests.py", "conftest.py")


def _is_library_file(path: str) -> bool:
    if path.startswith("<"):
        return not path.startswith(_PSEUDO_USER_FILES)  # e.g. "<frozen importlib._bootstrap>"
    low = _norm_path(path)
    return bool(_LIB_HINTS.search(low)) or any(low.startswith(root) for root in _LIB_ROOTS)


@dataclass
class ErrorInfo:
    """One error, read out of a traceback.

    * ``line`` / ``line_text``: where it broke - the deepest frame in the user's code (for a
      failed ``assert`` in a test, the assert line of the test file).
    * ``signature``: the error with specifics removed, so the same kind of bug matches across
      programs (see :func:`make_signature`).
    * ``file``: the file name of that frame (``"solution.py"``, ``"test_solution.py"``, ...).
    """

    error_type: str
    message: str
    line: int | None
    line_text: str
    traceback: str
    signature: str
    file: str = ""

    def short(self) -> str:
        """One line for logs, e.g. ``"NameError: name 'x' is not defined (line 3)"``."""
        if self.message:
            head = f"{self.error_type}: {_shorten(self.message, 200)}"
        elif self.error_type == "AssertionError" and self.line_text:
            head = f"AssertionError: {_shorten(self.line_text, 120)}"
        else:
            head = self.error_type or "Error"
        if self.line:
            where = f"line {self.line}"
            if self.file and _is_test_file(self.file):
                where += f" of {self.file}"
            head += f" ({where})"
        return head

    def to_dict(self) -> dict:
        return asdict(self)


class _Frame:
    __slots__ = ("file", "line", "func", "source")

    def __init__(self, file: str, line: int, func: str):
        self.file, self.line, self.func, self.source = file, line, func, ""


class _Block:
    __slots__ = ("frames", "error_type", "message", "start", "end", "chained")

    def __init__(self, start: int, chained: bool = False):
        self.frames: list[_Frame] = []
        self.error_type = ""
        self.message = ""
        self.start = start
        self.end = start
        self.chained = chained


def _scan_tracebacks(lines: list[str]) -> tuple[list[_Block], _Block | None]:
    """Find every traceback in ``lines``; returns (finished blocks, block left open at the end)."""
    done: list[_Block] = []
    cur: _Block | None = None
    last: _Frame | None = None
    pending_chain = False
    for i, raw in enumerate(lines):
        line = raw.rstrip()
        if _TB_START.match(line):
            cur, last = _Block(i, chained=pending_chain), None
            pending_chain = False
            continue
        if _CHAIN.match(line):
            pending_chain = True
            continue
        frame = _FRAME.match(line)
        if frame:
            if cur is None or cur.error_type:  # a SyntaxError of the main script has no "Traceback" header
                cur = _Block(i)
            last = _Frame(frame.group("file"), int(frame.group("line")), (frame.group("func") or "").strip())
            cur.frames.append(last)
            continue
        if cur is None or cur.error_type or not line.strip():
            continue
        if line[0] in " \t":  # the source line under a frame, a caret line, "[Previous line repeated ...]"
            stripped = line.strip()
            if last is not None and not last.source and not _CARETS.match(line) and not stripped.startswith("[Previous line"):
                last.source = stripped
            continue
        exc = _EXC_LINE.match(line)
        if exc and cur.frames:
            cur.error_type = exc.group("type")
            cur.message = (exc.group("msg") or "").strip()
            cur.end = i
            done.append(cur)
            last = None
    return done, cur


def _error_from_block(block: _Block, lines: list[str], code: str) -> ErrorInfo:
    code_lines = code.splitlines() if code else []

    def matches_code(frame: _Frame) -> bool:
        if not frame.source or not 1 <= frame.line <= len(code_lines):
            return False
        return " ".join(code_lines[frame.line - 1].split()) == " ".join(frame.source.split())

    def rank(frame: _Frame) -> int:
        if _is_library_file(frame.file):
            return 0
        if matches_code(frame):
            return 4
        if _basename(frame.file) in _CODE_FILES or frame.file.startswith(_PSEUDO_USER_FILES):
            return 3
        if _is_test_file(frame.file):
            return 1
        return 2  # some other file of the user's (a helper module the AI wrote, game.py, ...)

    primary: _Frame | None = None
    if block.frames:
        best = max(rank(f) for f in block.frames)
        primary = [f for f in block.frames if rank(f) == best][-1]  # the deepest one
    line_text = ""
    if primary is not None:
        own_code = rank(primary) >= 3
        if own_code and 1 <= primary.line <= len(code_lines) and (not primary.source or matches_code(primary)):
            line_text = code_lines[primary.line - 1].strip()
        else:
            line_text = primary.source
    error_type = _short_type(block.error_type) or "Error"
    message = block.message
    tb = "\n".join(lines[block.start : block.end + 1]).strip()
    return ErrorInfo(
        error_type=error_type,
        message=message,
        line=primary.line if primary else None,
        line_text=line_text,
        traceback=truncate(tb, 3000, 1500),
        signature=make_signature(error_type, message, line_text),
        file=_basename(primary.file) if primary else "",
    )


def parse_error(output: Any, code: str = "") -> ErrorInfo | None:
    """Read the error out of program output (stderr/stdout text). ``None`` if there is no error.

    Understands normal tracebacks, chained exceptions ("During handling of the above
    exception ..." - the final exception wins), ``SyntaxError`` / ``IndentationError`` reports
    (which have no "Traceback" header when the main script itself is broken), failed asserts
    with or without a message, unittest output, and the sandbox's own
    ``TimeoutError: program did not finish ...`` line.

    When the output holds several independent tracebacks (the sandbox runs every test and
    prints one per failing test), the first real crash is chosen over a plain ``AssertionError``,
    because a crash says more about the bug; otherwise the first failure is used. A sandbox
    timeout wins over everything, because the program never finished.

    ``line_text`` comes from ``code`` when the failing frame is the user's code file (and the
    traceback agrees), otherwise from the source line printed in the traceback.
    Never raises: garbage in gives ``None`` out. ``output`` may also be an ``ExecResult``.
    """
    try:
        return _parse_error(output, code)
    except Exception:  # a parsing hiccup must never crash the AI
        return None


def _parse_error(output: Any, code: str) -> ErrorInfo | None:
    if output is None:
        return None
    if hasattr(output, "stderr") and hasattr(output, "stdout"):  # an ExecResult
        output = f"{output.stderr or ''}\n{output.stdout or ''}"
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    text = _ANSI.sub("", _as_str(output)).replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return None
    code = code if isinstance(code, str) else ""

    timeout = None
    for timeout in _TIMEOUT.finditer(text):
        pass
    if timeout is not None:
        msg = timeout.group("msg")
        return ErrorInfo("TimeoutError", msg, None, "", truncate(text.strip(), 1500, 800), make_signature("TimeoutError", msg))

    lines = text.split("\n")
    blocks, open_block = _scan_tracebacks(lines)
    candidates: list[_Block] = []
    for block in blocks:
        if block.chained and candidates:
            candidates[-1] = block  # the exception raised while handling another one is the one that escaped
        else:
            candidates.append(block)
    if candidates:
        chosen = next((b for b in candidates if _short_type(b.error_type) != "AssertionError"), candidates[0])
        return _error_from_block(chosen, lines, code)
    if open_block is not None and open_block.frames:  # the output was cut before the exception line
        open_block.error_type, open_block.message, open_block.end = "UnknownError", "the traceback was cut off", len(lines) - 1
        return _error_from_block(open_block, lines, code)
    loose = list(_LOOSE_EXC.finditer(text))
    if loose:
        match = loose[-1]
        error_type, msg = _short_type(match.group("type")), (match.group("msg") or "").strip()
        return ErrorInfo(error_type, msg, None, "", match.group(0), make_signature(error_type, msg))
    return None


# --------------------------------------------------------------------------- signatures
_HINT = re.compile(r"\.?\s*(?:Or\s+)?[Dd]id you (?:mean|forget)\b[^?\n]*\?")
_QUOTED = r"(?:'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\")"
_NAME_CONTEXT = re.compile(r"\b(name|attribute|module|named|variable|argument)(:?[ \t]+)[bBrRuUfF]{0,2}" + _QUOTED)
_STRING = re.compile(r"(?<![\w'\"])[bBrRuUfF]{0,2}" + _QUOTED + r"(?!\w)")
_CALLED = re.compile(r"(?<![\w.<>])([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\(\)")
_WIN_PATH = re.compile(r"(?<!\w)[A-Za-z]:[\\/][^\s'\"<>|*?()\[\],;]*")
_UNIX_PATH = re.compile(
    r"(?<![\w.<>/])(?:~|\.{1,2})?/(?:[\w.\-+@]+/)+[\w.\-+@]*"
    r"|(?<![\w.<>/])/[\w\-+@]+(?:\.[\w\-]+)*\.[A-Za-z]\w{0,7}\b"
)
_ADDRESS = re.compile(r"(?<!\w)0[xX][0-9a-fA-F]+\b")
_NUMBER = re.compile(r"(?<![\w<>.])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?!\w)")
_BUILTIN_NAMES = frozenset(dir(builtins))


def normalize_message(error_type: str, message: str) -> str:
    """Wipe the specifics out of an error message but keep its sentence shape.

    Quoted strings -> ``<STR>``; identifiers after "name" / "attribute" / "module" (also
    "named", "variable", "argument") -> ``<NAME>``; the name of a called user function
    (``add() takes ...``) -> ``<NAME>()``; file paths -> ``<PATH>``; hex addresses -> ``<ADDR>``;
    numbers -> ``<NUM>``. Python's "Did you mean ...?" hints are dropped and version-specific
    wordings are unified (``float division by zero`` -> ``division by zero``), so the same bug
    gets the same signature on every Python version.
    """
    text = _ANSI.sub("", _as_str(message)).strip()
    text = text.split("\n", 1)[0].strip()
    kind = _short_type(error_type)
    if kind == "ZeroDivisionError":
        return "division by zero"
    if kind == "RecursionError" and text.startswith("maximum recursion depth exceeded"):
        return "maximum recursion depth exceeded"
    text = _HINT.sub("", text)
    text = _NAME_CONTEXT.sub(lambda m: f"{m.group(1)}{m.group(2)}<NAME>", text)
    text = _STRING.sub("<STR>", text)
    text = _CALLED.sub(lambda m: m.group(0) if m.group(1) in _BUILTIN_NAMES else "<NAME>()", text)
    text = _WIN_PATH.sub("<PATH>", text)
    text = _UNIX_PATH.sub("<PATH>", text)
    text = _ADDRESS.sub("<ADDR>", text)
    text = _NUMBER.sub("<NUM>", text)
    return " ".join(text.split())[:240]


def _normalize_code_line(text: str) -> str:
    text = " ".join(_as_str(text).split())
    text = _STRING.sub("<STR>", text)
    return _NUMBER.sub("<NUM>", text)[:160]


def make_signature(error_type: str, message: str = "", line_text: str = "") -> str:
    """``f"{error_type}: {normalize_message(error_type, message)}"``.

    One refinement: an ``AssertionError`` also gets its normalized failing line
    (``"AssertionError: @ assert add(<NUM>, <NUM>) == <NUM>"``). A bare ``assert`` has an empty
    message, so without the line *every* failed test would share one signature and unrelated
    logic bugs would be mistaken for "the same bug again".
    """
    kind = _short_type(error_type) or "Error"
    sig = f"{kind}: {normalize_message(kind, message)}".rstrip()
    if kind == "AssertionError" and _as_str(line_text).strip():
        sig = f"{sig} @ {_normalize_code_line(line_text)}"
    return sig


# =========================================================================== lessons & warnings
@dataclass
class Lesson:
    """A view over a ``MemoryItem(kind="lesson")``; the BugBrain-specific fields live in ``item.data``."""

    id: str
    text: str
    signature: str = ""
    error_type: str = ""
    fix_summary: str = ""
    bad: str = ""
    good: str = ""
    tags: list = field(default_factory=list)
    check: dict | None = None
    times_seen: int = 0
    times_prevented: int = 0
    strength: float = 0.5
    source: str = "self"
    salience: float = 0.0
    innate: bool = False

    @classmethod
    def from_item(cls, item: MemoryItem) -> "Lesson":
        """Build a Lesson from a memory item; missing or odd data fields get safe defaults."""
        data = item.data if isinstance(getattr(item, "data", None), dict) else {}
        check = data.get("check")
        source = _as_str(getattr(item, "source", "")) or "self"
        return cls(
            id=_as_str(item.id),
            text=_as_str(item.text),
            signature=_as_str(data.get("signature")),
            error_type=_as_str(data.get("error_type")),
            fix_summary=_as_str(data.get("fix_summary")),
            bad=_as_str(data.get("bad")),
            good=_as_str(data.get("good")),
            tags=list(getattr(item, "tags", None) or []),
            check=dict(check) if isinstance(check, dict) and check else None,
            times_seen=_as_int(data.get("times_seen")),
            times_prevented=_as_int(data.get("times_prevented")),
            strength=_as_float(getattr(item, "strength", 0.5), 0.5),
            source=source,
            salience=_as_float(getattr(item, "salience", 0.0), 0.0),
            innate=bool(data.get("innate")) or source == "innate",
        )

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PreflightWarning:
    """A known bug pattern spotted in code *before* it runs.

    ``lesson_id`` is the lesson that knows this bug, or ``"innate:<rule>"`` for a built-in AST
    rule no lesson owns. Messages never contain line numbers (``line`` holds the location),
    so the same problem has the same message before and after an unrelated edit.
    """

    lesson_id: str
    message: str
    line: int | None = None
    severity: str = "medium"  # "high" | "medium" | "low"
    rule: str = ""  # the AST rule name, "regex", or "syntax_error"

    def short(self) -> str:
        where = f"line {self.line}" if self.line else "somewhere"
        return f"[{self.severity}] {where}: {self.message}"


# =========================================================================== AST rules
_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
_TRY_NODES = tuple(t for t in (ast.Try, getattr(ast, "TryStar", None)) if t is not None)
_MATCH = getattr(ast, "Match", None)


def _key(node: ast.AST) -> str:
    """Source text of a node, used to compare expressions (``items`` vs ``self.items``)."""
    try:
        return ast.unparse(node)
    except Exception:
        return ast.dump(node)


def _unparse(node: ast.AST, limit: int = 60) -> str:
    try:
        text = ast.unparse(node)
    except Exception:
        text = "..."
    return _shorten(text, limit)


def _parent_map(tree: ast.AST) -> dict:
    parents: dict = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    return parents


def _walk_no_scopes(node: ast.AST):
    """``node`` and its descendants, without entering nested functions, lambdas or classes."""
    stack = [node]
    while stack:
        cur = stack.pop()
        yield cur
        stack.extend(c for c in ast.iter_child_nodes(cur) if not isinstance(c, _SCOPE_NODES))


def _local_nodes(stmts: list):
    """Every node of a statement list (a function body), without entering nested scopes."""
    for stmt in stmts:
        if not isinstance(stmt, _SCOPE_NODES):
            yield from _walk_no_scopes(stmt)


def _unique(found: list) -> list:
    seen, out = set(), []
    for item in found:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


# --------------------------------------------------------------------------- mutable defaults
_MUTABLE_FACTORIES = frozenset({"list", "dict", "set", "bytearray", "defaultdict", "deque", "OrderedDict", "Counter"})


def _is_mutable_value(node: ast.AST) -> bool:
    if isinstance(node, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)):
        return True
    if isinstance(node, ast.Call):
        fn = node.func
        name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
        return name in _MUTABLE_FACTORIES
    return False


def _rule_mutable_default_arg(tree: ast.AST, code: str = "") -> list[tuple[int, str]]:
    """``def f(items=[])`` - the default list is created once and shared by every call."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        args = node.args
        positional = list(getattr(args, "posonlyargs", [])) + list(args.args)
        pairs = list(zip(positional[len(positional) - len(args.defaults) :], args.defaults))
        pairs += [(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None]
        fname = getattr(node, "name", "lambda")
        for arg, default in pairs:
            if _is_mutable_value(default):
                found.append((
                    getattr(default, "lineno", node.lineno),
                    f"mutable default argument `{arg.arg}={_unparse(default, 30)}` in {fname}() is shared by every call - "
                    f"use `{arg.arg}=None` and create a fresh one inside the function",
                ))
    return found


# --------------------------------------------------------------------------- bare except
def _rule_bare_except(tree: ast.AST, code: str = "") -> list[tuple[int, str]]:
    """``except:`` with no exception type."""
    return [
        (h.lineno, "bare `except:` also catches KeyboardInterrupt, SystemExit and real bugs - catch the specific exception (or at least `except Exception:`)")
        for h in ast.walk(tree)
        if isinstance(h, ast.ExceptHandler) and h.type is None
    ]


# --------------------------------------------------------------------------- changing a list while looping over it
_GROW_OR_SHRINK = frozenset({"append", "extend", "insert", "add", "remove", "pop", "popitem", "discard", "clear"})
_SHRINK_ONLY = frozenset({"remove", "pop", "popitem", "discard", "clear"})


def _loop_target(iter_node: ast.AST) -> tuple[str | None, bool]:
    """``(source text of the collection a for-loop walks over, shrink_only)``."""
    node, shrink_only = iter_node, False
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        name = node.func.id
        if name == "range" and 1 <= len(node.args) <= 2:  # for i in range(len(items)): ... items.pop(i)
            stop = node.args[-1]
            if isinstance(stop, ast.Call) and isinstance(stop.func, ast.Name) and stop.func.id == "len" and len(stop.args) == 1:
                node, shrink_only = stop.args[0], True
            else:
                return None, False
        elif name == "enumerate" and node.args:
            node = node.args[0]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("keys", "values", "items") and not node.args:
        node = node.func.value
    if isinstance(node, (ast.Name, ast.Attribute)):
        return _key(node), shrink_only
    return None, False


def _leaves_loop(stmt: ast.AST, inner_loop: bool) -> bool:
    if isinstance(stmt, (ast.Return, ast.Raise)):
        return True
    return isinstance(stmt, ast.Break) and not inner_loop


def _expr_mutations(node: ast.AST, key: str, methods: frozenset) -> list[tuple[int, str]]:
    found = []
    for sub in _walk_no_scopes(node):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr in methods and _key(sub.func.value) == key:
            found.append((sub.lineno, f"{key}.{sub.func.attr}()"))
    return found


def _block_mutations(stmts: list, key: str, methods: frozenset, protected: bool, inner_loop: bool) -> list[tuple[int, str]]:
    """Mutations of ``key`` in a loop body that are not followed by leaving the loop (break/return)."""
    found: list[tuple[int, str]] = []
    for idx, stmt in enumerate(stmts):
        safe = protected or any(_leaves_loop(s, inner_loop) for s in stmts[idx + 1 :])
        if isinstance(stmt, (ast.Return, ast.Raise) + _SCOPE_NODES):
            continue
        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            if not safe:
                found += _expr_mutations(stmt.test if isinstance(stmt, ast.While) else stmt.iter, key, methods)
            found += _block_mutations(stmt.body, key, methods, safe, True)
            found += _block_mutations(stmt.orelse, key, methods, safe, inner_loop)
            continue
        if isinstance(stmt, ast.If):
            if not safe:
                found += _expr_mutations(stmt.test, key, methods)
            found += _block_mutations(stmt.body, key, methods, safe, inner_loop)
            found += _block_mutations(stmt.orelse, key, methods, safe, inner_loop)
            continue
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            found += _block_mutations(stmt.body, key, methods, safe, inner_loop)
            continue
        if isinstance(stmt, _TRY_NODES):
            for body in [stmt.body, stmt.orelse, stmt.finalbody] + [h.body for h in stmt.handlers]:
                found += _block_mutations(body, key, methods, safe, inner_loop)
            continue
        if _MATCH is not None and isinstance(stmt, _MATCH):
            for case in stmt.cases:
                found += _block_mutations(case.body, key, methods, safe, inner_loop)
            continue
        if safe:
            continue
        if isinstance(stmt, ast.Delete):
            for target in stmt.targets:
                if isinstance(target, ast.Subscript) and _key(target.value) == key:
                    found.append((stmt.lineno, f"del {key}[...]"))
        found += _expr_mutations(stmt, key, methods)
    return found


def _rule_modify_list_while_iterating(tree: ast.AST, code: str = "") -> list[tuple[int, str]]:
    """``for x in items: items.remove(x)`` - skips elements, or never ends when appending."""
    found = []
    for loop in ast.walk(tree):
        if not isinstance(loop, (ast.For, ast.AsyncFor)):
            continue
        key, shrink_only = _loop_target(loop.iter)
        if not key:
            continue
        methods = _SHRINK_ONLY if shrink_only else _GROW_OR_SHRINK
        for line, what in _block_mutations(loop.body, key, methods, protected=False, inner_loop=False):
            found.append((
                line,
                f"`{what}` changes `{key}` while a for-loop is iterating over it - loop over a copy "
                f"(`for x in list({key}):`) or build a new list instead",
            ))
    return _unique(found)


# --------------------------------------------------------------------------- comparisons
def _is_identity_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return type(node.value) in (str, bytes, int, float, complex)  # bool/None/Ellipsis are fine with `is`
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)) and isinstance(node.operand, ast.Constant):
        return type(node.operand.value) in (int, float, complex)
    return isinstance(node, (ast.List, ast.Dict, ast.Set, ast.Tuple, ast.JoinedStr, ast.ListComp, ast.DictComp, ast.SetComp))


def _rule_is_literal_compare(tree: ast.AST, code: str = "") -> list[tuple[int, str]]:
    """``x is 5`` / ``s is "yes"`` - ``is`` compares identity, so this works only by accident."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left] + list(node.comparators)
        for i, op in enumerate(node.ops):
            if isinstance(op, (ast.Is, ast.IsNot)) and (_is_identity_literal(operands[i]) or _is_identity_literal(operands[i + 1])):
                better = "==" if isinstance(op, ast.Is) else "!="
                found.append((
                    node.lineno,
                    f"`{_unparse(node)}` uses `is`, which compares identity, not value - use `{better}` here (keep `is` for None, True and False)",
                ))
                break
    return found


def _rule_eq_none(tree: ast.AST, code: str = "") -> list[tuple[int, str]]:
    """``x == None`` - should be ``x is None``."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left] + list(node.comparators)
        for i, op in enumerate(node.ops):
            pair = (operands[i], operands[i + 1])
            if isinstance(op, (ast.Eq, ast.NotEq)) and any(isinstance(o, ast.Constant) and o.value is None for o in pair):
                better = "is None" if isinstance(op, ast.Eq) else "is not None"
                found.append((node.lineno, f"`{_unparse(node)}` compares with None using `==` - write `{better}` instead"))
                break
    return found


# --------------------------------------------------------------------------- shadowing built-ins
_SHADOWABLE = frozenset({
    "list", "dict", "str", "int", "float", "set", "tuple", "bool", "bytes", "frozenset", "complex",
    "id", "input", "sum", "max", "min", "len", "type", "range", "print", "open", "map", "filter", "zip",
    "sorted", "reversed", "enumerate", "iter", "next", "abs", "round", "any", "all", "format", "hash",
    "object", "dir", "vars", "help", "chr", "ord", "pow", "divmod", "slice", "super", "isinstance",
    "callable", "repr", "eval", "exec", "compile",
})
# Parameter names that shadow a built-in but are common and rarely harmful (``def get(self, id)``).
_PARAM_NAMES_OK = frozenset({"id", "type", "format", "hash", "filter", "input", "object", "dir", "vars", "help", "compile", "map"})
_BETTER_NAME = {
    "list": "items", "dict": "mapping", "str": "text", "int": "number", "float": "value", "set": "seen",
    "tuple": "pair", "bool": "flag", "bytes": "data", "id": "item_id", "input": "user_input", "sum": "total",
    "max": "largest", "min": "smallest", "len": "length", "type": "kind", "range": "span", "print": "show",
    "open": "is_open", "map": "mapping", "filter": "keep", "zip": "pairs", "sorted": "ordered",
    "next": "following", "iter": "iterator", "abs": "magnitude", "round": "rounded", "any": "found",
    "all": "every", "format": "fmt", "hash": "digest", "object": "obj", "dir": "folder", "vars": "variables",
    "chr": "char", "ord": "code_point",
}


def _rule_shadow_builtin(tree: ast.AST, code: str = "") -> list[tuple[int, str]]:
    """``list = [...]`` / ``sum = 0`` - hides the built-in, so a later ``list(...)`` call fails."""
    found: list[tuple[int, str]] = []
    seen: set = set()

    def flag(name: str, line: int, how: str) -> None:
        if name in _SHADOWABLE and (name, line) not in seen:
            seen.add((name, line))
            better = _BETTER_NAME.get(name, name + "_value")
            found.append((
                line,
                f"`{name}` {how} hides the built-in `{name}()` - a later `{name}(...)` call fails with "
                f"\"object is not callable\"; rename it, e.g. `{better}`",
            ))

    def check_args(args: ast.arguments, line: int) -> None:
        every = list(getattr(args, "posonlyargs", [])) + list(args.args) + list(args.kwonlyargs)
        every += [a for a in (args.vararg, args.kwarg) if a is not None]
        for a in every:
            if a.arg not in _PARAM_NAMES_OK:
                flag(a.arg, getattr(a, "lineno", line), "used as a parameter name")

    def visit(node: ast.AST, in_class: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not in_class:  # methods may be called sum/format/... - they live on the class
                    flag(child.name, child.lineno, "defined as a function")
                check_args(child.args, child.lineno)
                visit(child, False)
            elif isinstance(child, ast.Lambda):
                check_args(child.args, child.lineno)
                visit(child, False)
            elif isinstance(child, ast.ClassDef):
                flag(child.name, child.lineno, "used as a class name")
                visit(child, True)
            else:
                if not in_class:  # class attributes such as `id: int` in a dataclass are fine
                    if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                        flag(child.id, child.lineno, "assigned as a variable")
                    elif isinstance(child, ast.ExceptHandler) and child.name:
                        flag(child.name, child.lineno, "used as an exception name")
                    elif isinstance(child, (ast.Import, ast.ImportFrom)):
                        if not (isinstance(child, ast.ImportFrom) and child.module in ("builtins", "__future__")):
                            for alias in child.names:
                                if alias.name != "*":
                                    flag(alias.asname or alias.name.split(".")[0], child.lineno, "imported")
                visit(child, in_class)

    visit(tree, False)
    return found


# --------------------------------------------------------------------------- files that are never closed
_FILE_MODULES = frozenset({"io", "codecs", "gzip", "bz2", "lzma"})


def _is_open_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    fn = node.func
    if isinstance(fn, ast.Name):
        return fn.id == "open"
    return isinstance(fn, ast.Attribute) and fn.attr == "open" and isinstance(fn.value, ast.Name) and fn.value.id in _FILE_MODULES


def _rule_open_without_with(tree: ast.AST, code: str = "") -> list[tuple[int, str]]:
    """``f = open(p)`` that is never closed (and ``open(p).read()``); ``with open(...)`` is fine."""
    parents = _parent_map(tree)
    managed: set = set()  # ids of expressions handed to a with-statement or an ExitStack
    closed: set = set()  # source text of things that get .close()d or used as a context manager
    for node in ast.walk(tree):
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                managed.add(id(item.context_expr))
                closed.add(_key(item.context_expr))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "close":
                closed.add(_key(node.func.value))
            elif node.func.attr in ("enter_context", "callback", "push"):
                managed.update(id(a) for a in node.args)
    found = []
    for node in ast.walk(tree):
        if not _is_open_call(node):
            continue
        anc, inside = node, False
        while anc is not None:
            if id(anc) in managed:
                inside = True
                break
            if isinstance(anc, ast.stmt):
                break
            anc = parents.get(id(anc))
        if inside:
            continue
        parent = parents.get(id(node))
        if isinstance(parent, (ast.Return, ast.Yield, ast.YieldFrom)):
            continue  # handed to the caller, who must close it
        target_node = None
        if isinstance(parent, ast.Assign) and len(parent.targets) == 1 and parent.value is node:
            target_node = parent.targets[0]
        elif isinstance(parent, (ast.AnnAssign, ast.NamedExpr)) and parent.value is node:
            target_node = parent.target
        if target_node is not None:
            target = _key(target_node)
            if target in closed:
                continue
            as_name = target if target.isidentifier() else "f"
            message = f"`{_shorten(target, 30)} = open(...)` is never closed - use `with open(...) as {as_name}:` so it is closed even when an error happens"
        else:
            message = "a file opened here is never closed - use `with open(...) as f:` so it is closed (and flushed) even when an error happens"
        found.append((node.lineno, message))
    return found


# --------------------------------------------------------------------------- dividing by len() of something maybe empty
_ZERO_DIVISION_CATCHERS = frozenset({"ZeroDivisionError", "ArithmeticError", "Exception", "BaseException"})


def _catches_zero_division(handler_type: ast.AST | None) -> bool:
    if handler_type is None:
        return True
    names = handler_type.elts if isinstance(handler_type, ast.Tuple) else [handler_type]
    for node in names:
        name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
        if name in _ZERO_DIVISION_CATCHERS:
            return True
    return False


def _mentions(node: ast.AST, target: str) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Name, ast.Attribute, ast.Subscript)) and _key(sub) == target:
            return True
    return False


def _division_is_guarded(node: ast.AST, target: str, tree: ast.AST, parents: dict) -> bool:
    child, cur, scope = node, parents.get(id(node)), tree
    while cur is not None:
        if isinstance(cur, (ast.If, ast.While, ast.IfExp)) and _mentions(cur.test, target):
            return True
        if isinstance(cur, ast.BoolOp):  # `xs and sum(xs) / len(xs)`
            pos = next((i for i, v in enumerate(cur.values) if v is child), 0)
            if any(_mentions(v, target) for v in cur.values[:pos]):
                return True
        if isinstance(cur, _TRY_NODES) and any(s is child for s in cur.body) and any(_catches_zero_division(h.type) for h in cur.handlers):
            return True
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            scope = cur
            break
        child, cur = cur, parents.get(id(cur))
    body = scope.body if isinstance(getattr(scope, "body", None), list) else []
    for sub in _local_nodes(body):  # an earlier `if not xs: return 0` / `assert xs`
        if isinstance(sub, (ast.If, ast.While, ast.Assert)) and getattr(sub, "lineno", 0) <= node.lineno and _mentions(sub.test, target):
            return True
    return False


def _rule_division_by_len_without_check(tree: ast.AST, code: str = "") -> list[tuple[int, str]]:
    """``sum(xs) / len(xs)`` with no check that ``xs`` is non-empty."""
    parents = _parent_map(tree)
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod))):
            continue
        den = node.right
        if not (isinstance(den, ast.Call) and isinstance(den.func, ast.Name) and den.func.id == "len" and len(den.args) == 1 and not den.keywords):
            continue
        arg = den.args[0]
        if not isinstance(arg, (ast.Name, ast.Attribute, ast.Subscript)):
            continue
        if _division_is_guarded(node, _key(arg), tree, parents):
            continue
        shown = _unparse(arg, 30)
        found.append((
            node.lineno,
            f"`{_unparse(node, 50)}` raises ZeroDivisionError when `{shown}` is empty - check `if not {shown}:` first and return a sensible default",
        ))
    return found


# --------------------------------------------------------------------------- returning a value on only some paths
_EXIT_CALLS = frozenset({"exit", "quit", "sys.exit", "os._exit", "os.abort"})


def _has_break(stmts: list) -> bool:
    stack = list(stmts)
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.Break):
            return True
        if isinstance(cur, (ast.For, ast.AsyncFor, ast.While) + _SCOPE_NODES):
            continue  # a break in there belongs to that inner loop
        stack.extend(ast.iter_child_nodes(cur))
    return False


def _always_exits(stmts: list) -> bool:
    return any(_stmt_exits(s) for s in stmts)


def _stmt_exits(stmt: ast.AST) -> bool:
    if isinstance(stmt, (ast.Return, ast.Raise)):
        return True
    if isinstance(stmt, ast.Assert) and isinstance(stmt.test, ast.Constant) and not stmt.test.value:
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and _key(stmt.value.func) in _EXIT_CALLS:
        return True
    if isinstance(stmt, ast.If):
        return _always_exits(stmt.body) and _always_exits(stmt.orelse)
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        return _always_exits(stmt.body)
    if isinstance(stmt, _TRY_NODES):
        if stmt.finalbody and _always_exits(stmt.finalbody):
            return True
        normal = _always_exits(stmt.body) or (bool(stmt.orelse) and _always_exits(stmt.orelse))
        return normal and all(_always_exits(h.body) for h in stmt.handlers)
    if isinstance(stmt, ast.While):
        return isinstance(stmt.test, ast.Constant) and bool(stmt.test.value) and not _has_break(stmt.body)
    if _MATCH is not None and isinstance(stmt, _MATCH):
        catch_all = any(isinstance(c.pattern, ast.MatchAs) and c.pattern.pattern is None and c.guard is None for c in stmt.cases)
        return catch_all and all(_always_exits(c.body) for c in stmt.cases)
    return False


def _rule_missing_return_in_branch(tree: ast.AST, code: str = "") -> list[tuple[int, str]]:
    """A function that returns a value on some paths but can fall off its end (returning None)."""
    found = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes = list(_local_nodes(fn.body))
        if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in nodes):
            continue
        valued = any(
            isinstance(n, ast.Return) and n.value is not None and not (isinstance(n.value, ast.Constant) and n.value.value is None)
            for n in nodes
        )
        if valued and not _always_exits(fn.body):
            found.append((fn.lineno, f"{fn.name}() returns a value on some paths but can reach its end and return None - add a final `return` (or raise an error)"))
    return found


AST_RULES: dict[str, Callable[[ast.AST, str], list[tuple[int, str]]]] = {
    "mutable_default_arg": _rule_mutable_default_arg,
    "bare_except": _rule_bare_except,
    "modify_list_while_iterating": _rule_modify_list_while_iterating,
    "is_literal_compare": _rule_is_literal_compare,
    "eq_none": _rule_eq_none,
    "shadow_builtin": _rule_shadow_builtin,
    "open_without_with": _rule_open_without_with,
    "division_by_len_without_check": _rule_division_by_len_without_check,
    "missing_return_in_branch": _rule_missing_return_in_branch,
}
"""Built-in static checks, written from scratch on Python's ``ast``. Each takes ``(tree, code)``
and returns ``[(line, message)]``."""

RULE_SEVERITY: dict[str, str] = {
    "mutable_default_arg": "high",
    "bare_except": "medium",
    "modify_list_while_iterating": "high",
    "is_literal_compare": "high",
    "eq_none": "low",
    "shadow_builtin": "medium",
    "open_without_with": "medium",
    "division_by_len_without_check": "medium",
    "missing_return_in_branch": "low",
}
"""How serious each rule's finding is. The coder fixes "high" and "medium" before running."""

# Errors each rule can explain - used to attach a rule to a freshly learned lesson.
_RULE_ERRORS: dict[str, tuple] = {
    "division_by_len_without_check": ("ZeroDivisionError",),
    "shadow_builtin": ("TypeError",),
    "modify_list_while_iterating": ("RuntimeError", "IndexError", "AssertionError", "TimeoutError", "MemoryError"),
    "mutable_default_arg": ("AssertionError",),
    "missing_return_in_branch": ("TypeError", "AttributeError", "AssertionError"),
    "open_without_with": ("AssertionError", "FileNotFoundError", "PermissionError", "ValueError"),
    "is_literal_compare": ("AssertionError",),
    "eq_none": (),
    "bare_except": (),
}


def _run_rules(code: str) -> dict[str, list[tuple[int, str]]]:
    """All AST rules on ``code`` (``{}`` if it does not parse)."""
    try:
        tree = ast.parse(code or "")
    except (SyntaxError, ValueError, TypeError, RecursionError, MemoryError):
        return {}
    results = {}
    for name, rule in AST_RULES.items():
        try:
            results[name] = list(rule(tree, code) or [])
        except Exception:  # a buggy rule must never break learning
            results[name] = []
    return results


# =========================================================================== innate lessons
def _innate(key: str, text: str, *, check: dict | None, bad: str, good: str, error_type: str = "", example: str = "") -> dict:
    return {
        "key": key,
        "text": text,
        "error_type": error_type,
        "signature": make_signature(error_type, example) if error_type and example else "",
        "tags": ["python"],
        "check": check,
        "bad": bad,
        "good": good,
        "source": "innate",
        "strength": 0.4,
    }


INNATE_LESSONS: list[dict] = [
    _innate(
        "mutable_default_arg",
        "Never use a mutable default argument such as `def add(item, items=[])` - the same list is shared by every call. "
        "Default to `None` and create a new list inside the function.",
        check={"kind": "ast", "rule": "mutable_default_arg"},
        bad="def add(item, items=[]):\n    items.append(item)\n    return items",
        good="def add(item, items=None):\n    if items is None:\n        items = []\n    items.append(item)\n    return items",
    ),
    _innate(
        "bare_except",
        "Never write a bare `except:` - it also swallows KeyboardInterrupt, SystemExit and real bugs. "
        "Catch the specific exception you expect, e.g. `except ValueError:`.",
        check={"kind": "ast", "rule": "bare_except"},
        bad="try:\n    n = int(text)\nexcept:\n    n = 0",
        good="try:\n    n = int(text)\nexcept ValueError:\n    n = 0",
    ),
    _innate(
        "modify_list_while_iterating",
        "Never add or remove items of a list, dict or set while looping over it - loop over a copy "
        "(`for x in list(items):`) or build a new list with a comprehension.",
        check={"kind": "ast", "rule": "modify_list_while_iterating"},
        bad="for n in numbers:\n    if n < 0:\n        numbers.remove(n)",
        good="numbers = [n for n in numbers if n >= 0]",
        error_type="RuntimeError",
        example="dictionary changed size during iteration",
    ),
    _innate(
        "is_literal_compare",
        "Never use `is` to compare with a number or a string (`x is 5`) - `is` checks identity, not value. "
        "Use `==`, and keep `is` for `None`, `True` and `False`.",
        check={"kind": "ast", "rule": "is_literal_compare"},
        bad="if answer is \"yes\":\n    proceed()",
        good="if answer == \"yes\":\n    proceed()",
    ),
    _innate(
        "eq_none",
        "Check for None with `is None` / `is not None`, never with `== None`.",
        check={"kind": "ast", "rule": "eq_none"},
        bad="if result == None:\n    return default",
        good="if result is None:\n    return default",
    ),
    _innate(
        "shadow_builtin",
        "Never name a variable after a built-in such as `list`, `dict`, `str`, `sum`, `max`, `id` or `input` - it hides the "
        "built-in and later calls fail with \"'list' object is not callable\". Use names like `items` or `total`.",
        check={"kind": "ast", "rule": "shadow_builtin"},
        bad="list = [3, 1, 2]\nordered = sorted(list)\ncopy = list(ordered)",
        good="items = [3, 1, 2]\nordered = sorted(items)\ncopy = list(ordered)",
        error_type="TypeError",
        example="'list' object is not callable",
    ),
    _innate(
        "open_without_with",
        "Always open files with `with open(path) as f:` so they are closed (and flushed) even when an error happens.",
        check={"kind": "ast", "rule": "open_without_with"},
        bad="f = open(path, \"w\")\nf.write(text)",
        good="with open(path, \"w\") as f:\n    f.write(text)",
    ),
    _innate(
        "division_by_len_without_check",
        "Check for an empty list before dividing by its length - `sum(xs) / len(xs)` raises ZeroDivisionError "
        "when `xs` is empty.",
        check={"kind": "ast", "rule": "division_by_len_without_check"},
        bad="def average(xs):\n    return sum(xs) / len(xs)",
        good="def average(xs):\n    if not xs:\n        return 0\n    return sum(xs) / len(xs)",
        error_type="ZeroDivisionError",
        example="division by zero",
    ),
    _innate(
        "missing_return_in_branch",
        "Make sure every path through a function returns a value - falling off the end returns None, which crashes later "
        "with errors like \"'NoneType' object is not subscriptable\".",
        check={"kind": "ast", "rule": "missing_return_in_branch"},
        bad="def sign(n):\n    if n > 0:\n        return 1\n    elif n < 0:\n        return -1",
        good="def sign(n):\n    if n > 0:\n        return 1\n    if n < 0:\n        return -1\n    return 0",
        error_type="TypeError",
    ),
    _innate(
        "index_past_end",
        "Remember that indexes run from 0 to `len(x) - 1`: `x[len(x)]` is always out of range. Use `x[-1]` for the last item "
        "and check that the list is not empty first.",
        check={"kind": "regex", "pattern": r"\[\s*len\(\s*[A-Za-z_][\w.]*\s*\)\s*\]", "severity": "high"},
        bad="last = items[len(items)]",
        good="last = items[-1] if items else None",
        error_type="IndexError",
        example="list index out of range",
    ),
    _innate(
        "dict_get",
        "Read dictionary keys that might be missing with `d.get(key, default)` or check `if key in d:` first - "
        "`d[key]` raises KeyError.",
        check=None,
        bad="count = counts[word]\ncounts[word] = count + 1",
        good="counts[word] = counts.get(word, 0) + 1",
        error_type="KeyError",
        example="'word'",
    ),
    _innate(
        "inplace_returns_none",
        "Never assign the result of an in-place list method: `items = items.sort()` (or `.append()`, `.reverse()`) sets "
        "`items` to None. Call the method on its own line, or use `sorted(items)`.",
        check={"kind": "regex", "pattern": r"(?<![=!<>])=\s*[A-Za-z_][\w.]*\.(?:sort|append|extend|reverse|insert|remove|clear)\("},
        bad="scores = scores.sort()",
        good="scores.sort()",
        error_type="AttributeError",
    ),
]
"""Classic Python pitfalls every BugBrain starts with (seeded once into memory, marked innate)."""


# =========================================================================== lesson templates (no brain needed)
_RAW_NAME = re.compile(r"(?:name|attribute|variable|named|argument:?)\s+'([^']+)'")
_RAW_TYPE = re.compile(r"^'([^']+)' object")
_RAW_MODULE = re.compile(r"^module '([^']+)'")
_STDLIB = frozenset(getattr(sys, "stdlib_module_names", ()))
_TEMPLATE_FAMILY = {
    "ModuleNotFoundError": "ImportError",
    "TabError": "IndentationError",
    "IsADirectoryError": "OSError",
    "NotADirectoryError": "OSError",
    "PermissionError": "OSError",
    "UnicodeDecodeError": "UnicodeError",
    "UnicodeEncodeError": "UnicodeError",
}


def _template_lesson(error: ErrorInfo) -> str:
    """A ready-made lesson for an error type - used when there is no brain (or it gave garbage)."""
    kind = error.error_type or "Error"
    family = _TEMPLATE_FAMILY.get(kind, kind)
    raw = " ".join(_as_str(error.message).split())
    msg = _shorten(raw, 100)
    name_match = _RAW_NAME.search(raw)
    name = name_match.group(1) if name_match else ""
    line = _shorten(error.line_text, 80)
    if family == "NameError":
        if name and name in _STDLIB:
            return f"Import the `{name}` module (`import {name}`) at the top before using it."
        if name:
            return f"Define or import '{name}' before using it - check the spelling and the imports."
        return "Define or import every name before using it - check the spelling and the imports."
    if family == "UnboundLocalError":
        who = f"'{name}'" if name else "a local variable"
        return f"Assign {who} before reading it inside the function (or pass it in as a parameter) - a later assignment makes it local."
    if family == "AttributeError":
        attr = f"`.{name}`" if name else "that attribute"
        if "NoneType" in raw:
            return (f"Check for None before using a result - a function without `return` (or list.sort()/.append()) gives None; "
                    f"last time {attr} was used on None.")
        module = _RAW_MODULE.search(raw)
        if module:
            return f"Check the real API of the `{module.group(1)}` module before calling {attr} - it does not exist there."
        typ = _RAW_TYPE.search(raw)
        on = f" on a `{typ.group(1)}`" if typ else ""
        return f"Check that an object really has {attr}{on} before using it - look up the right method name for its type."
    if family == "KeyError":
        return f"Read dictionary keys that may be missing with `.get(key, default)` or check `key in d` first (key {msg or '?'} was missing)."
    if family == "IndexError":
        return f"Check the length before indexing - valid indexes are 0..len(x)-1 and an empty list has no [0] ({msg or 'index out of range'})."
    if family == "ZeroDivisionError":
        return "Check that a divisor can't be zero before dividing - handle empty lists and zero counts first (e.g. `if not xs: return 0`)."
    if family == "TypeError":
        if "not callable" in raw:
            return f"Don't reuse a function or built-in name for a variable - calling it later fails ({msg})."
        if "NoneType" in raw:
            return f"Check for None before using a value - a function that falls off its end returns None ({msg})."
        if "concatenate" in raw or "unsupported operand" in raw:
            return f"Convert values to the same type before combining them, e.g. `str(n)` or `int(text)` ({msg})."
        if "argument" in raw:
            return f"Call functions with exactly the parameters they define - check the signature first ({msg})."
        if "not subscriptable" in raw or "not iterable" in raw:
            return f"Only index or loop over real collections - check the value is not None or a number first ({msg})."
        if "unhashable" in raw:
            return f"Use only immutable values (str, int, tuple) as dict keys or set items ({msg})."
        return f"Check the types of the values you pass and combine ({msg or 'TypeError'})."
    if family == "ValueError":
        if "unpack" in raw:
            return f"Make the number of variables match the number of values when unpacking ({msg})."
        if "invalid literal" in raw or "could not convert" in raw:
            return f"Validate text before converting it to a number (strip it, check it, or catch ValueError) ({msg})."
        return f"Validate input values before using them ({msg or 'ValueError'})."
    if family == "AssertionError":
        if line:
            extra = f" It failed with: {msg}." if msg else ""
            return (f"Handle the case that `{line}` checks - re-read the task for edge cases (empty input, zero, negatives, "
                    f"duplicates) before writing the logic.{extra}")
        return "Re-read the task and handle every case its tests check (empty input, zero, negatives, duplicates) before writing the logic."
    if family == "SyntaxError":
        return f"Check the syntax before running - close every bracket and quote and end if/for/def/class lines with ':' ({msg or 'invalid syntax'})."
    if family == "IndentationError":
        return f"Indent consistently with 4 spaces (never mix tabs and spaces) and indent every block after a ':' ({msg or 'bad indentation'})."
    if family == "RecursionError":
        return "Give every recursive function a base case that is always reached, or use a loop instead."
    if family == "TimeoutError":
        return "Make sure every loop ends (update the loop variable or break out) and never call input() in code that runs unattended - the program never finished."
    if family == "ImportError":
        return f"Only import modules that exist and are installed - check the name, `pip install` it first, or use the standard library ({msg})."
    if family == "FileNotFoundError":
        return f"Check that a file exists (os.path.exists) or create it before opening it, and build paths with os.path.join ({msg})."
    if family == "OSError":
        return f"Check file paths and permissions before reading or writing files ({msg or kind})."
    if family == "RuntimeError" and "changed size during iteration" in raw:
        return "Never add or remove keys of a dict or set while looping over it - loop over a copy such as `list(d)` instead."
    if family == "StopIteration":
        return "Pass a default to `next(iterator, default)` when the iterator might be empty."
    if family == "JSONDecodeError":
        return f"Check that text is valid, non-empty JSON before calling json.loads() ({msg})."
    if family == "UnicodeError":
        return "Open text files with an explicit `encoding='utf-8'` (and errors='replace' for messy data)."
    if family == "OverflowError":
        return f"Watch out for numbers that grow too large - use integers or limit the range ({msg})."
    if family == "MemoryError":
        return "Process big data in chunks instead of building huge lists in memory."
    where = f" - check `{line}` and the values it uses" if line else " - check the values involved before this step"
    return f"Avoid {kind}{': ' + msg if msg else ''}{where}."


# =========================================================================== diffs and regex helpers
_MAX_LINE = 400  # regexes only ever see this much of a line (protects against slow patterns)
_MAX_WARNINGS = 40
# a group containing a quantifier that is itself quantified, e.g. (a+)+ or (\w+\s?)* - classic catastrophic backtracking
_NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*}](?:[^()\\]|\\.)*\)\s*(?:[+*]|\{\d*,?\d*\})")


def _safe_regex(pattern: Any) -> re.Pattern | None:
    """Compile a learned regex if it is short, valid and not prone to catastrophic backtracking."""
    if not isinstance(pattern, str):
        return None
    pattern = pattern.strip()
    if not pattern or len(pattern) > 300 or _NESTED_QUANTIFIER.search(pattern):
        return None
    try:
        return re.compile(pattern)
    except (re.error, RecursionError, OverflowError, ValueError, TypeError):
        return None


def _any_line_matches(rx: re.Pattern, text: str) -> bool:
    return any(rx.search(line[:_MAX_LINE]) for line in _as_str(text).splitlines())


def _same_code(a: str, b: str) -> bool:
    def norm(s: str) -> list:
        return [line.rstrip() for line in _as_str(s).strip("\n").splitlines()]

    return norm(a) == norm(b)


def _diff_details(bad: str, good: str, context: int = 1, max_lines: int = 12) -> dict:
    """Snippets around the change, the changed buggy lines, and which buggy lines the fix touched."""
    bad_lines, good_lines = bad.splitlines(), good.splitlines()
    ops = [op for op in difflib.SequenceMatcher(None, bad_lines, good_lines, autojunk=False).get_opcodes() if op[0] != "equal"]
    if not ops:
        return {"bad": "", "good": "", "changed_bad": [], "touched": set()}
    i1, i2 = max(0, ops[0][1] - context), min(len(bad_lines), ops[-1][2] + context)
    j1, j2 = max(0, ops[0][3] - context), min(len(good_lines), ops[-1][4] + context)
    touched: set = set()
    changed_bad: list = []
    for _tag, a1, a2, _b1, _b2 in ops:
        if a2 > a1:
            touched.update(range(a1 + 1, a2 + 1))
            changed_bad.extend(bad_lines[a1:a2])
        else:  # an insertion between buggy lines a1 and a1 + 1 (1-based)
            touched.update({a1, a1 + 1})
    return {
        "bad": textwrap.dedent("\n".join(bad_lines[i1 : min(i2, i1 + max_lines)])).strip("\n"),
        "good": textwrap.dedent("\n".join(good_lines[j1 : min(j2, j1 + max_lines)])).strip("\n"),
        "changed_bad": changed_bad,
        "touched": touched,
    }


def _diff_text(bad: str, good: str, limit: int = 40) -> str:
    lines = list(difflib.unified_diff(bad.splitlines(), good.splitlines(), "buggy.py", "fixed.py", n=2, lineterm=""))
    if len(lines) > limit:
        lines = lines[:limit] + [f"... ({len(lines) - limit} more diff lines)"]
    return "\n".join(lines)


def _diff_summary(bad: str, good: str) -> str:
    """A one-sentence description of a fix, made from the diff alone."""
    bad_lines, good_lines = bad.splitlines(), good.splitlines()
    parts = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, bad_lines, good_lines, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        old = [x.strip() for x in bad_lines[i1:i2] if x.strip()]
        new = [x.strip() for x in good_lines[j1:j2] if x.strip()]
        if old and new:
            parts.append(f"changed `{_shorten(old[0], 60)}` to `{_shorten(new[0], 60)}`")
        elif new:
            parts.append(f"added `{_shorten(new[0], 60)}`")
        elif old:
            parts.append(f"removed `{_shorten(old[0], 60)}`")
    if not parts:
        return "Fixed the indentation/whitespace."
    text = "; ".join(parts[:2]) + (f" (+{len(parts) - 2} more changes)" if len(parts) > 2 else "")
    return text[0].upper() + text[1:] + "."


def _derive_ast_rule(error: ErrorInfo, bad: str, good: str, touched: set) -> str | None:
    """An AST rule that fires on the buggy code but not on the fixed code, near what the fix changed."""
    bad_hits, good_hits = _run_rules(bad), _run_rules(good)
    for rule, hits in bad_hits.items():
        if len(hits) <= len(good_hits.get(rule, [])):
            continue
        near_fix = any(line in touched for line, _ in hits)
        if near_fix or error.error_type in _RULE_ERRORS.get(rule, ()):
            return rule
    return None


def _merge_checks(old: dict | None, new: dict | None, good_texts: list) -> dict | None:
    """Keep one check per lesson; two learned regexes are combined when the union stays safe."""
    if not new:
        return old
    if not old:
        return new
    if old == new or old.get("kind") != "regex" or new.get("kind") != "regex":
        return old
    combined = f"(?:{old.get('pattern')})|(?:{new.get('pattern')})"
    rx = _safe_regex(combined)
    if rx is None or any(_any_line_matches(rx, g) for g in good_texts if g):
        return old
    return {**old, "pattern": combined}


def _sanitize_check(check: Any) -> dict | None:
    """A valid ``{"kind": "ast", "rule": ...}`` / ``{"kind": "regex", "pattern": ...}`` check, or None."""
    if not isinstance(check, dict):
        return None
    kind = _as_str(check.get("kind")).strip().lower()
    out: dict | None = None
    if kind == "ast" and check.get("rule") in AST_RULES:
        out = {"kind": "ast", "rule": check["rule"]}
    elif kind == "regex" and _safe_regex(check.get("pattern")) is not None:
        out = {"kind": "regex", "pattern": check["pattern"].strip()}
        message = check.get("message")
        if isinstance(message, str) and message.strip():
            out["message"] = _shorten(message, 200)
    if out is not None and check.get("severity") in _SEV_RANK:
        out["severity"] = check["severity"]
    return out


_LEADING_JUNK = re.compile(r"^(?:[-*\u2022>#]+\s*|\d+[.)]\s+|(?:lesson|rule)\s*[:\-]\s*)+", re.I)
_SOFT_START = re.compile(r"^(?:you|i|we)\s+(?:should|must|need to)\s+", re.I)


def _clean_sentence(text: Any, limit: int = 320) -> str:
    """Tidy a model-written lesson: no bullets/quotes/"Lesson:" prefixes, capitalised, at most ~2 sentences."""
    text = " ".join(_as_str(text).split())
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'`":
        text = text[1:-1].strip()
    text = _SOFT_START.sub("", _LEADING_JUNK.sub("", text)).strip()
    if text:
        text = text[0].upper() + text[1:]
    if len(text) > limit:
        cut = text[:limit]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        text = cut[: end + 1] if end >= 40 else cut.rstrip() + "..."
    return text


def _parse_brain_lesson(value: Any) -> dict | None:
    """Pull {"lesson", "fix_summary", "regex"} out of whatever JSON the brain produced."""
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, dict)), None)
    if not isinstance(value, dict):
        return None
    lesson = value.get("lesson") or value.get("text") or value.get("rule")
    if isinstance(lesson, dict):
        lesson = lesson.get("text") or lesson.get("lesson")
    if isinstance(lesson, list):
        lesson = " ".join(_as_str(x) for x in lesson)
    if not isinstance(lesson, str):
        return None
    lesson = _clean_sentence(lesson)
    if len(lesson) < 8 or not re.search(r"[A-Za-z]{3}", lesson):
        return None
    fix = value.get("fix_summary") or value.get("fix") or ""
    regex = value.get("regex") or value.get("pattern") or ""
    return {
        "lesson": lesson,
        "fix_summary": _clean_sentence(fix, 240) if isinstance(fix, (str, int, float)) else "",
        "regex": regex.strip() if isinstance(regex, str) else "",
    }


_LESSON_SYSTEM = (
    "You are the part of an AI programmer that learns from its own bugs. You turn one fixed bug into a short, "
    "reusable lesson for its future self. Reply with a single JSON object and nothing else."
)


def _lesson_prompt(task: str, error: ErrorInfo, diff: str) -> str:
    failing = f"FAILING LINE: {error.line_text}\n" if error.line_text else ""
    return (
        "A bug was just fixed. Write the lesson that stops this mistake from happening again on similar projects.\n\n"
        f"TASK: {truncate(task, 600, 150)}\n"
        f"ERROR: {error.short()}\n"
        f"{failing}"
        f"\nCHANGES (unified diff, buggy -> fixed):\n{diff}\n\n"
        "Reply with ONLY this JSON object:\n"
        '{"lesson": "one or two sentences that start with an imperative such as Always, Never, Check or Use - general enough '
        'to help on similar projects, concrete enough to act on",\n'
        ' "fix_summary": "one short sentence saying what the fix changed",\n'
        ' "regex": "an optional Python regular expression that matches the buggy line but NOT the fixed code, or an empty string"}'
    )


# =========================================================================== BugBrain
class BugBrain:
    """Learns a lesson from every fixed bug and checks new code against everything it has learned.

    ``memory`` stores the lessons (kind ``"lesson"``). ``brain`` (optional) writes lessons in its
    own words; ``emotions`` (optional, duck-typed: ``feel``, ``salience``, ``behavior``) lets the AI
    feel its mistakes. ``seed_innate`` adds the classic Python pitfalls once.
    """

    def __init__(
        self,
        memory: MemoryStore | None,
        brain: "Brain | None" = None,
        emotions: Any = None,
        log: LogFn | None = None,
        seed_innate: bool = True,
    ):
        self.memory = memory if memory is not None else MemoryStore(None)
        self.brain = brain
        self.emotions = emotions
        self.log = ensure_log(log)
        self.cases: dict[str, dict] = {}
        self.max_cases = 200
        self._lock = threading.RLock()
        self._rx_cache: dict[str, re.Pattern | None] = {}
        if seed_innate:
            self.seed_innate()

    # ------------------------------------------------------------------ setup
    def seed_innate(self) -> int:
        """Store ``INNATE_LESSONS`` once (idempotent: lessons are matched by their ``innate_key``).

        Returns how many lessons were added. A seed whose text was improved in a newer TritMind
        version is updated in place, keeping its counters.
        """
        added = 0
        with self._lock:
            existing: dict[str, MemoryItem] = {}
            for item in self.memory.all("lesson"):
                data = item.data if isinstance(item.data, dict) else {}
                if data.get("innate") and data.get("innate_key"):
                    existing[str(data["innate_key"])] = item
            for seed in INNATE_LESSONS:
                key = seed["key"]
                item = existing.get(key)
                if item is not None:
                    if item.text != seed["text"]:
                        self.memory.update(item.id, text=seed["text"], data={"check": seed["check"], "signature": seed["signature"]})
                    continue
                data = {
                    "signature": seed["signature"],
                    "error_type": seed["error_type"],
                    "fix_summary": "",
                    "times_seen": 0,
                    "times_prevented": 0,
                    "check": seed["check"],
                    "bad": seed["bad"],
                    "good": seed["good"],
                    "innate": True,
                    "innate_key": key,
                    "origin": "innate",
                }
                self.memory.add("lesson", seed["text"], data=data, tags=list(seed["tags"]), strength=seed["strength"],
                                salience=0.0, source="innate", dedupe=False)
                added += 1
        if added:
            self.log(WHO, f"seeded {added} classic Python pitfalls into my memory", "memory")
        return added

    # ------------------------------------------------------------------ collaborators (all optional)
    def _feel(self, event: str, intensity: float = 1.0) -> None:
        if not self.emotions:
            return
        try:
            self.emotions.feel(event, intensity)
        except Exception as exc:  # feelings must never break learning
            self.log(WHO, f"(couldn't feel {event!r}: {exc})", "warn")

    def _emotional_salience(self) -> float:
        if not self.emotions:
            return 0.0
        try:
            return max(0.0, min(1.0, float(self.emotions.salience())))
        except Exception:
            return 0.0

    def _behavior_flag(self, name: str) -> bool:
        if not self.emotions:
            return False
        try:
            return bool(getattr(self.emotions.behavior(), name, False))
        except Exception:
            return False

    # ------------------------------------------------------------------ reading lessons
    def all_lessons(self) -> list[Lesson]:
        """Every lesson in memory, oldest first."""
        return [Lesson.from_item(item) for item in self.memory.all("lesson")]

    def get_lesson(self, lesson_id: str) -> Lesson | None:
        item = self.memory.get(lesson_id) if isinstance(lesson_id, str) else None
        return Lesson.from_item(item) if item is not None and item.kind == "lesson" else None

    def forget(self, lesson_id: str) -> bool:
        """Delete a lesson (an innate one comes back the next time BugBrain starts)."""
        item = self.memory.get(lesson_id) if isinstance(lesson_id, str) else None
        if item is None or item.kind != "lesson":
            return False
        return self.memory.delete(lesson_id)

    def lessons_for(self, task: str, code: str = "", tags: list[str] | None = None, k: int = 5) -> list[Lesson]:
        """The lessons most relevant to a new task (and optionally its code), best first.

        Searches lesson memories with the task, the code and the project tags (default:
        ``detect_tags(task, code)``), so lessons from the same *kind* of project rank higher.
        When the emotions ask to consult memory more (e.g. the AI is frustrated), ``k`` grows by 3.
        Only one lesson per error signature is returned (a learned one beats an innate one).
        """
        task, code = _as_str(task), _as_str(code)
        if tags is None:
            tags = detect_tags(task, code)
        tags = [str(t) for t in tags if t]
        k = max(1, _as_int(k, 5))
        if self._behavior_flag("consult_memory_more"):
            k += 3
        query_tags = " ".join(t for t in tags if t != "python")
        query = "\n".join(x for x in (task, query_tags, truncate(code, 6000, 1500) if code else "") if x)
        if not query.strip():
            return []
        try:
            hits = self.memory.search(query, kind="lesson", tags=tags, k=k * 3 + 5)
        except Exception as exc:
            self.log(WHO, f"lesson search failed: {exc}", "warn")
            return []
        if not hits:
            return []
        top = hits[0][1]
        chosen: list[Lesson] = []
        for item, score in hits:
            if top > 0 and score < 0.1 * top:
                continue
            lesson = Lesson.from_item(item)
            twin = next(
                (i for i, other in enumerate(chosen)
                 if (lesson.signature and other.signature == lesson.signature) or similarity(lesson.text, other.text) >= 0.9),
                None,
            )
            if twin is not None:
                if chosen[twin].innate and not lesson.innate:
                    chosen[twin] = lesson  # own experience beats the textbook
                continue
            if len(chosen) < k:
                chosen.append(lesson)
        return chosen

    @staticmethod
    def _provenance(lesson: Lesson) -> str:
        parts = []
        if lesson.times_seen >= 1:
            parts.append(f"seen {lesson.times_seen} time{'s' if lesson.times_seen != 1 else ''}")
        elif lesson.innate:
            parts.append("classic Python pitfall")
        else:
            parts.append({"user": "taught by your user", "council": "from a code review", "video": "from a video"}.get(lesson.source, "noted before"))
        if lesson.times_prevented:
            parts.append(f"prevented {lesson.times_prevented} time{'s' if lesson.times_prevented != 1 else ''}")
        return ", ".join(parts)

    def lessons_prompt(self, lessons: list[Lesson]) -> str:
        """A block for the model's prompt; ``""`` when there are no lessons.

        ``LESSONS FROM YOUR PAST BUGS - do not repeat these mistakes:`` followed by numbered
        lessons such as ``1. Check for an empty list ... (seen 2 times)``.
        """
        rows = []
        for lesson in lessons or []:
            if isinstance(lesson, MemoryItem):
                lesson = Lesson.from_item(lesson)
            if not isinstance(lesson, Lesson) or not lesson.text.strip():
                continue
            rows.append(f"{len(rows) + 1}. {_shorten(lesson.text, 320)} ({self._provenance(lesson)})")
        if not rows:
            return ""
        return "LESSONS FROM YOUR PAST BUGS - do not repeat these mistakes:\n" + "\n".join(rows)

    # ------------------------------------------------------------------ preflight
    def _compiled(self, pattern: Any) -> re.Pattern | None:
        if not isinstance(pattern, str):
            return None
        if pattern not in self._rx_cache:
            if len(self._rx_cache) > 512:
                self._rx_cache.clear()
            self._rx_cache[pattern] = _safe_regex(pattern)
        return self._rx_cache[pattern]

    def _regex_warnings(self, lesson: Lesson, check: dict, lines: list[str], code_tags: set) -> list[PreflightWarning]:
        rx = self._compiled(check.get("pattern"))
        if rx is None:
            return []
        severity = check.get("severity")
        if severity not in _SEV_RANK:
            severity = "high" if not lesson.innate and lesson.times_seen >= 2 else "medium"
            mine, theirs = _meaningful_tags(lesson.tags), _meaningful_tags(code_tags)
            if mine and theirs and not mine & theirs:  # learned on a different kind of project
                severity = _shift_severity(severity, -1)
        message = _shorten(check.get("message") or lesson.text, 300)
        out = []
        for number, line in enumerate(lines, 1):
            if rx.search(line[:_MAX_LINE]):
                out.append(PreflightWarning(lesson.id, message, number, severity, rule="regex"))
                if len(out) >= 3:
                    break
        return out

    def preflight(self, code: str, tags: list[str] | None = None) -> list[PreflightWarning]:
        """Check code for known bug patterns *before* running it; most serious warnings first.

        Runs every lesson's check (learned regexes - guarded: at most 300 characters, compiled
        safely, applied line by line - and AST rules) plus all built-in ``AST_RULES``. A finding of
        a rule that a lesson owns is reported under that lesson's id (so it can be reinforced when
        the fix works); otherwise under ``"innate:<rule>"``. ``tags`` (the project's tags) make
        lessons from unrelated kinds of projects a little less insistent.
        """
        code = _as_str(code)
        if not code.strip():
            return []
        lines = code.splitlines()
        warnings: list[PreflightWarning] = []
        tree = None
        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            warnings.append(PreflightWarning("innate:syntax_error", f"SyntaxError: {exc.msg or 'invalid syntax'} - fix it before running",
                                             exc.lineno, "high", rule="syntax_error"))
        except (ValueError, TypeError, RecursionError, MemoryError):
            tree = None
        code_tags = set(tags) if tags is not None else set(detect_tags("", code))
        owners: dict[str, Lesson] = {}
        for lesson in self.all_lessons():
            check = lesson.check
            if not isinstance(check, dict):
                continue
            kind = _as_str(check.get("kind")).lower()
            if kind == "ast":
                rule = check.get("rule")
                if rule in AST_RULES:
                    rank = (0 if lesson.innate else 1, lesson.times_seen, lesson.strength)
                    current = owners.get(rule)
                    if current is None or rank > (0 if current.innate else 1, current.times_seen, current.strength):
                        owners[rule] = lesson
            elif kind == "regex":
                warnings.extend(self._regex_warnings(lesson, check, lines, code_tags))
        if tree is not None:
            for rule, fn in AST_RULES.items():
                try:
                    hits = list(fn(tree, code) or [])
                except Exception:
                    continue
                owner = owners.get(rule)
                severity = RULE_SEVERITY.get(rule, "medium")
                if owner is not None:
                    if owner.check and owner.check.get("severity") in _SEV_RANK:
                        severity = owner.check["severity"]
                    if owner.times_seen >= 2:  # I have made this one several times: be strict
                        severity = _shift_severity(severity, 1)
                for line, message in hits:
                    warnings.append(PreflightWarning(owner.id if owner else f"innate:{rule}", _as_str(message),
                                                     _as_int(line, 0) or None, severity, rule=rule))
        unique: list[PreflightWarning] = []
        seen: set = set()
        for warning in warnings:
            key = (warning.lesson_id, warning.line, warning.message)
            if key not in seen:
                seen.add(key)
                unique.append(warning)
        unique.sort(key=lambda w: (_SEV_RANK.get(w.severity, 3), w.line or 0))
        unique = unique[:_MAX_WARNINGS]
        if unique:
            serious = sum(1 for w in unique if w.severity in ("high", "medium"))
            self.log(WHO, f"pre-flight check: {len(unique)} known bug pattern(s), {serious} serious", "learn")
        return unique

    # ------------------------------------------------------------------ failures
    def _coerce_error(self, error: Any, code: str) -> ErrorInfo:
        if isinstance(error, ErrorInfo):
            info = error
        elif isinstance(error, str) or hasattr(error, "stderr"):
            info = parse_error(error, code)
            if info is None:
                first = _shorten(_as_str(getattr(error, "stderr", error)).strip().split("\n")[-1:][0] if _as_str(error).strip() else "", 200)
                info = ErrorInfo("Error", first or "the program failed", None, "", truncate(_as_str(error), 2000, 800), "")
        elif isinstance(error, dict) or hasattr(error, "error_type"):
            get = error.get if isinstance(error, dict) else (lambda k, d=None: getattr(error, k, d))
            line = get("line")
            info = ErrorInfo(
                error_type=_as_str(get("error_type")) or "Error",
                message=_as_str(get("message")),
                line=_as_int(line) if line not in (None, "") else None,
                line_text=_as_str(get("line_text")),
                traceback=_as_str(get("traceback")),
                signature=_as_str(get("signature")),
                file=_as_str(get("file")),
            )
        else:
            info = ErrorInfo("Error", "the program failed", None, "", "", "")
        if not info.signature:
            info.signature = make_signature(info.error_type, info.message, info.line_text)
        return info

    def _match_lesson(self, signature: str, tags: list, include_innate: bool = True, require_overlap: bool = True) -> Lesson | None:
        """The best lesson with exactly this signature (learned beats innate, overlapping tags beat others)."""
        if not signature:
            return None
        want = _meaningful_tags(tags)
        best, best_rank = None, None
        for item in self.memory.all("lesson"):
            data = item.data if isinstance(item.data, dict) else {}
            if data.get("signature") != signature:
                continue
            innate = bool(data.get("innate")) or item.source == "innate"
            if innate and not include_innate:
                continue
            have = _meaningful_tags(item.tags)
            overlap = len(want & have)
            if require_overlap and want and have and not overlap:
                continue  # same error, but learned on a different kind of project
            rank = (0 if innate else 1, overlap, _as_int(data.get("times_seen")), item.strength)
            if best_rank is None or rank > best_rank:
                best, best_rank = item, rank
        return Lesson.from_item(best) if best is not None else None

    def _open_case(self, task: str, signature: str) -> dict | None:
        """An unresolved case for the same task and error (the debug loop is still on it)."""
        for case in reversed(list(self.cases.values())):
            if not case.get("resolved") and case.get("task") == task and case.get("signature") == signature:
                return case
        return None

    def _prune_cases(self) -> None:
        if len(self.cases) <= self.max_cases:
            return
        ordered = sorted(self.cases.values(), key=lambda c: (not c.get("resolved"), c.get("created", 0.0)))
        for case in ordered[: len(self.cases) - self.max_cases]:
            self.cases.pop(case["id"], None)

    def observe_failure(self, task: str, code: str, error: ErrorInfo, tags: list[str] | None = None) -> dict:
        """Record a failure and check whether it is a bug the AI has made before.

        It is a **repeat** when a lesson with the same signature exists (and, if both have project
        tags, they overlap) *and* the AI has actually hit that bug before (``times_seen >= 1``) - an
        innate lesson never seen in practice does not count, but is still returned as advice.
        Repeats are felt (``same_bug_again``) and bump the lesson's ``times_seen`` and salience;
        other failures feel ``test_failed`` (a failed assert), ``timeout`` or ``error``.

        Returns ``{"case_id", "repeat", "lesson", "signature"}``; pass ``case_id`` to
        :meth:`observe_fix` once the bug is fixed. ``error`` may also be raw output text.
        """
        task, code = _as_str(task), _as_str(code)
        info = self._coerce_error(error, code)
        if tags is None:
            tags = detect_tags(task, code)
        tags = sorted({str(t) for t in tags if t})
        signature = info.signature
        with self._lock:
            lesson = self._match_lesson(signature, tags)
            repeat = bool(lesson is not None and lesson.times_seen >= 1)
            still_open = self._open_case(task, signature)
        if repeat:
            self._feel("same_bug_again", 1.0)
        elif info.error_type == "AssertionError":
            self._feel("test_failed")
        elif info.error_type == "TimeoutError":
            self._feel("timeout")
        else:
            self._feel("error")
        counted_id = None
        with self._lock:
            if lesson is not None:
                item = self.memory.get(lesson.id)
                if item is not None:
                    if still_open is not None and still_open.get("counted_id") == item.id:
                        counted_id = item.id  # the same failure again inside one debugging session: counted already
                    else:
                        data = item.data if isinstance(item.data, dict) else {}
                        changes: dict = {"data": {"times_seen": _as_int(data.get("times_seen")) + 1}}
                        if repeat:
                            changes["salience"] = min(1.0, max(item.salience + 0.15, self._emotional_salience()))
                        self.memory.update(item.id, **changes)
                        counted_id = item.id
                    lesson = Lesson.from_item(self.memory.get(item.id))
            case_id = short_id("case_")
            self.cases[case_id] = {
                "id": case_id,
                "task": task,
                "code": code,
                "error": info,
                "tags": tags,
                "signature": signature,
                "matched_id": lesson.id if lesson is not None else None,
                "counted_id": counted_id,
                "repeat": repeat,
                "created": time.time(),
                "resolved": False,
                "lesson_id": None,
            }
            self._prune_cases()
        if repeat and lesson is not None:
            self.log(WHO, f"I've made this bug before ({lesson.times_seen} times now): {info.short()} - my lesson was: {lesson.text}", "emotion")
        elif lesson is not None:
            self.log(WHO, f"failure: {info.short()} - a known pitfall: {lesson.text}", "error")
        else:
            self.log(WHO, f"failure noted: {info.short()}", "error")
        return {"case_id": case_id, "repeat": repeat, "lesson": lesson, "signature": signature}

    # ------------------------------------------------------------------ fixes
    def _ask_brain(self, prompt: str) -> Any:
        brain = self.brain
        if brain is None:
            return None
        try:
            if hasattr(brain, "ask_json"):
                return brain.ask_json(prompt, system=_LESSON_SYSTEM, default=None, retries=1, temperature=0.2)
            if hasattr(brain, "complete"):
                return extract_json(brain.complete(prompt, system=_LESSON_SYSTEM), default=None)
        except Exception as exc:  # BrainError, network trouble, a fake brain without rules ...
            self.log(WHO, f"the brain couldn't write the lesson ({type(exc).__name__}: {_shorten(exc, 120)}) - using a template", "warn")
        return None

    def observe_fix(self, case_id: str, fixed_code: str) -> Lesson | None:
        """Learn from a fixed bug: write (or reinforce) the lesson for the failure ``case_id``.

        Builds a diff of the buggy and the fixed code (at most 40 lines). With a brain, asks for
        ``{"lesson", "fix_summary", "regex"}``; the regex is kept only if it compiles, matches the
        buggy lines and matches *nothing* in the fixed code. Without a brain (or when its answer is
        unusable) a template lesson for the error type is used. If an AST rule explains the bug,
        it becomes the lesson's check instead. Lessons are upserted by signature: the same bug
        again reinforces the existing lesson and merges tags and case ids.

        Feels ``bug_fixed`` and then ``lesson_learned``. Returns the lesson, or ``None`` if the case
        is unknown or the code did not change (then the tests, not the code, were fixed).
        """
        with self._lock:
            case = self.cases.get(case_id) if isinstance(case_id, str) else None
            if case is None:
                self.log(WHO, f"I don't remember a failure called {case_id!r} - nothing to learn", "warn")
                return None
            if case.get("lesson_id"):
                return self.get_lesson(case["lesson_id"])
            if case.get("resolved"):
                return None
        bad, good = _as_str(case["code"]), _as_str(fixed_code)
        if _same_code(bad, good):
            with self._lock:
                case["resolved"] = True
            self.log(WHO, "the code itself didn't change (the tests or the setup were fixed) - no code lesson to learn", "info")
            return None
        error: ErrorInfo = case["error"]
        self._feel("bug_fixed")

        details = _diff_details(bad, good)
        origin, regex, text, fix_summary = "template", "", "", ""
        learned = _parse_brain_lesson(self._ask_brain(_lesson_prompt(case["task"], error, _diff_text(bad, good))))
        if learned:
            origin, text, fix_summary, regex = "brain", learned["lesson"], learned["fix_summary"], learned["regex"]
        if not text:
            text = _template_lesson(error)
        if not fix_summary:
            fix_summary = _diff_summary(bad, good)

        check = None
        if regex:
            rx = _safe_regex(regex)
            bad_lines = "\n".join(details["changed_bad"]) or details["bad"]
            if rx is not None and _any_line_matches(rx, bad_lines) and not _any_line_matches(rx, good):
                check = {"kind": "regex", "pattern": regex.strip()}
            else:
                self.log(WHO, f"dropped the suggested regex {regex[:60]!r}: it must match the buggy code and not the fix", "info")
        if check is None:
            rule = _derive_ast_rule(error, bad, good, details["touched"])
            if rule:
                check = {"kind": "ast", "rule": rule}

        tags = sorted(set(case["tags"]) | set(detect_tags("", good)))
        salience = self._emotional_salience()
        with self._lock:
            lesson, is_new = self._store_learned(case, text, fix_summary, origin, check, details, tags, salience, good)
            case["lesson_id"], case["resolved"] = lesson.id, True
        self._feel("lesson_learned")
        if is_new:
            self.log(WHO, f"lesson learned: {lesson.text}", "learn")
        else:
            self.log(WHO, f"lesson reinforced (seen {lesson.times_seen} times): {lesson.text}", "learn")
        return lesson

    def _store_learned(self, case: dict, text: str, fix_summary: str, origin: str, check: dict | None, details: dict,
                       tags: list, salience: float, fixed_code: str) -> tuple[Lesson, bool]:
        error: ErrorInfo = case["error"]
        signature = case["signature"]
        task_note = _shorten(case["task"], 300)
        existing = self._match_lesson(signature, tags, include_innate=False, require_overlap=False)
        item = self.memory.get(existing.id) if existing is not None else None
        if item is not None:
            data = item.data if isinstance(item.data, dict) else {}
            already_counted = case.get("counted_id") == item.id
            updates: dict = {
                "times_seen": max(1, _as_int(data.get("times_seen")) + (0 if already_counted else 1)),
                "fix_summary": fix_summary or _as_str(data.get("fix_summary")),
                "error": error.short(),
                "tasks": _append_unique(data.get("tasks"), task_note, 5),
                "case_ids": _append_unique(data.get("case_ids"), case["id"], 20),
            }
            if not data.get("bad") and details["bad"]:
                updates["bad"] = details["bad"]
            if not data.get("good") and details["good"]:
                updates["good"] = details["good"]
            merged = _merge_checks(existing.check, check, [fixed_code, _as_str(data.get("good"))])
            if merged != existing.check:
                updates["check"] = merged
            changes: dict = {}
            if data.get("origin") == "template" and origin == "brain":
                changes["text"], updates["origin"] = text, "brain"  # a real lesson replaces the template
            elif text and similarity(text, item.text) < 0.9:
                updates["variants"] = _append_unique(data.get("variants"), text, 3)
            self.memory.reinforce(item.id, 0.15)
            self.memory.update(item.id, data=updates, tags=sorted(set(item.tags) | set(tags)),
                               salience=max(item.salience, salience), **changes)
            return Lesson.from_item(self.memory.get(item.id)), False
        data = {
            "signature": signature,
            "error_type": error.error_type,
            "fix_summary": fix_summary,
            "error": error.short(),
            "tasks": [task_note] if task_note else [],
            "times_seen": 1,
            "times_prevented": 0,
            "check": check,
            "bad": details["bad"],
            "good": details["good"],
            "case_ids": [case["id"]],
            "origin": origin,
        }
        new_item = self.memory.add("lesson", text, data=data, tags=tags, strength=0.6, salience=salience, source="self", dedupe=False)
        return Lesson.from_item(new_item), True

    # ------------------------------------------------------------------ feedback
    def reinforce(self, lesson_ids: list[str], success: bool) -> None:
        """Feedback for lessons that were used (in a prompt or a pre-flight check).

        ``success=True``: each lesson is reinforced in memory and its ``times_prevented`` grows; the
        AI feels ``lesson_prevented_bug`` once. ``success=False`` changes nothing (a real repeat of
        the bug is handled by :meth:`observe_failure`). Ids like ``"innate:<rule>"`` are skipped.
        """
        if not success:
            return
        credited = 0
        with self._lock:
            for lesson_id in dict.fromkeys(i for i in (lesson_ids or []) if isinstance(i, str)):
                item = self.memory.get(lesson_id)
                if item is None or item.kind != "lesson":
                    continue
                data = item.data if isinstance(item.data, dict) else {}
                self.memory.reinforce(lesson_id, 0.15)
                self.memory.update(lesson_id, data={"times_prevented": _as_int(data.get("times_prevented")) + 1})
                credited += 1
        if credited:
            self._feel("lesson_prevented_bug")
            self.log(WHO, f"{credited} lesson(s) helped me avoid a bug - they get stronger", "learn")

    def add_lesson(
        self,
        text: str,
        *,
        error_type: str = "",
        signature: str = "",
        tags: list[str] | None = None,
        bad: str = "",
        good: str = "",
        check: dict | None = None,
        source: str = "user",
        strength: float = 0.6,
    ) -> Lesson:
        """Store a lesson that came from somewhere else (the user, the code council, a video).

        A near-identical lesson (same wording) is reinforced instead of duplicated; its tags are
        merged and missing details (signature, examples, check) are filled in. Invalid checks are
        dropped. Raises ``ValueError`` for an empty text.
        """
        text = _clean_sentence(text, limit=500)
        if not text:
            raise ValueError("lesson text is empty")
        clean_check = _sanitize_check(check)
        if check is not None and clean_check is None:
            self.log(WHO, f"ignored an invalid check for a lesson: {_shorten(check, 120)}", "warn")
        bad, good = _as_str(bad).strip("\n"), _as_str(good).strip("\n")
        if tags is None:
            tags = detect_tags(text, bad or good)
        tags = sorted({str(t) for t in tags if t})
        signature, error_type = _as_str(signature).strip(), _as_str(error_type).strip()
        strength = max(0.0, min(1.0, _as_float(strength, 0.6)))
        with self._lock:
            twin = next((item for item in self.memory.all("lesson") if similarity(item.text, text) >= 0.9), None)
            if twin is not None:
                data = twin.data if isinstance(twin.data, dict) else {}
                updates = {key: value for key, value in (("signature", signature), ("error_type", error_type), ("bad", bad),
                                                         ("good", good), ("check", clean_check)) if value and not data.get(key)}
                self.memory.reinforce(twin.id, 0.15)
                self.memory.update(twin.id, data=updates, tags=sorted(set(twin.tags) | set(tags)),
                                   strength=max(self.memory.get(twin.id).strength, strength))
                lesson = Lesson.from_item(self.memory.get(twin.id))
                self.log(WHO, f"I already knew this - reinforced: {lesson.text}", "learn")
                return lesson
            data = {
                "signature": signature,
                "error_type": error_type,
                "fix_summary": "",
                "times_seen": 0,
                "times_prevented": 0,
                "check": clean_check,
                "bad": bad,
                "good": good,
                "origin": _as_str(source) or "user",
            }
            item = self.memory.add("lesson", text, data=data, tags=tags, strength=strength, salience=0.0,
                                   source=_as_str(source) or "user", dedupe=False)
        lesson = Lesson.from_item(item)
        self.log(WHO, f"new lesson ({lesson.source}): {lesson.text}", "learn")
        return lesson

    # ------------------------------------------------------------------ numbers
    def stats(self) -> dict:
        """``{"lessons", "innate", "learned", "prevented", "repeats", "with_checks", "open_cases"}``.

        ``learned`` counts lessons from the AI's own bugs; ``repeats`` counts how often a known
        bug happened again (``times_seen - 1`` summed over lessons).
        """
        lessons = self.all_lessons()
        return {
            "lessons": len(lessons),
            "innate": sum(1 for lesson in lessons if lesson.innate),
            "learned": sum(1 for lesson in lessons if lesson.source == "self"),
            "prevented": sum(lesson.times_prevented for lesson in lessons),
            "repeats": sum(max(0, lesson.times_seen - 1) for lesson in lessons),
            "with_checks": sum(1 for lesson in lessons if lesson.check),
            "open_cases": sum(1 for case in self.cases.values() if not case.get("resolved")),
        }

"""TritMind as an MCP server, so Shared Canvas (or Claude Desktop, Cursor, Codex ...) can use it as tools.

    python shared_canvas_mcp.py            # run the server (Shared Canvas starts it for you)
    python shared_canvas_mcp.py --setup    # connect TritMind's brain to Shared Canvas and print the connector

Written from scratch: the Model Context Protocol over stdio is JSON-RPC 2.0, one message per line.

**The brain.** Inside Shared Canvas, TritMind thinks with whatever local model Shared Canvas has loaded,
through Shared Canvas's own *App server* (Settings -> App server): an OpenAI-style address on this computer
(``http://127.0.0.1:8765/v1``, model ``shared-canvas``) with a key just for TritMind. So no second model is
loaded on the 6 GB graphics card. Without a key, the memory, feelings and bug-lesson tools still work and the
others explain how to connect.

**Long jobs.** Watching a video, coding, the council and deep thinking take minutes on a local model, but
Shared Canvas stops waiting for a tool after 60 seconds. So those tools start a background job and wait up to
``TRITMIND_WAIT`` seconds (45 by default). If it isn't finished, the reply carries a job id and the AI
collects the answer with the ``result`` tool. Finished results are saved to disk, so they survive Shared
Canvas putting an idle server to sleep.
"""
from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from . import __version__
from .brains.base import Brain, BrainError
from .log import Log
from .textutil import first_sentence, short_id, truncate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the TritMind folder
APP_SERVER_URL = "http://127.0.0.1:8765/v1"  # Shared Canvas's App server (through its relay)
APP_SERVER_MODEL = "shared-canvas"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
RESULT_CHARS = 7500  # Shared Canvas keeps the first 8000 characters of a tool result

NO_BRAIN = (
    "TritMind's brain isn't connected yet, so it can't do this one. In Shared Canvas open Settings -> App server, "
    "switch it on and make a key called TritMind, then run 'Connect to Shared Canvas.bat' in the TritMind folder "
    "and paste the key. (Remembering, feelings and bug lessons work without it.)"
)


# --------------------------------------------------------------------------- settings
def load_settings(environ: dict | None = None) -> dict:
    """Defaults <- data/shared_canvas.json (written by --setup) <- TRITMIND_* environment variables.

    The brain is TritMind's own model ("local": llama.cpp on this computer) unless an App server key is set up (saved by
    'Connect to Shared Canvas.bat' or given as TRITMIND_API_KEY), or TRITMIND_BRAIN / the saved file names one.
    """
    env = os.environ if environ is None else environ
    s: dict[str, Any] = {
        "brain": "",
        "base_url": APP_SERVER_URL,
        "model": APP_SERVER_MODEL,
        "api_key": "",
        "name": "Trit",
        "vision": False,
        "data_dir": env.get("TRITMIND_DATA") or os.path.join(ROOT, "data"),
        "wait": 45.0,
        "council_rounds": 2,
        "thinking_depth": 1,
        "use_council_when_coding": False,
        "local_model": "",          # a .gguf path or file name; empty = the best one found (see brains.local_llama)
        "local_idle_minutes": 10.0,  # unload TritMind's own model after this long unused
    }
    path = os.path.join(s["data_dir"], "shared_canvas.json")
    try:
        with open(path, encoding="utf-8") as fh:
            saved = json.load(fh)
        if isinstance(saved, dict):
            s.update({k: v for k, v in saved.items() if k in s and k != "data_dir"})
    except (OSError, ValueError):
        pass
    for key, cast in (("brain", str), ("base_url", str), ("model", str), ("api_key", str), ("name", str),
                      ("wait", float), ("council_rounds", int), ("thinking_depth", int), ("local_model", str),
                      ("local_idle_minutes", float)):
        value = env.get(f"TRITMIND_{key.upper()}")
        if value not in (None, ""):
            s[key] = cast(value)
    if env.get("TRITMIND_VISION") not in (None, ""):
        s["vision"] = env["TRITMIND_VISION"].strip().lower() in ("1", "true", "yes", "on")
    if not s["brain"]:
        s["brain"] = "openai" if s["api_key"] else "local"
    s["wait"] = max(5.0, min(float(s["wait"]), 55.0))  # Shared Canvas gives up after 60 s
    return s


class NoBrain(Brain):
    """Stands in until a real brain is connected: every model call explains how to connect one."""

    name = "no brain connected"

    def __init__(self, why: str = NO_BRAIN):
        self.why = why

    def chat(self, messages, tools=None, **kwargs):
        raise BrainError(self.why)


def make_brain(settings: dict, log=None) -> Brain:
    kind = str(settings.get("brain") or "local").lower()
    if kind == "none":
        return NoBrain()
    if kind == "local":
        from .brains.local_llama import local_brain

        try:
            return local_brain(settings["data_dir"], model=settings.get("local_model") or None,
                               idle_minutes=float(settings.get("local_idle_minutes") or 10.0), log=log)
        except (BrainError, OSError) as exc:  # no model file, no engine, or the copy failed: say what to do
            return NoBrain(f"TritMind's own model isn't available: {exc}")
    if kind == "claude":
        from .brains.anthropic_api import ClaudeBrain

        return ClaudeBrain(api_key=settings.get("api_key") or None, log=log)
    if kind == "openai":
        is_app_server = str(settings.get("base_url", "")).rstrip("/") == APP_SERVER_URL
        if is_app_server and not settings.get("api_key"):
            return NoBrain()
        from .brains.openai_compat import OpenAICompatBrain

        brain = OpenAICompatBrain(
            base_url=settings["base_url"], model=settings["model"], api_key=settings.get("api_key") or None,
            max_tokens=4096, temperature=0.6, native_tools=True, vision=bool(settings.get("vision")), log=log,
        )
        brain.supports_parallel = False  # one request at a time: the App server allows 2 per key and the GPU is shared
        brain.name = "Shared Canvas's local model" if is_app_server else brain.name
        # Thinking models (Bonsai 27B) think at length unless told not to. TritMind asks for direct answers except where it
        # really wants reasoning, and then caps it so the answer still fits the App server's 4,096-token reply.
        brain.reasoning_budget = 1536
        return brain
    from .brains import make_brain as factory  # "hf" and anything else the normal factory knows
    from .config import Config

    return factory(Config(brain=kind, model=settings.get("model") or "Qwen/Qwen3.5-4B", base_url=settings.get("base_url") or APP_SERVER_URL,
                          api_key=settings.get("api_key") or None, data_dir=settings["data_dir"], stream=False), log=log)


# --------------------------------------------------------------------------- background jobs
@dataclass
class Job:
    id: str
    title: str
    started: float = field(default_factory=time.time)
    finished: float | None = None
    text: str = ""
    error: bool = False
    progress: deque = field(default_factory=lambda: deque(maxlen=6))
    done: threading.Event = field(default_factory=threading.Event)

    def status(self) -> str:
        if self.done.is_set():
            return self.text
        latest = " | ".join(self.progress) or "starting"
        return (
            f"⏳ TritMind is still working on {self.title!r} (job {self.id}, {time.time() - self.started:.0f}s so far). "
            f"Latest: {truncate(latest, 500, 150)}\n"
            f"Call the `result` tool with job_id=\"{self.id}\" to get the answer (it waits up to a minute each time)."
        )


class Jobs:
    """One job runs at a time (one brain, one graphics card); later ones queue. Results are kept on disk."""

    def __init__(self, folder: str, work_lock: Any = None):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        self.jobs: dict[str, Job] = {}
        self.current: Job | None = None
        self.lock = threading.Lock()
        self.work_lock = work_lock if work_lock is not None else threading.RLock()  # shared with chat turns: one thing at a time
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tritmind-job")

    def note(self, record: dict) -> None:
        job = self.current
        if job is not None and not job.done.is_set():
            job.progress.append(f"[{record.get('who')}] {first_sentence(record.get('text', ''), 160)}")

    def submit(self, title: str, work: Callable[[], str]) -> Job:
        job = Job(id=short_id("job_"), title=title)
        with self.lock:
            self.jobs[job.id] = job
            busy = [j for j in self.jobs.values() if not j.done.is_set() and j is not job]
        if busy:
            job.progress.append(f"queued behind {busy[0].title!r}")

        def run() -> None:
            self.current = job
            try:
                with self.work_lock:
                    job.text, job.error = work(), False
            except BrainError as exc:
                job.text, job.error = f"❌ {exc}", True
            except Exception as exc:  # keep the server alive whatever a job does
                job.text, job.error = f"❌ {type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}", True
            finally:
                job.finished = time.time()
                job.text = truncate(job.text, RESULT_CHARS, 1500)
                self._save(job)
                job.done.set()
                self.current = None

        self.pool.submit(run)
        return job

    def _save(self, job: Job) -> None:
        try:
            with open(os.path.join(self.folder, f"{job.id}.json"), "w", encoding="utf-8") as fh:
                json.dump({"id": job.id, "title": job.title, "text": job.text, "error": job.error, "finished": job.finished}, fh)
        except OSError:
            pass

    def get(self, job_id: str) -> Job | None:
        job = self.jobs.get(job_id)
        if job is not None:
            return job
        try:  # finished before the server was put to sleep
            with open(os.path.join(self.folder, f"{os.path.basename(job_id)}.json"), encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        job = Job(id=data["id"], title=data.get("title", ""), text=data.get("text", ""), error=bool(data.get("error")), finished=data.get("finished"))
        job.done.set()
        return job


# --------------------------------------------------------------------------- the tools
def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required}


LONG = " Takes a while: if it isn't done within about 45 s you get a job id - then call `result` with it."
TOOLS: list[dict] = [
    {"name": "watch_video", "description": "TritMind watches a video (YouTube link, other video URL or a file on this laptop) and learns from it: key ideas, "
     "pitfalls (saved as bug lessons), code it saw (checked by running it). Use when the user wants the AI to learn from a video." + LONG,
     "inputSchema": _schema({"source": {"type": "string", "description": "Video URL or file path"},
                             "focus": {"type": "string", "description": "What to learn, e.g. 'python list comprehensions'"}}, ["source"])},
    {"name": "learn_topic", "description": "TritMind searches YouTube for a topic, picks a video and learns from it." + LONG,
     "inputSchema": _schema({"topic": {"type": "string", "description": "What to learn about"}}, ["topic"])},
    {"name": "code", "description": "TritMind writes Python for a task: plans, writes tests, checks the code against bugs it made before, runs the "
     "tests, debugs, and learns a lesson from every bug it fixes." + LONG,
     "inputSchema": _schema({"task": {"type": "string", "description": "What the program should do"},
                             "tests": {"type": "string", "description": "Optional pytest-style tests the code must pass"},
                             "council": {"type": "boolean", "description": "Also let the five critics review it (slower)"}}, ["task"])},
    {"name": "debate", "description": "TritMind's council of five AI critics (architecture, bugs, speed, security, practicality) review code, prove bugs "
     "with failing tests, argue, and vote." + LONG,
     "inputSchema": _schema({"code": {"type": "string", "description": "The code to review"},
                             "task": {"type": "string", "description": "What the code is supposed to do"}}, ["code"])},
    {"name": "think", "description": "TritMind thinks hard about a question (depth 1-3: step by step, several approaches with critique, or a vote)." + LONG,
     "inputSchema": _schema({"question": {"type": "string"}, "depth": {"type": "integer", "description": "1, 2 or 3 (deepest)"}}, ["question"])},
    {"name": "recall", "description": "What TritMind has learned that is relevant: lessons from its past bugs on similar projects, and knowledge from "
     "videos. Quick. Good to call before writing code.",
     "inputSchema": _schema({"query": {"type": "string", "description": "A task or topic"}}, ["query"])},
    {"name": "learn_from_bug", "description": "Teach TritMind from a bug that was fixed (for example by the Code tool), so it won't repeat it on "
     "similar projects. Give the broken code, the error, and the fixed code.",
     "inputSchema": _schema({"task": {"type": "string", "description": "What the code was for"},
                             "broken_code": {"type": "string"}, "error": {"type": "string", "description": "The error message or traceback"},
                             "fixed_code": {"type": "string"}}, ["broken_code", "error", "fixed_code"])},
    {"name": "feelings", "description": "TritMind's ternary emotions (-1/0/+1 on 26 axes like sad/happy, mad/glad). Optionally pass the user's "
     "message so TritMind reacts to it. Quick.",
     "inputSchema": _schema({"message": {"type": "string", "description": "Optional: something the user said"}}, [])},
    {"name": "result", "description": "Get the answer of a TritMind job (waits up to about 45 s more if it's still running).",
     "inputSchema": _schema({"job_id": {"type": "string"}}, ["job_id"])},
]
LONG_TOOLS = {"watch_video", "learn_topic", "code", "debate", "think", "learn_from_bug"}


def _verdict_text(v: Any) -> str:
    votes = ", ".join(f"{k}: {({1: 'approve', 0: 'revise', -1: 'reject'}).get(t, t)}" for k, t in v.vote_trits.items())
    fight = "\n".join(f"- [round {e['round']}] {e.get('emoji', '')} {e.get('name', '')}: {truncate(e.get('text', ''), 220, 0)}" for e in v.transcript[:14])
    return f"⚔️ Council verdict: {v.verdict.upper()} ({v.score:.1f}/10) · MVP {v.mvp}\nVotes: {votes}\n\n{v.summary}\n\n{v.fix_list()}\n\nHow the fight went:\n{fight}"


class TritMindMCP:
    """The tool logic, independent of the transport (so it is easy to test)."""

    def __init__(self, settings: dict | None = None, agent: Any = None, log: Log | None = None):
        self.settings = settings or load_settings()
        self.log = log or Log(verbose=False)
        self._agent = agent
        self._agent_lock = threading.Lock()
        self.work_lock = threading.RLock()
        self.jobs = Jobs(os.path.join(self.settings["data_dir"], "jobs"), self.work_lock)
        self.log.subscribe(self.jobs.note)

    @property
    def agent(self):
        with self._agent_lock:
            if self._agent is None:
                from .agent import TritMind
                from .config import Config

                s = self.settings
                cfg = Config(
                    name=s["name"], brain="mock", data_dir=s["data_dir"], verbose=False, use_council=bool(s.get("use_council_when_coding")),
                    council_rounds=int(s["council_rounds"]), thinking_depth=int(s["thinking_depth"]), max_new_tokens=4096,
                    allow_shell=False, confirm_dangerous=True,
                )
                brain = make_brain(s, log=self.log)
                self._agent = TritMind(cfg, brain=brain, confirm=lambda question: False, log=self.log)
                if isinstance(brain, NoBrain):
                    self._agent.bugbrain.brain = None  # bug lessons fall back to built-in templates
            return self._agent

    def brain_connected(self) -> bool:
        return not isinstance(self.agent.brain, NoBrain)

    def no_brain_reason(self) -> str:
        """Why there is no brain, and what to do about it."""
        brain = self.agent.brain
        return brain.why if isinstance(brain, NoBrain) else ""

    # ---------------------------------------------------------------- dispatch
    def call(self, name: str, args: dict) -> tuple[str, bool]:
        """``(text, is_error)`` for one tool call. Never raises."""
        try:
            if name == "result":
                return self._result(str(args.get("job_id", "")))
            if name == "recall":
                return self._recall(str(args.get("query", ""))), False
            if name == "feelings":
                return self._feelings(str(args.get("message") or "")), False
            if name in LONG_TOOLS:
                if name != "learn_from_bug" and not self.brain_connected():
                    return self.no_brain_reason(), True
                title, work = self._work(name, args)
                job = self.jobs.submit(title, work)
                job.done.wait(self.settings["wait"])
                return job.status(), job.done.is_set() and job.error
            return f"Unknown tool {name!r}. TritMind has: {', '.join(t['name'] for t in TOOLS)}.", True
        except Exception as exc:
            return f"❌ {type(exc).__name__}: {exc}", True

    def run_now(self, name: str, args: dict) -> str:
        """Run one tool to the end, right here (used inside a chat turn, which streams its own progress)."""
        with self.work_lock:
            if name == "recall":
                return self._recall(str(args.get("query") or args.get("input") or ""))
            if name == "feelings":
                return self._feelings(str(args.get("message") or ""))
            if name not in LONG_TOOLS:
                return f"Unknown tool {name!r}."
            if name != "learn_from_bug" and not self.brain_connected():
                return self.no_brain_reason()
            try:
                return self._work(name, args)[1]()
            except BrainError as exc:
                return f"❌ {exc}"

    def _work(self, name: str, a: dict) -> tuple[str, Callable[[], str]]:
        ai = self.agent
        if name == "watch_video":
            source = str(a.get("source", "")).strip()
            return f"watching {source}", lambda: ai.watch(source, focus=str(a.get("focus") or "")).report()
        if name == "learn_topic":
            topic = str(a.get("topic", "")).strip()
            return f"learning about {topic}", lambda: "\n\n".join(l.report() for l in ai.learn_topic(topic, n_videos=1)) or "No video found."
        if name == "code":
            task = str(a.get("task", "")).strip()

            def code() -> str:
                result = ai.code(task, tests=str(a.get("tests") or "") or None, council=bool(a.get("council")) or None)
                return result.report()

            return f"coding: {first_sentence(task, 80)}", code
        if name == "debate":
            return "council debate", lambda: _verdict_text(ai.debate(str(a.get("code", "")), task=str(a.get("task") or "")))
        if name == "think":
            question = str(a.get("question", "")).strip()
            depth = max(1, min(3, int(a.get("depth") or 2)))

            def think() -> str:
                t = ai.think(question, depth=depth)
                conf = {1: "high", 0: "medium", -1: "low"}.get(t.confidence, "medium")
                return f"{t.answer}\n\n(thought at depth {t.depth}, strategy {t.strategy}, confidence {conf})"

            return f"thinking: {first_sentence(question, 80)}", think
        if name == "learn_from_bug":
            return "learning from a bug", lambda: self._learn_bug(a)
        raise ValueError(name)

    def _result(self, job_id: str) -> tuple[str, bool]:
        job = self.jobs.get(job_id.strip())
        if job is None:
            return f"No job {job_id!r} - it may have been lost when TritMind restarted. Start the request again.", True
        job.done.wait(self.settings["wait"])
        return job.status(), job.done.is_set() and job.error

    def _recall(self, query: str) -> str:
        ai = self.agent
        lessons = ai.bugbrain.lessons_for(query, k=5)
        parts = []
        if lessons:
            parts.append(ai.bugbrain.lessons_prompt(lessons))
        known = ai.memory.search(query, kind=["knowledge", "skill", "note"], k=5)
        if known:
            parts.append("WHAT I KNOW ABOUT THIS:\n" + "\n".join(f"- [{m.kind}] {first_sentence(m.text, 300)}" for m, _ in known))
        return "\n\n".join(parts) or "I haven't learned anything about that yet."

    def _feelings(self, message: str) -> str:
        e = self.agent.emotions
        events = e.appraise_text(message) if message else []
        self.agent._save_feelings()
        reasons = "; ".join(e.behavior().reasons)
        return (
            (f"(reacting to: {', '.join(events)})\n" if events else "")
            + f"{e.describe()}\ntrits: {e.trit_string()} (mood {e.mood():+d})"
            + (f"\nRight now: {reasons}." if reasons else "")
        )

    def _learn_bug(self, a: dict) -> str:
        from .learning import ErrorInfo, make_signature, parse_error

        ai = self.agent
        broken, fixed, output = str(a.get("broken_code", "")), str(a.get("fixed_code", "")), str(a.get("error", ""))
        task = str(a.get("task") or "a coding task")
        error = parse_error(output, broken)
        if error is None:
            line = next((ln.strip() for ln in output.splitlines() if ln.strip()), "Error")
            etype, _, msg = line.partition(":")
            etype = etype.strip() if etype.strip().isidentifier() else "Error"
            msg = msg.strip() if etype != "Error" else line
            error = ErrorInfo(error_type=etype, message=msg, line=None, line_text="", traceback=output[:2000], signature=make_signature(etype, msg))
        case = ai.bugbrain.observe_failure(task, broken, error)
        lesson = ai.bugbrain.observe_fix(case["case_id"], fixed)
        ai._save_feelings()
        if lesson is None:
            return "I couldn't turn that into a lesson (the fix didn't seem to change anything)."
        again = " I'd made this bug before - the lesson is stronger now." if case.get("repeat") else ""
        return f"📚 Lesson learned: {lesson.text}{again}\n(Next time a similar project comes up, I'll check for this before running the code.)"

    def instructions(self) -> str:
        return (
            "TritMind is an AI with ternary emotions that learns from its own bugs and from videos. Use `watch_video` or "
            "`learn_topic` to make it learn from videos, `recall` before coding to get its lessons, `code` for Python tasks, "
            "`debate` for a five-critic code review, `think` for hard questions, `learn_from_bug` after fixing a bug, and "
            "`feelings` to see how it feels. Long tools may return a job id: then call `result` with it."
        )


# --------------------------------------------------------------------------- stdio transport
class StdioServer:
    def __init__(self, logic: TritMindMCP, stdin: Any = None, stdout: Any = None):
        self.logic = logic
        self.stdin = stdin
        self.stdout = stdout
        self.write_lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="tritmind-mcp")

    def send(self, message: dict) -> None:
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        with self.write_lock:
            self.stdout.write(data)
            self.stdout.flush()

    def handle(self, msg: dict) -> dict | None:
        """The response for one JSON-RPC message (``None`` for notifications)."""
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if rid is None:  # a notification: nothing to answer
            return None
        if method == "initialize":
            wanted = str(params.get("protocolVersion") or "")
            result = {
                "protocolVersion": wanted if wanted in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "tritmind", "version": __version__},
                "instructions": self.logic.instructions(),
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            text, is_error = self.logic.call(str(params.get("name", "")), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}
        else:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    def _answer(self, msg: dict) -> None:
        try:
            reply = self.handle(msg)
        except Exception as exc:
            reply = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}}
        if reply is not None:
            self.send(reply)

    def serve(self) -> None:
        for raw in self.stdin:
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
            except ValueError:
                self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            if isinstance(msg, dict):
                self.pool.submit(self._answer, msg)  # a long tool call must not block pings or other calls


def _file_logger(folder: str, name: str = "tritmind-mcp.log") -> Callable[[dict], None]:
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    lock = threading.Lock()

    def write(rec: dict) -> None:
        line = f"{time.strftime('%H:%M:%S', time.localtime(rec.get('t', time.time())))} {Log.format(rec)}\n"
        with lock:
            try:
                if os.path.exists(path) and os.path.getsize(path) > 2_000_000:
                    os.replace(path, path + ".old")
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(line)
            except OSError:
                pass

    return write


def _private_protocol_streams() -> tuple[Any, Any]:
    """Keep the two protocol pipes to ourselves and give everything else NUL / stderr.

    On Windows a child process started with default streams inherits a *duplicate* of stdin. While the main
    thread is blocked reading that pipe, duplicating it blocks too - so any library that starts a helper
    program (a version check, ffmpeg, ...) would freeze the whole server. Child processes could also print
    into stdout and corrupt the JSON-RPC stream. So: private duplicates for the protocol, NUL for stdin and
    stderr for stdout at both the C and the Windows level.
    """
    proto_in = os.fdopen(os.dup(0), "rb")
    proto_out = os.fdopen(os.dup(1), "wb")
    nul = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nul, 0)
    os.close(nul)
    os.dup2(2, 1)
    if os.name == "nt":
        try:
            import ctypes
            import msvcrt

            kernel32 = ctypes.windll.kernel32
            kernel32.SetStdHandle(-10, msvcrt.get_osfhandle(0))  # STD_INPUT_HANDLE  -> NUL
            kernel32.SetStdHandle(-11, msvcrt.get_osfhandle(1))  # STD_OUTPUT_HANDLE -> stderr
        except Exception:
            pass
    sys.stdin = open(os.devnull, encoding="utf-8")
    sys.stdout = sys.stderr
    return proto_in, proto_out


class RemoteTools:
    """Forwards tool calls to the TritMind service, so only one TritMind (the service) owns the memory.

    If the service can't be reached it is started again; if that fails too, a TritMind is woken up in this
    process instead, so the tools keep working.
    """

    def __init__(self, info: dict, settings: dict, log: Log):
        self.info, self.settings, self.log = info, settings, log
        self._local: TritMindMCP | None = None

    def instructions(self) -> str:
        return TritMindMCP.instructions(self)  # same words, no TritMind needed

    def _fallback(self) -> TritMindMCP:
        if self._local is None:
            self.log("mcp", "the TritMind service isn't answering - running TritMind inside the connector instead", "warn")
            self._local = TritMindMCP(self.settings, log=self.log)
        return self._local

    def call(self, name: str, args: dict) -> tuple[str, bool]:
        if self._local is not None:
            return self._local.call(name, args)
        from .service import call_service, ensure_running

        for attempt in range(2):
            try:
                reply = call_service(self.info, "/api/tool", {"name": name, "arguments": args or {}}, timeout=self.settings["wait"] + 10)
                return str(reply.get("text", "")), bool(reply.get("is_error"))
            except Exception as exc:
                self.log("mcp", f"service call failed ({type(exc).__name__}: {exc})", "warn")
                if attempt == 0 and not ensure_running(self.settings["data_dir"]):
                    break
        return self._fallback().call(name, args)


def serve_stdio() -> None:
    """Run the MCP server on this process's stdin/stdout."""
    proto_in, proto_out = _private_protocol_streams()
    settings = load_settings()
    log = Log(verbose=False)
    log.subscribe(_file_logger(settings["data_dir"]))
    log("mcp", f"TritMind MCP server {__version__} started (brain: {settings['brain']} {settings['base_url']})", "info")
    logic: Any = None
    if os.environ.get("TRITMIND_SERVICE", "1") != "0":
        from .service import ensure_running

        info = ensure_running(settings["data_dir"])
        if info:
            log("mcp", f"using the TritMind service at {info['url']}", "info")
            logic = RemoteTools(info, settings, log)
    if logic is None:
        logic = TritMindMCP(settings, log=log)

        def warm_up() -> None:  # wake TritMind now, so the first tool call doesn't wait for it
            try:
                logic.agent
            except Exception as exc:
                log("mcp", f"warm-up failed: {type(exc).__name__}: {exc}", "error")

        threading.Thread(target=warm_up, name="tritmind-warm-up", daemon=True).start()
    StdioServer(logic, stdin=proto_in, stdout=proto_out).serve()


# --------------------------------------------------------------------------- one-time setup
def connector_config() -> dict:
    python = os.path.join(ROOT, ".venv", "Scripts" if os.name == "nt" else "bin", "python.exe" if os.name == "nt" else "python")
    if not os.path.exists(python):
        python = sys.executable
    return {"mcpServers": {"TritMind": {"command": python, "args": [os.path.join(ROOT, "shared_canvas_mcp.py")], "env": {}}}}


def _probe(base_url: str, key: str) -> tuple[bool, str]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(base_url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 - the local Shared Canvas server
            json.loads(resp.read().decode("utf-8"))
        return True, "connected"
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        if exc.code == 401:
            return False, "Shared Canvas didn't accept that key. Make a new one in Settings -> App server and copy it exactly."
        if exc.code == 503:
            return False, "Shared Canvas's App server is switched off. Turn it on in Settings -> App server."
        return False, f"Shared Canvas answered {exc.code}: {truncate(body, 300, 0)}"
    except Exception as exc:
        return False, f"Couldn't reach Shared Canvas at {base_url} ({exc}). Is Shared Canvas running?"


def setup(argv: list[str] | None = None) -> int:
    """Set TritMind up for Shared Canvas: its own model (or, if a key is pasted, Shared Canvas's App server), its place in
    the model list, and the connector to paste into Shared Canvas."""
    import getpass

    from .brains.local_llama import find_model, find_runtime_source

    settings = load_settings()
    os.makedirs(settings["data_dir"], exist_ok=True)
    print("TritMind <-> Shared Canvas setup\n")
    model = find_model(settings.get("local_model") or None)
    if model and find_runtime_source():
        print(f"1. TritMind thinks with its own model on this laptop: {model.stem} (llama.cpp; nothing leaves this computer).")
    elif not model:
        print("1. TritMind's own model isn't ready: no model file was found. Download TwIL-LM3 or Qwen3.5-4B with Shared")
        print("   Canvas's Models button (or LM Studio), then run this again.")
    else:
        print("1. TritMind's own model isn't ready: llama.cpp wasn't found. Load any local model in Shared Canvas once (it")
        print("   downloads the engine), then run this again.")
    print("   Optional: to make TritMind use Shared Canvas's model instead, add a key named TritMind in Shared Canvas's")
    print("   Settings -> App server and paste it below. To keep TritMind's own model, just press Enter.")
    key = getpass.getpass("2. App server key (nothing shows while you paste; Enter = skip): ").strip()
    saved_key = False
    if key:
        ok, why = _probe(settings["base_url"], key)
        print(f"   -> {why}")
        if ok:
            from .brains.base import Message

            brain = make_brain({**settings, "brain": "openai", "api_key": key})
            try:
                reply = brain.chat([Message.user("Reply with exactly: TritMind is connected.")], max_tokens=200)
                print(f"   -> Shared Canvas's model says: {first_sentence(reply.text or reply.thinking, 120)!r}")
            except BrainError as exc:
                print(f"   -> the key works, but the model didn't answer yet ({exc}). That's fine if no model is loaded right now.")
            path = os.path.join(settings["data_dir"], "shared_canvas.json")
            saved = {"base_url": settings["base_url"], "model": settings["model"], "api_key": key, "brain": "openai"}
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(saved, fh, indent=1)
            saved_key = True
            print(f"   -> saved to {path} (you can delete the key in Shared Canvas any time to disconnect).")
    else:
        print("   -> keeping TritMind's own model.")
    from .service import install_model_provider, restart_service

    ok, why = install_model_provider(settings["data_dir"])
    print(f"\n   -> {why}")
    # A running service keeps the brain it started with, so restart it: a new key or a newly downloaded model then counts.
    started = restart_service(settings["data_dir"])
    print("   -> TritMind service: " + ("restarted with these settings" if started else "couldn't start (see data\\tritmind-service.log)"))
    text = json.dumps(connector_config(), indent=2)
    print("\n3. In Shared Canvas open Settings -> Connectors, paste this, and add it. Shared Canvas then starts TritMind")
    print("   every time it opens, even after the computer restarts:\n")
    print(text)
    if os.name == "nt":
        try:
            import subprocess

            subprocess.run(["clip"], input=text.encode("utf-16-le"), check=True)
            print("\n   (It's already copied to your clipboard.)")
        except Exception:
            pass
    print("\n4. Restart Shared Canvas (close it, choose Sign out, open it again). Then pick TritMind under Models in the Model")
    print("   list, or ask any model: \"Use TritMind to watch this video and learn from it: <link>\"")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--setup" in argv:
        return setup(argv)
    if "--print-connector" in argv:
        print(json.dumps(connector_config(), indent=2))
        return 0
    serve_stdio()
    return 0


if __name__ == "__main__":
    sys.exit(main())

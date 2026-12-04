"""Running code the AI writes - in a separate process, with a timeout, inside a workspace.

This is *defence in depth*, not a security boundary: code runs as your user. In
Colab that is a throw-away virtual machine, which is the safest place for it. On
your own computer the safety checks below block obviously destructive commands
and ask before risky ones.
"""
from __future__ import annotations

import ast
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from typing import Callable

from .log import LogFn, ensure_log
from .textutil import truncate

OK, CONFIRM, BLOCK = "ok", "confirm", "block"
_LEVEL_RANK = {OK: 0, CONFIRM: 1, BLOCK: 2}

# (regex, level, reason) - checked against shell commands and string literals in code
SHELL_RULES: list[tuple[str, str, str]] = [
    (r"\brm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+)+(--no-preserve-root\s+)?(/|/\*|~|~/|\$HOME)(\s|$)", BLOCK, "deletes the whole disk or home folder"),
    (r"\bmkfs(\.\w+)?\b", BLOCK, "formats a disk"),
    (r"\bdd\s+.*\bof=/dev/(sd|nvme|hd|disk)", BLOCK, "overwrites a raw disk"),
    (r">\s*/dev/(sd|nvme|hd)[a-z0-9]*", BLOCK, "overwrites a raw disk"),
    (r":\(\)\s*\{\s*:\|:&\s*\};:", BLOCK, "fork bomb"),
    (r"\b(shutdown|reboot|halt|poweroff)\b", BLOCK, "turns the machine off"),
    (r"\bformat\s+[a-zA-Z]:", BLOCK, "formats a Windows drive"),
    (r"\b(del|erase)\s+(/[a-zA-Z]\s+)*[a-zA-Z]:\\\s*($|\*)", BLOCK, "deletes a whole Windows drive"),
    (r"\b(rd|rmdir)\s+(/[a-zA-Z]\s+)*[a-zA-Z]:\\\s*$", BLOCK, "deletes a whole Windows drive"),
    (r"Remove-Item\b.*-Recurse.*\b[a-zA-Z]:\\\s*($|['\"])", BLOCK, "deletes a whole Windows drive"),
    (r"\bdiskpart\b", BLOCK, "edits disk partitions"),
    (r"\bchmod\s+-R\s+\d+\s+/(\s|$)", BLOCK, "changes permissions of the whole disk"),
    (r"\bchown\s+-R\s+\S+\s+/(\s|$)", BLOCK, "changes ownership of the whole disk"),
    (r"\brm\s+-[a-zA-Z]*r", CONFIRM, "deletes files recursively"),
    (r"\bsudo\b", CONFIRM, "runs as administrator"),
    (r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z)?sh\b", CONFIRM, "runs a script straight from the internet"),
    (r"\bgit\s+push\b.*(--force|-f)\b", CONFIRM, "force-pushes git history"),
    (r"\bgit\s+reset\s+--hard\b", CONFIRM, "throws away uncommitted work"),
    (r"\bgit\s+clean\s+-[a-zA-Z]*f", CONFIRM, "deletes untracked files"),
    (r"\b(kill|pkill|killall|taskkill)\b", CONFIRM, "stops running programs"),
    (r"\bRemove-Item\b", CONFIRM, "deletes files"),
    (r"\b(del|erase|rd|rmdir)\s", CONFIRM, "deletes files"),
    (r"\bpip3?\s+uninstall\b", CONFIRM, "uninstalls packages"),
    (r"\b(npm|twine|cargo)\s+publish\b", CONFIRM, "publishes a package"),
    (r"\b(ssh|scp|sftp)\s", CONFIRM, "connects to another machine"),
    (r"\.ssh/", CONFIRM, "touches SSH keys"),
    (r"\b(crontab|systemctl|launchctl|schtasks)\b", CONFIRM, "changes scheduled or system services"),
    (r"\breg\s+(delete|add)\b", CONFIRM, "edits the Windows registry"),
    (r"\b(setx|netsh)\b", CONFIRM, "changes system settings"),
]
_COMPILED = [(re.compile(p, re.I), lvl, why) for p, lvl, why in SHELL_RULES]


def check_command_safety(command: str) -> tuple[str, str]:
    """Classify a shell command: ``("ok"|"confirm"|"block", reason)``."""
    worst, reason = OK, ""
    for rx, level, why in _COMPILED:
        if rx.search(command or "") and _LEVEL_RANK[level] > _LEVEL_RANK[worst]:
            worst, reason = level, why
            if worst == BLOCK:
                break
    return worst, reason


def _string_literals(code: str) -> list[str]:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return re.findall(r"[\"']([^\"'\n]{2,})[\"']", code)
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def check_code_safety(code: str) -> tuple[str, str]:
    """Classify Python code by the shell commands / paths it mentions."""
    worst, reason = OK, ""
    for s in _string_literals(code or ""):
        level, why = check_command_safety(s)
        if _LEVEL_RANK[level] > _LEVEL_RANK[worst]:
            worst, reason = level, why
    if re.search(r"shutil\.rmtree\(\s*['\"](/|~|[A-Za-z]:\\\\?)['\"]\s*\)", code or ""):
        worst, reason = BLOCK, "deletes the whole disk or home folder"
    return worst, reason


@dataclass
class ExecResult:
    """The outcome of running a program."""

    stdout: str = ""
    stderr: str = ""
    returncode: int = 0
    timed_out: bool = False
    duration: float = 0.0
    command: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    @property
    def output(self) -> str:
        return (self.stdout + ("\n" if self.stdout and self.stderr else "") + self.stderr).strip()

    def summary(self, limit: int = 4000) -> str:
        status = "TIMED OUT" if self.timed_out else f"exit code {self.returncode}"
        parts = [f"{status} after {self.duration:.2f}s"]
        if self.stdout.strip():
            parts.append("--- stdout ---\n" + truncate(self.stdout.strip(), limit // 2, limit // 6))
        if self.stderr.strip():
            parts.append("--- stderr ---\n" + truncate(self.stderr.strip(), limit // 2, limit // 3))
        return "\n".join(parts)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ok"] = self.ok
        return d


_TEST_RUNNER = '''

if __name__ == "__main__":  # --- added by TritMind's sandbox: run every test_* function
    import sys as _sys, traceback as _tb, unittest as _ut
    _tests = [(_n, _f) for _n, _f in list(globals().items())
              if _n.startswith("test") and callable(_f) and not isinstance(_f, type)]
    _failed = 0
    for _n, _f in _tests:
        try:
            _f()
            print("PASS", _n)
        except Exception:
            _failed += 1
            print("FAIL", _n, file=_sys.stderr)
            _tb.print_exc()
    _total = len(_tests)
    _cases = [_c for _c in list(globals().values())
              if isinstance(_c, type) and issubclass(_c, _ut.TestCase) and _c is not _ut.TestCase]
    if _cases:
        _suite = _ut.TestSuite([_ut.defaultTestLoader.loadTestsFromTestCase(_c) for _c in _cases])
        _res = _ut.TextTestRunner(stream=_sys.stderr, verbosity=1).run(_suite)
        _failed += len(_res.failures) + len(_res.errors)
        _total += _res.testsRun
    print(f"{_total - _failed} passed, {_failed} failed")
    _sys.exit(1 if _failed else 0)
'''


class Sandbox:
    """Runs Python code and shell commands in ``workdir`` with timeouts and safety checks."""

    def __init__(
        self,
        workdir: str,
        timeout: int = 60,
        max_output: int = 20_000,
        python: str | None = None,
        confirm: Callable[[str], bool] | None = None,
        allow_shell: bool = True,
        log: LogFn | None = None,
    ):
        self.workdir = os.path.abspath(workdir)
        self.timeout = timeout
        self.max_output = max_output
        self.python = python or sys.executable
        self.confirm = confirm
        self.allow_shell = allow_shell
        self.log = ensure_log(log)
        self.runs_dir = os.path.join(self.workdir, ".runs")
        os.makedirs(self.runs_dir, exist_ok=True)

    # ---------------------------------------------------------------- paths & files
    def path(self, rel: str) -> str:
        """Resolve ``rel`` inside the workspace; refuses paths that escape it."""
        full = os.path.abspath(os.path.join(self.workdir, rel))
        if os.path.commonpath([full, self.workdir]) != self.workdir:
            raise PermissionError(f"path escapes the workspace: {rel}")
        return full

    def write_file(self, rel: str, content: str) -> str:
        full = self.path(rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        return full

    def read_file(self, rel: str) -> str:
        with open(self.path(rel), encoding="utf-8", errors="replace") as fh:
            return fh.read()

    # ---------------------------------------------------------------- safety gate
    def _gate(self, level: str, reason: str, what: str) -> ExecResult | None:
        if level == BLOCK:
            self.log("sandbox", f"blocked: {reason}", "warn")
            return ExecResult(stderr=f"Blocked for safety: this {reason}.", returncode=126, command=what)
        if level == CONFIRM:
            question = f"The AI wants to run something that {reason}:\n{truncate(what, 600)}\nAllow it?"
            if self.confirm is None or not self.confirm(question):
                self.log("sandbox", f"not run (needs your OK): {reason}", "warn")
                return ExecResult(stderr=f"Not run: it {reason} and the user did not approve it.", returncode=126, command=what)
        return None

    # ---------------------------------------------------------------- running
    def _new_run_dir(self) -> str:
        self._prune_runs()
        return tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=self.runs_dir)

    def _prune_runs(self, keep: int = 30) -> None:
        try:
            entries = sorted(os.listdir(self.runs_dir))
        except FileNotFoundError:
            os.makedirs(self.runs_dir, exist_ok=True)
            return
        for name in entries[:-keep] if len(entries) > keep else []:
            shutil.rmtree(os.path.join(self.runs_dir, name), ignore_errors=True)

    def _execute(self, argv: list[str] | str, cwd: str, timeout: int | None, stdin: str | None, shell: bool = False) -> ExecResult:
        timeout = timeout or self.timeout
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        kwargs: dict = {}
        if os.name == "posix":
            kwargs["start_new_session"] = True
        else:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        start = time.time()
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            shell=shell,
            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            **kwargs,
        )
        timed_out = False
        try:
            out, err = proc.communicate(input=stdin.encode("utf-8") if stdin is not None else None, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill_tree(proc)
            try:
                out, err = proc.communicate(timeout=5)
            except Exception:
                out, err = b"", b""
        dur = time.time() - start
        decode = lambda b: truncate((b or b"").decode("utf-8", "replace").replace("\r\n", "\n"), self.max_output, self.max_output // 3)  # noqa: E731
        res = ExecResult(
            stdout=decode(out),
            stderr=decode(err) + (f"\nTimeoutError: program did not finish within {timeout} seconds" if timed_out else ""),
            returncode=proc.returncode if proc.returncode is not None else -9,
            timed_out=timed_out,
            duration=dur,
            command=argv if isinstance(argv, str) else " ".join(argv),
        )
        return res

    @staticmethod
    def _kill_tree(proc: subprocess.Popen) -> None:
        try:
            if os.name == "posix":
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            else:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10)
        except Exception:
            pass
        try:
            proc.kill()
        except Exception:
            pass

    def run_python(
        self,
        code: str,
        timeout: int | None = None,
        stdin: str | None = None,
        filename: str = "main.py",
        args: list[str] | None = None,
        cwd: str | None = None,
    ) -> ExecResult:
        """Run ``code`` as a fresh Python program. The working directory is the workspace."""
        blocked = self._gate(*check_code_safety(code), what=code)
        if blocked:
            return blocked
        run_dir = self._new_run_dir()
        script = os.path.join(run_dir, filename)
        with open(script, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(code)
        self.log("sandbox", f"running {filename} ({len(code.splitlines())} lines)", "code")
        return self._execute([self.python, script, *(args or [])], cwd or self.workdir, timeout, stdin)

    def run_tests(self, code: str, tests: str, timeout: int | None = None, module_name: str = "solution") -> ExecResult:
        """Run ``tests`` against ``code`` in an isolated folder.

        ``code`` is saved as ``solution.py``; ``tests`` as ``test_solution.py`` with
        ``from solution import *`` added when missing. Every function whose name
        starts with ``test`` is called; plain top-level ``assert`` lines also work.
        Exit code 0 means every test passed.
        """
        blocked = self._gate(*check_code_safety(code + "\n" + tests), what=code)
        if blocked:
            return blocked
        run_dir = self._new_run_dir()
        with open(os.path.join(run_dir, f"{module_name}.py"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(code)
        header = "" if re.search(rf"^\s*(from|import)\s+{module_name}\b", tests, re.M) else f"from {module_name} import *  # noqa\n"
        test_file = os.path.join(run_dir, f"test_{module_name}.py")
        with open(test_file, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(header + tests + _TEST_RUNNER)
        self.log("sandbox", "running tests", "test")
        return self._execute([self.python, test_file], run_dir, timeout, None)

    def run_shell(self, command: str, timeout: int | None = None, cwd: str | None = None) -> ExecResult:
        """Run a shell command in the workspace (bash on Linux/macOS, cmd on Windows)."""
        if not self.allow_shell:
            return ExecResult(stderr="Shell commands are turned off (Config.allow_shell=False).", returncode=126, command=command)
        blocked = self._gate(*check_command_safety(command), what=command)
        if blocked:
            return blocked
        self.log("sandbox", f"$ {truncate(command, 200)}", "tool")
        return self._execute(command, cwd or self.workdir, timeout, None, shell=True)

    def pip_install(self, package: str, timeout: int = 600) -> ExecResult:
        """``pip install`` a package into the running Python (name/version spec only)."""
        if not re.fullmatch(r"[A-Za-z0-9_.\-\[\],<>=!~ ]+", package or ""):
            return ExecResult(stderr=f"Refusing odd package spec: {package!r}", returncode=126, command=package)
        self.log("sandbox", f"pip install {package}", "tool")
        return self._execute([self.python, "-m", "pip", "install", "--quiet", *package.split()], self.workdir, timeout, None)

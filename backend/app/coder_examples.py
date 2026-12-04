"""Training examples for the coding AI, written by a cloud AI (your Claude plan) and checked here before they're kept.

Kinds: html, css, threejs (whole files, in exactly the form Code asks for them), together (all of them in one app),
and tools (edits, repairs and play tests in Code, and building with the Visual App Builder), each in the exact words
and formats the app uses, so what it learns is what it'll be asked. Every edit is applied with the app's own edit code
before it's kept, so a broken example never gets in. Writes into a dataset as it goes; it can be stopped and run again
and carries on.

    python -m app.coder_examples --kind html --want 1500 --out <datasets>/code-html.jsonl --account <claude account id>
"""
import argparse
import json
import random
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

from .code_verify import Verifier
from .code_workflow import (EDIT_PROMPT, LOCK_NOTES, PLAY_TEST_PROMPT, REPAIR_PROMPT, apply_repair, build_prompt,
                            edit_scope, lock_guard, repair_context)

PER_CALL = 6
MAX_ANSWER = 6500  # characters: about what fits the training length with the question
THREE = "https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

RULES = ("Each file must be complete and runnable on its own, under 150 lines, with no eval, new Function or string "
         "timers, and a few console.assert checks of what it does (not of styles). No external files or services.")
BRIEFS = {
    "html": ("Write {n} different small web apps or games, each one complete HTML file with its CSS and JavaScript "
             "inside. Vary them widely (games, tools, forms, dashboards, toys, quizzes, timers, editors). " + RULES),
    "css": ("Write {n} different requests that are mostly about CSS: layouts (grid, flex), themes, animations, "
            "transitions, responsive design, buttons, cards, navigation, dark mode, hover effects. Each answer is one "
            "complete HTML file whose CSS does the work, with just enough HTML and JavaScript to show it. " + RULES),
    "threejs": ("Write {n} different small 3D scenes or games with three.js. Each answer is one complete HTML file that "
                f"loads three.js with <script src=\"{THREE}\"></script> (that exact URL, r128, the global THREE; no "
                "imports, no other scripts) and animates with requestAnimationFrame. Vary them: games, toys, "
                "visualisations, particles, simple physics, cameras, lights, materials. " + RULES.replace(
                    "No external files or services.", "Nothing external except that one three.js script.")),
    "together": ("Write {n} different apps that combine several skills at once in one complete HTML file: rich CSS "
                 "layout and animation with real JavaScript logic (state, saving with localStorage, keyboard and "
                 "mouse input), and in about a third of them a three.js scene (loaded with <script src=\"" + THREE +
                 "\"></script>, global THREE) as part of a bigger interface. " + RULES.replace(
                     "No external files or services.", "Nothing external except that one three.js script.")),
}
ASK_FORMAT = ("Reply with only JSON lines, one per example, no other text: "
              '{"ask": "what a person would type, casual and specific", "answer": "the complete file"}')

TOOL_BRIEFS = {
    "edit": ("Write {n} examples of changing an existing small web app in place. Each has: source (a complete working "
             "HTML file, 40 to 110 lines, a game or tool), ask (what the person wants changed, casual: some only about "
             "the look, some only about how it works, some adding something new, like 'add a shop', 'make the buttons "
             "round', 'the score doesn't reset'), and changes (the edits that do it, as line edits on the numbered "
             "source). Reply with only JSON lines: "
             '{"source": "...", "ask": "...", "changes": [{"line": 12, "replace": "the whole new line"}, '
             '{"lines": [20, 24], "replace": "new lines 20 to 24"}, {"insert_after": 30, "text": "added lines"}]}. '
             "Line numbers count from 1 in source. Make only the edits the ask needs; keep everything else."),
    "repair": ("Write {n} examples of fixing a broken small web app. Each has: source (a complete HTML file, 30 to 100 "
               "lines, with one or two real bugs that throw an error when run, like a typo in a name, a missing "
               "bracket, calling something before it exists, a null element), errors (what the browser reports: "
               '[{"line": 17, "message": "Uncaught ReferenceError: scroe is not defined"}]), and changes (the line '
               "edits that fix it). Reply with only JSON lines: "
               '{"source": "...", "errors": [...], "changes": [{"line": 17, "replace": "the whole fixed line"}]}'),
    "play": ("Write {n} examples of play-testing a small web app. Each has: source (a complete working HTML file, 30 to "
             "100 lines, with buttons or inputs that change what's shown), what (what it should do, one sentence), and "
             "checks (1 to 3: click a control by CSS selector, then an element to look at and the text it will contain "
             "after the click, only when certain). Use only ids and classes that are in the source. Reply with only "
             'JSON lines: {"source": "...", "what": "...", "checks": [{"click": "#add", "selector": "#count", "text": "1"}]}'),
    "builder": ("Write {n} examples of an AI building and testing an app in the Visual App Builder, using only these "
                "actions:\n{actions}\nComponent ids come back from add_component as c1, c2, ... in order. Each example "
                "has: ask (what the person wants), steps (the actions in order, each {\"name\", \"args\", \"result\"} "
                "with a realistic result), and reply (one or two sentences to the person). Every example ends by "
                "testing the app with try_app (pressing its buttons, typing in its inputs) and, if the test shows "
                "something wrong, fixing it and testing again. Component types: {types}. Reply with only JSON lines: "
                '{"ask": "...", "steps": [{"name": "add_component", "args": {...}, "result": {"id": "c1"}}], "reply": "..."}'),
}
BUILDER_SYSTEM = ("You are the AI in Shared Canvas, working in the Visual App Builder tool. Build what the person asks "
                  "with invoke_action, one action at a time, then test the finished app with try_app (press its "
                  "buttons, type in its inputs) and fix anything that didn't work before you reply. Never use the "
                  "screen or mouse for this: the actions do everything. Reply briefly when it's done.")


def builder_actions(root: Path) -> dict[str, str]:
    """The Visual App Builder's actions and what each does, from the tool itself."""
    page = (root / "sample_tools" / "app_builder.html").read_text("utf-8")
    block = page[page.index("actions: {", page.index("A drag-and-drop app builder")):]
    return dict(re.findall(r"^\s{4}(\w+): \{ description: \"((?:[^\"\\]|\\.)*)\"", block[:6000], re.M))


def builder_types(root: Path) -> str:
    page = (root / "sample_tools" / "app_builder.html").read_text("utf-8")
    found = re.findall(r"^\s{4}(\w+): \{ g: \d+, i: \"[^\"]*\", n: \"([^\"]+)\", d: \"([^\"]*)\"", page, re.M)
    return "; ".join(f"{key} ({name}: {about})" for key, name, about in found[:80]) or "button, text, input, label, box"


def ask_claude(command: list[str], env: dict, prompt: str, model: str) -> str:
    done = subprocess.run([*command, "-p", "--output-format", "json", "--no-session-persistence", "--model", model,
                           "--tools", ""], input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env, timeout=900, creationflags=NO_WINDOW)
    try:
        reply = json.loads(done.stdout[done.stdout.find("{"):])
    except ValueError:
        raise RuntimeError((done.stderr or done.stdout)[-300:] or "no reply")
    if reply.get("is_error"):
        raise RuntimeError(str(reply.get("result"))[:300])
    return str(reply.get("result") or "")


LIMIT_WORDS = re.compile(r"hit your .{0,20}limit|usage limit|rate limit|resets \d", re.I)


def room_left(accounts, account: dict, five_hour_cap: int, weekly_cap: int) -> tuple[bool, float, str]:
    """Whether the plan has room for this, leaving the rest to you: (ok, seconds to wait, why). Reading the plan's
    usage is free (Claude Code's own /usage)."""
    import asyncio
    try:
        found = asyncio.run(accounts._claude_usage(account))
    except Exception:
        found = {}
    windows = found.get("windows") or []
    if not any(w["name"] == "5-hour limit" for w in windows):
        # Couldn't read the usage: wait and look again rather than carry on blind (reading it is free; guessing
        # isn't, it ran a whole 5-hour window to the limit once).
        return False, 300.0, "couldn't read the plan's usage"
    for w in windows:
        cap = five_hour_cap if w["name"] == "5-hour limit" else weekly_cap if w["name"] == "Weekly limit" else None
        if cap is not None and w["used"] >= cap:
            wait = max(300.0, (w["resets"] or 0) - time.time() + 60) if w.get("resets") else 900.0
            return False, min(wait, 6 * 3600), f"{w['name']} at {w['used']}% (this pauses at {cap}%)"
    return True, 0, ""


def json_lines(text: str) -> list[dict]:
    rows, decoder = [], json.JSONDecoder()
    text = re.sub(r"```(?:json|jsonl)?", "", text)
    at = 0
    while (start := text.find("{", at)) != -1:
        try:
            obj, end = decoder.raw_decode(text, start)
        except ValueError:
            at = start + 1
            continue
        if isinstance(obj, dict):
            rows.append(obj)
        at = end
    return rows


def whole_file_row(kind: str, item: dict) -> dict | None:
    ask, answer = str(item.get("ask") or "").strip(), str(item.get("answer") or "").strip()
    if not ask or not answer or len(answer) > MAX_ANSWER or not re.search(r"<!doctype html|<html", answer, re.I):
        return None
    if re.search(r"\beval\s*\(|new Function|setTimeout\(\s*['\"]", answer):
        return None
    scripts = re.findall(r"<script[^>]*\bsrc=\"([^\"]+)\"", answer)
    if any(s != THREE for s in scripts) or (kind == "threejs" and THREE not in scripts):
        return None
    return {"messages": [{"role": "system", "content": build_prompt("html")},
                         {"role": "user", "content": f"{ask}\n\nCurrent source:\n"},
                         {"role": "assistant", "content": answer}], "kind": kind}


def tool_row(sub: str, item: dict, actions: dict) -> dict | None:
    try:
        if sub in ("edit", "repair"):
            source = str(item["source"]).strip("\n")
            answer = json.dumps({"changes": item["changes"]}, ensure_ascii=False)
            if sub == "edit":
                ask = str(item["ask"]).strip()
                scope = edit_scope(ask)
                apply_repair(source, answer, lock_guard(source, scope))  # refused edits never become lessons
                system = EDIT_PROMPT + (f"\n\n{LOCK_NOTES[scope]}" if scope else "")
                user = f"{ask}\n\nCurrent source:\n{repair_context(source, [], limit=24000)}"
            else:
                errors = [e for e in item["errors"] if isinstance(e, dict) and isinstance(e.get("line"), int)]
                if not errors:
                    return None
                fixed, lines = apply_repair(source, answer)
                if not set(lines) & {e["line"] for e in errors}:
                    return None  # a fix that doesn't touch the broken line isn't a fix
                relevant = {"errors": errors, "message": None, "syntax_checked": None}
                system = REPAIR_PROMPT
                user = (f"Fix the errors in Code.\n\nLatest run diagnostics:\n{json.dumps(relevant, ensure_ascii=False)}"
                        f"\n\nCurrent source:\n{repair_context(source, errors)}")
            if len(source) > 7000:
                return None
            return {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user},
                                 {"role": "assistant", "content": answer}], "kind": f"tools-{sub}"}
        if sub == "play":
            source, checks = str(item["source"]), item["checks"]
            if not isinstance(checks, list) or not checks or len(source) > 7000:
                return None
            used = {m[2] for c in checks if isinstance(c, dict)
                    for m in re.finditer(r"([#.])([\w-]+)", " ".join(str(c.get(k, "")) for k in ("click", "selector")))}
            if not all(isinstance(c, dict) and c.get("selector") for c in checks) or \
                    any(not re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", source) for n in used):
                return None
            return {"messages": [{"role": "system", "content": PLAY_TEST_PROMPT},
                                 {"role": "user", "content": f"What it should do: {item['what']}\n\nThe code:\n{source}"},
                                 {"role": "assistant", "content": json.dumps({"checks": checks[:3]}, ensure_ascii=False)}],
                    "kind": "tools-play"}
        if sub == "builder":
            steps = [s for s in item["steps"] if isinstance(s, dict)]
            if not steps or any(s.get("name") not in actions for s in steps) or steps[-1].get("name") != "try_app" and \
                    not any(s.get("name") == "try_app" for s in steps[-3:]):
                return None
            listing = "; ".join(f"{k}: {v}" for k, v in actions.items())
            tools = [{"type": "function", "function": {"name": "invoke_action", "description": f"Run an action defined by the tool. Available: {listing}",
                                                         "parameters": {"type": "object", "properties": {
                                                             "name": {"type": "string", "enum": list(actions)},
                                                             "args": {"type": "object", "description": "Action arguments"}},
                                                             "required": ["name"]}}}]
            chat = [{"role": "system", "content": BUILDER_SYSTEM}, {"role": "user", "content": str(item["ask"])}]
            for s in steps[:24]:
                chat.append({"role": "assistant", "content": "", "tool_calls": [{"type": "function", "function": {
                    "name": "invoke_action", "arguments": {"name": s["name"], "args": s.get("args") or {}}}}]})
                chat.append({"role": "tool", "content": json.dumps(s.get("result", {"ok": True}), ensure_ascii=False)[:1500]})
            chat.append({"role": "assistant", "content": str(item.get("reply") or "Done.")})
            return {"messages": chat, "tools": tools, "kind": "tools-builder"}
    except (KeyError, TypeError, ValueError):
        return None
    return None


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--kind", required=True, choices=[*BRIEFS, "tools"])
    p.add_argument("--want", type=int, default=1500)
    p.add_argument("--out", required=True)
    p.add_argument("--account", required=True, help="the id of one of your Claude accounts in Shared Canvas")
    p.add_argument("--model", default="sonnet")
    p.add_argument("--parallel", type=int, default=3)
    p.add_argument("--accounts", help="Shared Canvas's ai_accounts.json (default: this copy's data folder)")
    p.add_argument("--five-hour-cap", type=int, default=50, help="pause while the plan's 5-hour limit is at least this %%")
    p.add_argument("--weekly-cap", type=int, default=80, help="pause while the plan's weekly limit is at least this %%")
    p.add_argument("--focus", default="", help="extra topic focus added to the brief")
    p.add_argument("--verify", action="store_true", help="run and screenshot-check whole-file examples in headless Edge")
    a = p.parse_args()

    root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root))
    from app.gateway import cli
    cli.ACCOUNTS = cli.AiAccounts(Path(a.accounts) if a.accounts else root / "data" / "ai_accounts.json")
    account = cli.ACCOUNTS.get(a.account)
    command = cli.program("claude")
    if not account or account["brand"] != "claude" or not command:
        raise SystemExit("That Claude account isn't set up in Shared Canvas.")
    env = cli.ACCOUNTS.env(account)

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    about = out.with_suffix(".about.json")
    have = out.read_text("utf-8").splitlines() if out.exists() else []
    seen = [json.loads(line)["messages"][1]["content"][:80] for line in have[-400:] if line.strip()]
    verify_on = bool(a.verify and a.kind != "tools")
    about.write_text(json.dumps({"mine": True, "kind": "text", "for": f"Coder training: {a.kind} examples written by Claude",
                                 "writing": True, "want": a.want, "verified": verify_on, "created": time.time()}), "utf-8")
    actions = builder_actions(root)
    subs = ["edit", "repair", "play", "builder"]
    started, calls, failures = time.time(), 0, 0

    def one(number: int) -> list[dict]:
        sub = subs[number % len(subs)] if a.kind == "tools" else None
        avoid = "\n".join(f"- {s}" for s in random.sample(seen, min(40, len(seen))))
        # plain replacing, not str.format: the briefs show JSON, whose braces format would take for blanks
        if sub:
            brief = (TOOL_BRIEFS[sub].replace("{n}", str(PER_CALL))
                     .replace("{actions}", "\n".join(f"- {k}: {v}" for k, v in actions.items()))
                     .replace("{types}", builder_types(root)))
        else:
            brief = BRIEFS[a.kind].replace("{n}", str(PER_CALL)) + "\n" + ASK_FORMAT
        if a.focus:
            brief += f"\nFocus every example on: {a.focus}"
        prompt = f"{brief}\n\nMake them different from these earlier ones:\n{avoid or '- (none yet)'}\n\nBatch {number}."
        text = ask_claude(command, env, prompt, a.model)
        made = [tool_row(sub, item, actions) if sub else whole_file_row(a.kind, item) for item in json_lines(text)]
        return [m for m in made if m]

    rejects_path = out.with_suffix(".rejects.jsonl")
    with out.open("a", encoding="utf-8") as f, ThreadPoolExecutor(max(1, min(4, a.parallel))) as pool, \
            (Verifier() if verify_on else nullcontext()) as verifier:
        number = len(have)
        while len(have) < a.want and failures < 8:
            ok, wait, why = room_left(cli.ACCOUNTS, account, a.five_hour_cap, a.weekly_cap)
            if not ok:
                print(json.dumps({"paused": why, "minutes": round(wait / 60)}), flush=True)
                time.sleep(wait)
                continue
            batch = list(pool.map(lambda n: _safe(one, n), range(number, number + a.parallel)))
            if any(r == "limit" for r in batch):
                print(json.dumps({"paused": "the plan's limit was reached", "minutes": 15}), flush=True)
                time.sleep(900)  # a limit isn't a failure: wait for it, then carry on
                batch = [r for r in batch if r != "limit"]
                if not batch:
                    continue
            number += a.parallel
            calls += a.parallel
            for rows in batch:
                if rows is None:
                    failures += 1
                    continue
                failures = 0
                for row in rows:
                    if len(have) >= a.want:
                        break
                    if verifier is not None:
                        vkind = "threejs" if a.kind == "threejs" else "html"
                        res = verifier.verify_html(row["messages"][-1]["content"], vkind)
                        if not res["ok"]:
                            with rejects_path.open("a", encoding="utf-8") as rf:
                                rf.write(json.dumps({**row, "reasons": res["reasons"], "errors": res["errors"]}, ensure_ascii=False) + "\n")
                            continue
                    line = json.dumps(row, ensure_ascii=False)
                    f.write(line + "\n")
                    have.append(line)
                    seen.append(row["messages"][1]["content"][:80])
            f.flush()
            print(json.dumps({"kind": a.kind, "have": len(have), "want": a.want, "calls": calls,
                              "minutes": round((time.time() - started) / 60, 1)}), flush=True)
            if all(r is None for r in batch):
                time.sleep(300)  # probably the plan's limit: wait, then try again
    about.write_text(json.dumps({"mine": True, "kind": "text", "for": f"Coder training: {a.kind} examples written by Claude",
                                 "writing": False, "complete": len(have) >= a.want, "want": a.want, "verified": verify_on,
                                 "created": time.time()}), "utf-8")


def _safe(fn, n):
    try:
        return fn(n)
    except Exception as e:  # one failed call doesn't stop the rest
        print(json.dumps({"failed": str(e)[:300]}), flush=True)
        return "limit" if LIMIT_WORDS.search(str(e)) else None


if __name__ == "__main__":
    main()

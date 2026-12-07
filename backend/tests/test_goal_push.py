"""Goal pushes graded by strict reviewers, and loops that always end."""
import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import coding_harness, commands as commands_mod, main
from app.commands import Commands, Loop, parse_runs
from app.settings import Settings

HARNESS = main.ROOT.parent / "harness-rs"
EXE = HARNESS / "target" / "release" / "sc-harness.exe"
SHOT = HARNESS / "shot" / "target" / "release" / "sc-shot.exe"


def _commands(**ctx):
    said = []
    cmds = Commands(SimpleNamespace(**ctx))

    async def say(actor, text):
        said.append(text)

    cmds._say = say
    cmds._chat = lambda actor: (None, "chat-1")
    return cmds, said


def test_loops_end_by_themselves():
    sent = []

    async def submit(text, actor):
        sent.append(text)

    cmds, said = _commands(submit=submit)
    loop = Loop("l1", None, 0, "check the news", max_runs=3, ends_at=time.time() + 100)
    cmds.loops[loop.id] = loop
    asyncio.run(cmds._run_loop(loop))
    assert sent.count("check the news") == 3 and loop.id not in cmds.loops and "after its 3 runs" in said[-1]
    # A long interval whose next run would land after the deadline: it ends now instead of waiting.
    late = Loop("l2", None, 50, "later", max_runs=100, ends_at=time.time() + 10)
    cmds.loops[late.id] = late
    started = time.monotonic()
    asyncio.run(cmds._run_loop(late))
    assert sent.count("later") == 1 and time.monotonic() - started < 5 and "a day" in said[-1]
    assert parse_runs("x10 check the news") == (10, "check the news")
    assert parse_runs("5 times do it") == (5, "do it") and parse_runs("check it") == (None, "check it")


def test_new_loops_get_a_run_limit_and_a_deadline():
    async def submit(text, actor):
        pass

    cmds, said = _commands(submit=submit)

    async def go():
        await cmds.cmd_loop("10s x500 check the news", None)
        await cmds.cmd_loop("1h check the mail", None)
        made = list(cmds.loops.values())
        cmds.stop_loops_of(None)
        return made

    made = asyncio.run(go())
    assert made[0].max_runs == commands_mod.LOOP_MAX_RUNS["host"], "capped at the hard maximum"
    assert made[1].max_runs == commands_mod.LOOP_RUNS["host"]
    assert all(m.ends_at - time.time() <= commands_mod.LOOP_MAX_SECONDS for m in made)
    assert "runs at most" in said[0]


def _push_ctx(prompts):
    async def submit(text, actor):
        prompts.append(text)

    return dict(submit=submit, agent=SimpleNamespace(busy=False, user_busy=lambda a: False, cancel=lambda a: None),
                tasks=SimpleNamespace(goal=lambda a, c: "make the pricing page look professional"),
                workspace_of=lambda a: SimpleNamespace(state={"code": "<html><body>hi</body></html>", "language": "html"}), runner=None)


def _verdict(score, keep, reason, passed=False, fixes=""):
    return {"score": score, "passed": passed, "vision": True, "shot": {"ok": True}, "fix_list": fixes,
            "reviews": [{"reviewer": "visual", "score": score, "verdict": "harsh words"}], "decision": {"keep_going": keep, "reason": reason}}


def test_goal_push_feeds_the_fix_list_back_and_stops_on_a_pass(monkeypatch):
    prompts = []
    verdicts = iter([_verdict(40, True, "round 2 of 5 next", fixes="- [critical] text overlaps: \"Choose\" and \"Simple\" → fix the layout"),
                     _verdict(70, True, "round 3 of 5 next", fixes="- [major] contrast 2.1:1 → darken the text"),
                     _verdict(91, False, "the reviewers passed it", passed=True)])

    async def critique(goal, code, language, scores, r, rounds):
        assert language == "html" and code.startswith("<html>")
        return next(verdicts)

    monkeypatch.setattr(coding_harness, "critique", critique)
    monkeypatch.setattr(coding_harness, "critique_unavailable", lambda: None)
    cmds, said = _commands(**_push_ctx(prompts))

    async def go():
        await cmds.cmd_goal("push 5", None)
        await cmds.pushes[None]

    asyncio.run(go())
    assert prompts[0] == "make the pricing page look professional"
    assert "text overlaps" in prompts[1] and "40/100" in prompts[1] and "contrast" in prompts[2] and len(prompts) == 3
    assert "Round 1/5: 40/100" in said[1] and "the reviewers passed it" in said[-1] and "40 → 70 → 91" in said[-1]


def test_goal_push_never_runs_past_its_rounds_and_can_be_stopped(monkeypatch):
    prompts = []

    async def critique(*a):
        return _verdict(30, True, "keep going")  # a reviewer that would go forever

    monkeypatch.setattr(coding_harness, "critique", critique)
    monkeypatch.setattr(coding_harness, "critique_unavailable", lambda: None)
    cmds, said = _commands(**_push_ctx(prompts))

    async def go():
        await cmds.cmd_goal("push 99", None)  # asked for 99: capped at the maximum
        await cmds.pushes[None]

    asyncio.run(go())
    assert len(prompts) == commands_mod.PUSH_MAX_ROUNDS and "round limit" in said[-1]
    with pytest.raises(ValueError, match="only the host"):
        asyncio.run(cmds.cmd_goal("push", "0123456789abcdef0123456789abcdef"))
    monkeypatch.setattr(coding_harness, "critique_unavailable", lambda: "turn it on first")
    with pytest.raises(ValueError, match="turn it on"):
        asyncio.run(cmds.cmd_goal("push", None))


class _Reviewer(BaseHTTPRequestHandler):
    """A stand-in model that would wave anything through (95, no defects): the measurements must still fail it."""
    seen_images = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        user = body["messages"][1]["content"]
        _Reviewer.seen_images.append(isinstance(user, list) and any(p.get("type") == "image_url" for p in user))
        verdict = json.dumps({"score": 95, "defects": [], "verdict": "looks great"})
        chunk = json.dumps({"choices": [{"delta": {"content": verdict}}]})
        last = json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}], "timings": {"cache_n": 0, "prompt_n": 50, "predicted_n": 20, "prompt_ms": 5.0}})
        out = f"data: {chunk}\n\ndata: {last}\n\ndata: [DONE]\n\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


@pytest.mark.skipif(not (EXE.exists() and SHOT.exists()), reason="needs sc-harness and sc-shot built (release)")
def test_real_reviewers_see_a_broken_page_and_fail_it(tmp_path, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Reviewer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("SC_CODING_HARNESS", "1")
        monkeypatch.setenv("SC_SHOT", str(SHOT))
        s = Settings(tmp_path / "settings.json")
        monkeypatch.setattr(main, "settings", s)
        monkeypatch.setattr(main, "HARNESS_WORKSPACE", tmp_path / "work")
        main._offer_rust_harness()
        (tmp_path / "work").mkdir(exist_ok=True)
        coding_harness.sync(s, EXE, tmp_path / "work", tmp_path / "harness")
        monkeypatch.setattr(coding_harness, "llm_source", lambda: {"base": f"http://127.0.0.1:{server.server_port}/v1"})
        broken = ("<!doctype html><html><body style='margin:0'><h1 style='position:absolute;top:10px;left:20px'>Choose your plan</h1>"
                  "<p style='position:absolute;top:18px;left:30px'>Simple pricing for everyone</p>"
                  "<div style='width:2400px;margin-top:90px'>three cards in a row</div><script>document.querySelector('#buy').onclick=null</script></body></html>")
        v = asyncio.run(coding_harness.critique("a clean, professional pricing page", broken, "html", [], 1, 3))
        assert "error" not in v, v
        assert v["vision"] is True and any(_Reviewer.seen_images), "the visual inspector was sent the screenshot"
        visual = next(r for r in v["reviews"] if r["reviewer"] == "visual")
        assert visual["score"] <= 50 and visual["capped_by"], visual
        assert not v["passed"] and v["score"] <= 40, "a lenient model can't pass a page that measures broken"
        assert "overlaps" in v["fix_list"] and "runtime error" in v["fix_list"]
        assert v["decision"]["keep_going"] is True
        text = coding_harness.describe_round(1, 3, v)
        assert "Round 1/3" in text and "Fix list" in text and "capped" in text
    finally:
        server.shutdown()

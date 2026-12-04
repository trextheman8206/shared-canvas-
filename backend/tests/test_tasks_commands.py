"""Continue really continues, plans get finished, steps are the person's to set, and commands all exist.
Uses a scripted model: nothing touches the real desktop."""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from app.commands import LIST, NAMES, Commands  # noqa: E402
from app.gateway.base import Completion, ToolCall  # noqa: E402
from app.overlay import NullOverlay  # noqa: E402
from app.tasks import Tasks, earlier_request, fill_command, is_continue  # noqa: E402


@pytest.fixture()
def tasks(tmp_path):
    return Tasks(tmp_path / "tasks.json")


def scripted_turn(replies, request, history=None, tasks=None, make_plan=None, prefs=None):
    """One host turn. Each reply is a Completion, or a function taking the messages and returning one."""
    from app import main
    agent = main.agent
    script, seen, chats, offered, events = list(replies), [], [], [], []

    async def fake_complete(tier, messages, tools, telemetry):
        seen.append(messages)
        offered.append({t["name"] for t in tools})
        reply = script.pop(0) if script else Completion(content="All finished.")
        return reply(messages) if callable(reply) else reply

    async def capture(msg):
        events.append(msg)
        if msg.get("type") == "chat" and msg.get("role") in ("assistant", "system"):
            chats.append(msg["text"])

    async def fake_files(actor=None, chats_only=False):
        return None

    saved = (main.gateway.complete, agent.computer_mode, agent.profile, agent.hub.broadcast, main.computer.overlay, agent.history, agent.memories, agent.tasks, agent.on_files_changed)
    saved_prefs = main.prefs.get(None)
    main.gateway.complete = fake_complete
    agent.computer_mode, agent.profile, agent.memories = "off", None, None
    agent.hub.broadcast = capture
    main.computer.overlay = agent.computer.overlay = NullOverlay()
    agent.history = list(history or [])
    agent.tasks = tasks or agent.tasks
    agent.on_files_changed = fake_files
    if prefs:
        main.prefs.update(None, prefs)
    try:
        chat_id = agent._active_chat(None)
        if make_plan:
            make_plan(agent.tasks, chat_id)

        async def go():
            plan = agent.tasks.plan(None, chat_id)
            if request == "continue" and plan and plan.get("approved"):
                assert agent.resume_plan(plan["id"])
            else:
                agent.submit(request)
            await agent._task
        asyncio.run(go())
        return {"chats": chats, "seen": seen, "offered": offered, "events": events, "history": list(agent.history), "chat_id": chat_id, "tasks": agent.tasks}
    finally:
        main.prefs.update(None, {k: saved_prefs[k] for k in ("steps", "plan", "auto_plan")})
        (main.gateway.complete, agent.computer_mode, agent.profile, agent.hub.broadcast, main.computer.overlay, agent.history, agent.memories, agent.tasks, agent.on_files_changed) = saved
        agent.computer.overlay = main.computer.overlay


def test_what_counts_as_continue():
    for yes in ("continue", "Continue.", "keep going please", "continue from where you left off", "please continue", "go on", "ok continue", "carry on", "resume", "finish it", "do the rest"):
        assert is_continue(yes), yes
    for no in ("continue the story about a dragon who lost his hat", "what does continue do in python", "make it blue", "go to netflix"):
        assert not is_continue(no), no


def test_earlier_request_skips_continues():
    history = [{"role": "user", "content": "build me a snake game"}, {"role": "assistant", "content": "ok"}, {"role": "user", "content": "continue"},
               {"role": "assistant", "content": "ok"}, {"role": "user", "content": "keep going"}]
    assert earlier_request(history) == "build me a snake game"


def test_continue_gets_the_tools_of_the_job_it_continues():
    """The bug: "continue" has none of the words that switch tools on, so the model could only say it had done the work."""
    history = [{"role": "user", "content": "save a file called snake.html with a snake game"}, {"role": "assistant", "content": "[No tools ran this turn, so nothing was changed.]\nI've saved it."}]
    save = ToolCall(id="s1", name="save_file", arguments={"name": "snake.html", "text": "<html></html>"})
    done = scripted_turn([Completion(content="", tool_calls=[save]), Completion(content="It's saved now.")], "continue", history=history)
    assert "save_file" in done["offered"][0], "file tools must be there on a continue"
    words = str(done["seen"][0][-1]["content"])
    assert "snake.html" in words and "earlier request" in words
    assert done["chats"] == ["It's saved now."]
    assert done["history"][-1]["content"].startswith("[Tools that really ran this turn: save_file snake.html]")


def test_continue_that_only_claims_work_is_pushed_then_reported():
    history = [{"role": "user", "content": "save a file called a.txt"}, {"role": "assistant", "content": "ok"}]
    lie = Completion(content="I've added everything you asked for.")
    done = scripted_turn([lie, lie, lie], "continue", history=history)
    pushed = [m[-1]["content"] for m in done["seen"][1:]]
    assert any("no tool ran" in p for p in pushed)
    assert done["chats"][0].startswith("I have to be honest")
    assert done["history"][-1]["content"].startswith("[No tools ran this turn")


def test_plan_runs_until_every_step_is_done(tasks):
    def plan(store, chat):
        store.start_plan(None, chat, "make three things", ["first", "second", "third"], approved=True)
    calls = [ToolCall(id=f"c{i}", name="save_file", arguments={"name": f"{i}.txt", "text": "x"}) for i in range(3)]
    done = scripted_turn([Completion(content="", tool_calls=[calls[0]]), Completion(content="Finished the first."),
                          Completion(content="", tool_calls=[calls[1]]), Completion(content="Finished the second."),
                          Completion(content="", tool_calls=[calls[2]]), Completion(content="Finished the third.")],
                         "continue", tasks=tasks, make_plan=plan)
    final = tasks.plan(None, done["chat_id"])
    assert [s["status"] for s in final["steps"]] == ["done", "done", "done"]
    assert final["status"] == "done"
    assert any("Now do step 2: second" in m[0]["content"] for m in done["seen"])
    assert done["chats"] == ["Finished the first.", "Finished the second.", "Finished the third."]
    assert all(not any("Now do step" in msg["content"] for msg in messages if msg["role"] == "user") for messages in done["seen"])
    assert any(e.get("type") == "task_plan" for e in done["events"])


def test_the_ai_ticking_off_steps_itself_keeps_going(tasks):
    """It crashed here on a real model: the AI saved a file, called plan_steps, and the turn died."""
    def plan(store, chat):
        store.start_plan(None, chat, "job", ["first", "second"], approved=True)
    save = lambda i: Completion(content="", tool_calls=[ToolCall(id=f"s{i}", name="save_file", arguments={"name": f"{i}.txt", "text": "x"})])  # noqa: E731
    tick = lambda i: Completion(content="", tool_calls=[ToolCall(id=f"t{i}", name="plan_steps", arguments={"done": [i]})])  # noqa: E731
    done = scripted_turn([save(1), tick(1), save(2), tick(2), Completion(content="All done.")], "continue", tasks=tasks, make_plan=plan)
    assert done["chats"] == ["All done."], done["chats"]
    assert all(s["status"] == "done" for s in tasks.plan(None, done["chat_id"])["steps"])


def test_users_can_tick_steps_and_save_commands_too(tasks):
    from app import main
    agent = main.agent
    user = "d" * 32
    chat = agent.chats.book(user).index["active"]
    saved_tasks, saved_complete, saved_broadcast = agent.tasks, main.gateway.complete, agent.hub.broadcast
    agent.tasks = tasks
    plan = tasks.start_plan(user, chat, "job", ["only step"], approved=True)
    script = [Completion(content="", tool_calls=[ToolCall(id="t", name="plan_steps", arguments={"done": [1]})]),
              Completion(content="", tool_calls=[ToolCall(id="c", name="save_command", arguments={"name": "recap", "prompt": "Summarize", "about": "x"})]),
              Completion(content="Done.")]
    said = []

    async def fake_complete(tier, messages, tools, telemetry):
        return script.pop(0)

    async def capture(msg):
        if msg.get("type") == "chat" and msg.get("role") in ("assistant", "system"):
            said.append(msg["text"])
    main.gateway.complete, agent.hub.broadcast = fake_complete, capture
    try:
        async def go():
            assert agent.resume_plan(plan["id"], user)
            await agent.user_tasks[user]
        asyncio.run(go())
    finally:
        agent.tasks, main.gateway.complete, agent.hub.broadcast = saved_tasks, saved_complete, saved_broadcast
    assert said == ["Done."], said
    assert tasks.plan(user, chat)["steps"][0]["status"] == "done"
    assert "recap" in tasks.commands_of(user)


def test_approved_plan_cannot_grow_while_it_works(tasks):
    def plan(store, chat):
        store.start_plan(None, chat, "job", ["first"], approved=True)
    box = {}

    def add_then_work(messages):
        with pytest.raises(ValueError, match="locked"):
            box["tasks"].add_step(None, box["chat"], "a step I just added")
        return Completion(content="", tool_calls=[ToolCall(id="a", name="save_file", arguments={"name": "a.txt", "text": "x"})])

    def setup(store, chat):
        plan(store, chat)
        box.update(tasks=store, chat=chat)
    done = scripted_turn([add_then_work, Completion(content="One done.")],
                         "continue", tasks=tasks, make_plan=setup)
    assert all(s["status"] == "done" for s in tasks.plan(None, done["chat_id"])["steps"])
    assert [s["text"] for s in tasks.plan(None, done["chat_id"])["steps"]] == ["first"]


def test_stuck_step_says_so_and_keeps_the_plan(tasks):
    def plan(store, chat):
        store.start_plan(None, chat, "job", ["impossible"], approved=True)
    lie = Completion(content="I can't do that, sorry.")
    done = scripted_turn([lie, lie, lie, lie], "continue", tasks=tasks, make_plan=plan)
    assert "stuck on step 1" in done["chats"][-1]
    assert tasks.plan(None, done["chat_id"])["status"] == "paused"


def test_an_old_plan_doesnt_take_over_a_new_question(tasks):
    def plan(store, chat):
        store.start_plan(None, chat, "job", ["first"])
    done = scripted_turn([Completion(content="Paris.")], "what is the capital of france", tasks=tasks, make_plan=plan, prefs={"auto_plan": False})
    assert done["chats"] == ["Paris."]
    assert tasks.plan(None, done["chat_id"])["steps"][0]["status"] == "todo"


def test_plan_off_ignores_retired_automatic_preference(tasks):
    done = scripted_turn([Completion(content="Here are the options.")], "Analyze and design a full gardening app.",
                         tasks=tasks, prefs={"plan": False, "auto_plan": True})
    assert done["chats"] == ["Here are the options."]
    assert tasks.plan(None, done["chat_id"]) is None
    assert not any(event["type"] == "plan_request" for event in done["events"])
    assert "plan_steps" not in done["offered"][0]


def test_an_unapproved_old_plan_cannot_resume(tasks):
    def plan(store, chat):
        store.start_plan(None, chat, "write a report", ["unfinished"])

    done = scripted_turn([Completion(content="Which report?")], "continue", tasks=tasks, make_plan=plan)
    assert "plan_steps" not in done["offered"][0]
    assert tasks.plan(None, done["chat_id"])["steps"][0]["status"] == "todo"


def test_saving_files_works_with_computer_control_off():
    done = scripted_turn([Completion(content="", tool_calls=[ToolCall(id="s", name="save_file", arguments={"name": "a.txt", "text": "x"})]), Completion(content="Saved.")],
                         "save three text files for me", prefs={"auto_plan": False})
    assert done["chats"] == ["Saved."]
    refused = scripted_turn([], "open netflix for me", prefs={"auto_plan": False})
    assert any("Computer control is off" in str(e.get("text")) for e in refused["events"])


def test_more_than_six_steps_and_the_person_sets_the_limit():
    from app.agent import MAX_STEPS
    assert MAX_STEPS > 6
    call = lambda i: ToolCall(id=f"n{i}", name="task_notes", arguments={"notes": str(i)})  # noqa: E731
    long = [Completion(content="", tool_calls=[ToolCall(id=f"s{i}", name="save_file", arguments={"name": f"{i}.txt", "text": "x"})]) for i in range(12)]
    done = scripted_turn([*long, Completion(content="Twelve files saved.")], "write twelve notes", prefs={"auto_plan": False})
    assert done["chats"] == ["Twelve files saved."]
    limited = scripted_turn(long[:5], "write some notes", prefs={"steps": 3, "auto_plan": False})
    assert "Stopped after 3 steps" in limited["chats"][0] and "continue" in limited["chats"][0]
    del call


def test_plan_store_edits(tasks):
    with pytest.raises(ValueError):
        tasks.add_step(None, "abc", " ")
    plan = tasks.add_step(None, "abc", "my own step")
    assert plan["status"] == "paused" and len(plan["steps"]) == 1
    tasks.add_step(None, "abc", "another")
    tasks.edit_step(None, "abc", 1, "changed")
    assert tasks.plan(None, "abc")["steps"][1]["text"] == "changed"
    tasks.remove_step(None, "abc", 0)
    assert len(tasks.plan(None, "abc")["steps"]) == 1
    assert tasks.remove_step(None, "abc", 0) is None and tasks.plan(None, "abc") is None
    tasks.add_step(None, "abc", "x")
    assert tasks.delete_plan(None, "abc") and not tasks.delete_plan(None, "abc")
    again = Tasks(tasks.path)
    tasks.add_step(None, "abc", "survives")
    assert Tasks(tasks.path).plan(None, "abc")["steps"][0]["text"] == "survives"
    del again


def test_custom_commands(tasks):
    with pytest.raises(ValueError):
        tasks.save_command(None, "help", "x", reserved=NAMES)
    with pytest.raises(ValueError):
        tasks.save_command(None, "two words", "x", reserved=NAMES)
    tasks.save_command(None, "recap", "Summarize: $ARGS")
    assert fill_command("Summarize: $ARGS", "this") == "Summarize: this"
    assert fill_command("Do it", "now") == "Do it\n\nnow"
    assert fill_command("Do it", "") == "Do it"
    assert "recap" not in tasks.commands_of("a" * 32), "commands are private to each person"
    assert tasks.remove_command(None, "/recap")


class Box:
    pass


def commands_for(tmp_path):
    from app.chats import ChatStore
    from app.prefs import Prefs
    said, sent = [], []
    ctx = Box()
    ctx.tasks = Tasks(tmp_path / "t.json")
    ctx.chats = ChatStore(tmp_path / "chats")
    ctx.prefs = Prefs(tmp_path / "prefs")
    ctx.agent = Box()
    ctx.agent.cancel = lambda actor=None: False

    async def edited(actor, chat):
        return None
    ctx.agent._plan_edit_applied = edited

    async def tell(actor, message):
        said.append(message)

    async def submit(text, actor):
        sent.append((text, actor))
    ctx.tell, ctx.submit = tell, submit
    return Commands(ctx), ctx, said, sent


def run(coroutine):
    return asyncio.run(coroutine)


def test_every_listed_command_can_run():
    for item in LIST:
        assert hasattr(Commands, f"cmd_{item['name']}"), item["name"]
        assert item["group"] and item["about"]
    assert {"goal", "clear", "continue", "steps", "command", "compact", "retry", "undo", "export", "image", "video", "blender", "train", "datasets", "ram", "qr"} <= NAMES


def test_goal_and_clear(tmp_path):
    commands, ctx, said, _ = commands_for(tmp_path)
    run(commands.run("/goal finish my website", None))
    chat = ctx.chats.book(None).index["active"]
    assert ctx.tasks.goal(None, chat) == "finish my website"
    ctx.chats.book(None).messages(chat).append({"role": "user", "content": "hello"})
    run(commands.run("/clear", None))
    assert ctx.chats.book(None).messages(chat) == [] and ctx.tasks.goal(None, chat) == ""
    assert any(m.get("type") == "chats" and m.get("history") == [] for m in said)


def test_own_command_goes_out_as_a_message_so_a_user_is_still_charged(tmp_path):
    commands, ctx, said, sent = commands_for(tmp_path)
    user = "b" * 32
    run(commands.run("/command add recap Summarize $ARGS please", user))
    run(commands.run("/recap my day", user))
    assert sent == [("Summarize my day please", user)]
    run(commands.run("/recap my day", "c" * 32))
    assert "no /recap" in said[-1]["text"], "another person doesn't get it"


def test_host_commands_are_refused_for_users(tmp_path):
    commands, ctx, said, sent = commands_for(tmp_path)
    for name in ("image a cat", "train", "ram low", "god on", "blender"):
        run(commands.run(f"/{name}", "b" * 32))
        assert "Only the host" in said[-1]["text"], name


def test_ai_command_goes_through_the_ai(tmp_path):
    commands, ctx, said, sent = commands_for(tmp_path)
    run(commands.run("/command ai fixit check my spelling", None))
    assert "save_command" in sent[0][0] and "/fixit" in sent[0][0]


def test_retry_and_undo(tmp_path):
    commands, ctx, said, sent = commands_for(tmp_path)
    book = ctx.chats.book(None)
    messages = book.messages()
    messages += [{"role": "user", "content": "first"}, {"role": "assistant", "content": "a"}, {"role": "user", "content": "second"}, {"role": "assistant", "content": "b"}]
    run(commands.run("/retry", None))
    assert sent == [("second", None)] and len(messages) == 2
    run(commands.run("/undo", None))
    assert messages == []


def test_tool_calls_count_as_tokens_written():
    from app.gateway import base
    seen = []
    stream = base.ReplyStream(lambda m: None)

    async def go():
        base.reply_stream.set(stream)
        old_counter, old_listener = base.token_counter, base.token_listener
        base.token_counter = seen.append

        async def heard(s):
            seen.append("told")
        base.token_listener = heard
        try:
            await base.count_tokens(json.dumps({"text": "x" * 400}))
        finally:
            base.token_counter, base.token_listener = old_counter, old_listener
    asyncio.run(go())
    assert stream.tokens > 50 and "told" in seen


def test_blender_tools_only_appear_when_the_request_is_about_blender():
    from app.blender import WANTED, BlenderLink
    from app.mcp_client import MCPManager, MCPServer
    manager = MCPManager()
    server = MCPServer({"name": "Blender", "command": "x", "when": WANTED.pattern, "short": True})
    server.tools = [{"name": "execute_blender_code", "description": "d" * 900}]
    manager.servers["Blender"] = server
    assert not manager.tool_specs(words="write a poem")
    specs = manager.tool_specs(words="make a cube in Blender")
    assert specs and len(specs[0]["description"]) <= 220
    assert BlenderLink.wanted("sculpt a head") and not BlenderLink.wanted("what's for dinner")
    assert not manager.tool_specs(only=set()), "users only get servers shared with them"


def test_training_rejects_bad_names_and_reads_rows(tmp_path):
    from app.train_worker import to_chat
    from app.training import Trainer, TrainingError, _clean_repo, _usable
    for bad in ("../../etc", "a b", "http://evil/x", ""):
        with pytest.raises(TrainingError):
            _clean_repo(bad)
    assert _clean_repo("squad") == "squad" and _clean_repo("org/name.v2") == "org/name.v2"
    assert to_chat({"instruction": "Add", "input": "1+1", "output": "2"})[0]["content"] == "Add\n\n1+1"
    assert to_chat({"question": "q", "answer": "a"})[1] == {"role": "assistant", "content": "a"}
    assert to_chat({"text": "only"}) is None
    assert _usable({"prompt": "a", "response": "b"}) and not _usable({"text": "x"})

    async def nothing(*a, **k):
        return None
    trainer = Trainer(tmp_path, tmp_path / "models", lambda: None, nothing, nothing)
    with pytest.raises(TrainingError):
        trainer.start("some/other-model", "x.jsonl", "n", 10)
    with pytest.raises(TrainingError):
        trainer.start("Qwen/Qwen2.5-1.5B-instruct", "../secret.jsonl", "n", 10)
    source = tmp_path / "mine.csv"
    source.write_text("question,answer\nhi,there\n", "utf-8")
    assert trainer.add_file(source, "mine.csv")["name"] == "mine"
    assert json.loads((tmp_path / "datasets" / "mine.jsonl").read_text("utf-8").splitlines()[0]) == {"question": "hi", "answer": "there"}


def test_blender_and_retrain_routes_answer(monkeypatch):
    """Every new page the app calls, through the real server code."""
    from fastapi.testclient import TestClient
    from app import main

    async def no_search(q):
        return [{"id": "a/b"}]

    async def no_tailscale():
        return ""
    monkeypatch.setattr(main.remote, "address", no_tailscale)
    monkeypatch.setattr(main.trainer, "search", no_search)
    monkeypatch.setenv("CW_PUBLIC_BASE", "http://192.168.0.9:8765")
    client = TestClient(main.app)
    assert "listening" in client.get("/api/blender/status").json()
    assert client.get("/api/retrain").json()["base_models"]
    assert client.get("/api/retrain/search?q=x").json() == [{"id": "a/b"}]
    assert client.post("/api/retrain/start", json={"base": "nope", "dataset": "x", "name": "n"}).status_code == 400
    assert "ready" in client.get("/api/media").json()
    links = client.get("/api/me/phone_links").json()["links"]
    assert [l["url"] for l in links] == ["http://192.168.0.9:8765/mobile", "http://192.168.0.9:8765/device/android.apk"] and "<svg" in links[0]["svg"]
    # A fixed size with no viewBox gets cut off, not shrunk, when the page sizes it to fit.
    head = links[0]["svg"].split(">", 1)[0]
    assert "viewBox" in head and "width=" not in head and "height=" not in head
    assert any(c["name"] == "goal" for c in client.get("/api/me/commands").json())
    assert client.post("/api/me/commands", json={"name": "help", "prompt": "x"}).status_code == 400
    made = client.post("/api/me/commands", json={"name": "routetest", "prompt": "x"})
    assert made.status_code == 200 and client.delete("/api/me/commands/routetest").status_code == 200

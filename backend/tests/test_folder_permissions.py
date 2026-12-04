"""The AI asks before it makes or deletes folders and files, on every computer control level below Full access."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent import Agent  # noqa: E402
from app.files import Files  # noqa: E402


class Overlay:
    def activate(self): pass
    def set_status(self, text): pass


def _agent(root: Path, mode: str, full_access: bool = False, answer: bool = True):
    agent = Agent.__new__(Agent)
    agent.files = Files([str(root)])
    agent.computer = type("C", (), {"overlay": Overlay()})()
    agent.asked = []

    async def approve(action, args, label, shot, danger=False):
        agent.asked.append(action)
        return answer

    async def nothing(*a, **k):
        return None
    agent._approve, agent._set_status, agent._telemetry = approve, nothing, nothing
    agent.__dict__["mode"] = mode
    agent.__dict__["full_access"] = full_access
    return agent


def _run(agent, action, **args):
    return asyncio.run(agent._execute_files({"action": action, **args}))[0]


def _patch(monkeypatch):
    # mode and full_access are properties on the real Agent: read them from the instance here
    monkeypatch.setattr(Agent, "mode", property(lambda self: self.__dict__["mode"]), raising=False)
    monkeypatch.setattr(Agent, "full_access", property(lambda self: self.__dict__["full_access"]), raising=False)


def test_making_a_folder_asks_first_and_a_no_stops_it(tmp_path, monkeypatch):
    _patch(monkeypatch)
    agent = _agent(tmp_path, "auto", answer=False)
    assert _run(agent, "make_dir", path="New folder")["ok"] is False
    assert agent.asked == ["files.make_dir"] and not (tmp_path / "New folder").exists()


def test_writing_into_a_new_folder_asks_but_into_an_existing_one_does_not(tmp_path, monkeypatch):
    _patch(monkeypatch)
    agent = _agent(tmp_path, "auto")
    assert _run(agent, "write_text", path="notes/a.txt", content="x")["ok"]
    assert agent.asked == ["files.write_text"]
    assert _run(agent, "write_text", path="notes/b.txt", content="y")["ok"]
    assert agent.asked == ["files.write_text"]  # the folder is there now


def test_deleting_asks_first(tmp_path, monkeypatch):
    _patch(monkeypatch)
    (tmp_path / "old").mkdir()
    agent = _agent(tmp_path, "auto", answer=False)
    assert _run(agent, "delete", path="old")["ok"] is False
    assert agent.asked == ["files.delete"] and (tmp_path / "old").exists()


def test_full_access_makes_folders_without_asking_but_still_asks_to_delete(tmp_path, monkeypatch):
    _patch(monkeypatch)
    agent = _agent(tmp_path, "auto", full_access=True)
    assert _run(agent, "make_dir", path="Projects")["ok"]
    assert agent.asked == [] and (tmp_path / "Projects").is_dir()
    assert _run(agent, "delete", path="Projects")["ok"]
    assert agent.asked == ["files.delete"]


def test_look_only_still_cannot_make_anything(tmp_path, monkeypatch):
    _patch(monkeypatch)
    agent = _agent(tmp_path, "look")
    assert _run(agent, "make_dir", path="Nope")["ok"] is False
    assert agent.asked == [] and not (tmp_path / "Nope").exists()

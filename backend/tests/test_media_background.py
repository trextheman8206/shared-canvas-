"""Pictures, videos and 3D models are made in the background so the chat carries on, and the chat model stays loaded
when there's room on the graphics card."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.media import Media  # noqa: E402


class Book:
    def __init__(self):
        self.saved, self.chat = [], []

    def messages(self, chat_id):
        return self.chat

    def save(self, chat_id):
        self.saved.append(chat_id)


def _agent(request, run):
    from app.agent import Agent
    agent = Agent.__new__(Agent)
    agent.current_request = request
    turn = {"attachments": [], "media_asked": True, "chat_id": "c1"}
    agent._turn_context = SimpleNamespace(get=lambda: turn)
    import contextvars
    agent._actor_context = contextvars.ContextVar("actor", default=None)
    sent = []

    class Hub:
        async def broadcast(self, message):
            sent.append(message)

    async def nothing(*a, **k):
        return None
    agent.hub, agent._set_status, agent._telemetry, agent._persona = Hub(), nothing, nothing, lambda: {}
    agent.on_files_changed = None
    agent._meta = lambda kind, name: {"via": name}
    book = Book()
    agent.chats = SimpleNamespace(book=lambda actor: book)
    agent.media = SimpleNamespace(run=run)
    return agent, turn, sent, book


def test_it_answers_at_once_and_the_picture_arrives_in_the_chat_later():
    gate = asyncio.Event()

    async def run(name, args, actor):
        await gate.wait()  # still painting
        return {"id": "p1", "name": "fox.png", "kind": "image", "size": 1}

    async def go():
        agent, turn, sent, book = _agent("make me a picture of a fox", run)
        started = await agent._execute_media("make_image", {"prompt": "a red fox in the snow"}, None)
        assert started["ok"] and started["started"] and not sent  # the turn goes on; nothing posted yet
        gate.set()
        await asyncio.gather(*agent._media_tasks)
        assert sent[-1]["attachments"][0]["id"] == "p1" and sent[-1]["chat_id"] == "c1"
        assert book.chat[-1]["attachments"][0]["id"] == "p1" and book.saved == ["c1"]  # saved with the chat it was asked in
    asyncio.run(go())


def test_a_chained_request_still_waits_for_the_result():
    async def run(name, args, actor):
        return {"id": "p1", "name": "fox.png", "kind": "image", "size": 1}
    agent, turn, sent, book = _agent("make a picture of a fox, then turn it into a video", run)
    done = asyncio.run(agent._execute_media("make_image", {"prompt": "a red fox in the snow"}, None))
    assert done["ok"] and done["file"]["id"] == "p1"  # its id is needed for the video


def test_a_failure_in_the_background_is_said_in_the_chat():
    async def run(name, args, actor):
        raise RuntimeError("the video model couldn't run")

    async def go():
        agent, turn, sent, book = _agent("make a video of a dog", run)
        await agent._execute_media("make_video", {"prompt": "a dog running on grass"}, None)
        await asyncio.gather(*agent._media_tasks)
        assert "couldn't make it" in sent[-1]["text"] and "attachments" not in sent[-1]
    asyncio.run(go())


def test_the_chat_model_stays_loaded_when_there_is_room(tmp_path):
    freed = []

    async def free():
        freed.append(1)
    media = Media(tmp_path, None, free)
    media.room_for = lambda need: need < 3_000_000_000
    asyncio.run(media._make_room(2_000_000_000))
    assert freed == [] and media.whole_card is False
    asyncio.run(media._make_room(5_000_000_000))
    assert freed == [1] and media.whole_card is True


def test_a_new_message_waits_for_the_card_while_a_job_has_all_of_it(tmp_path):
    media = Media(tmp_path, None, None)
    said = []

    async def go():
        await media._lock.acquire()
        media.whole_card = True

        async def say(text):
            said.append(text)
        waiting = asyncio.create_task(media.wait_for_card(say))
        await asyncio.sleep(0.05)
        assert not waiting.done() and said  # held, and told why
        media._lock.release()
        await asyncio.wait_for(waiting, 1)
    asyncio.run(go())

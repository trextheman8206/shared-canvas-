import json

import pytest

from tritmind.brains import ScriptedBrain
from tritmind.memory import MemoryStore
from tritmind.video import TranscriptSegment, VideoError, VideoLearner, VideoLesson, chunk_segments

TRANSCRIPT = [
    TranscriptSegment(0, 20, "Welcome! Today we learn Python list comprehensions."),
    TranscriptSegment(20, 60, "Write squares = [x * x for x in range(5)] and print it to get 0 1 4 9 16."),
    TranscriptSegment(60, 90, "A common pitfall: range stops before the end value, so range(5) gives 0 to 4."),
]


def video_brain():
    notes = {"concepts": ["List comprehension: build a list in one expression"], "tips": ["Prefer comprehensions for simple maps"],
             "pitfalls": ["range(n) stops before n"], "code": ["squares = [x * x for x in range(5)]\nprint(squares)"],
             "steps": ["write the comprehension", "print it"]}
    synth = {"title": "List comprehensions", "summary": "How to build lists in one line.",
             "takeaways": ["Comprehensions are concise", "range stops before the end"], "cheat_sheet": "[expr for x in it]"}
    quiz = [{"q": "What does range(5) produce?", "a": "0 to 4"}]
    return ScriptedBrain(
        default=json.dumps(notes),
        rules=[(r"questions", json.dumps(quiz)), (r"\"title\"|cheat_sheet|cheat sheet", json.dumps(synth))],
    )


class FakeSandbox:
    def __init__(self):
        self.ran = []

    def run_python(self, code, timeout=None, **kw):
        self.ran.append(code)
        return type("R", (), {"ok": True, "stdout": "[0, 1, 4, 9, 16]\n", "stderr": "", "returncode": 0, "timed_out": False,
                              "summary": lambda self, limit=4000: "exit code 0\n[0, 1, 4, 9, 16]"})()


class Lessons:
    def __init__(self):
        self.added = []

    def add_lesson(self, text, **kw):
        self.added.append(text)
        return type("L", (), {"id": f"les{len(self.added)}", "text": text})()


@pytest.mark.parametrize(
    "url, vid",
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ?t=42", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://m.youtube.com/watch?feature=share&v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/embed/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://example.com/video.mp4", None),
    ],
)
def test_youtube_id(url, vid):
    assert VideoLearner.youtube_id(url) == vid


def test_chunking_keeps_times():
    long = [TranscriptSegment(i * 10, i * 10 + 10, "word " * 120) for i in range(30)]
    chunks = chunk_segments(long, max_chars=2500)
    assert len(chunks) > 3 and all(isinstance(c, dict) for c in chunks)


def test_learn_from_transcript_stores_knowledge_lessons_and_skills(tmp_path):
    memory = MemoryStore(None)
    lessons = Lessons()
    sandbox = FakeSandbox()
    learner = VideoLearner(video_brain(), memory, bugbrain=lessons, sandbox=sandbox, workdir=str(tmp_path))
    lesson = learner.learn_from_transcript(TRANSCRIPT, source="https://youtu.be/dQw4w9WgXcQ", title="Comprehensions", focus="list comprehensions")
    assert isinstance(lesson, VideoLesson)
    assert lesson.summary and lesson.takeaways and lesson.quiz
    assert any("range" in p for p in lesson.pitfalls) and lessons.added
    assert sandbox.ran and any(s["verified"] == 1 for s in lesson.code_snippets)
    kinds = {memory.get(i).kind for i in lesson.memory_ids if memory.get(i)}
    assert "knowledge" in kinds and "skill" in kinds
    assert "List comprehensions" in lesson.report() or lesson.title in lesson.report()


def test_plain_text_transcript_and_frames_entry_point(tmp_path):
    memory = MemoryStore(None)
    learner = VideoLearner(video_brain(), memory, workdir=str(tmp_path))
    lesson = learner.learn_from_transcript("Python tip: use enumerate() instead of range(len(x)).", verify_code=False, quiz=False)
    assert lesson.summary
    Image = pytest.importorskip("PIL.Image")
    frame = Image.new("RGB", (32, 32), (10, 200, 10))
    seen = learner.learn_from_frames([frame], transcript="the presenter shows a green square", focus="colours")
    assert isinstance(seen, VideoLesson)


def test_blocked_youtube_gives_friendly_advice(tmp_path, monkeypatch):
    learner = VideoLearner(video_brain(), MemoryStore(None), workdir=str(tmp_path))

    def blocked(*a, **k):
        raise VideoError("YouTube is blocking requests from this server's IP address.", "upload the file instead", blocked=True)

    monkeypatch.setattr(learner, "get_transcript", blocked)
    monkeypatch.setattr(learner, "_get_transcript", blocked, raising=False)
    monkeypatch.setattr(learner, "_grab_frames", lambda *a, **k: [], raising=False)
    monkeypatch.setattr(learner, "extract_frames", lambda *a, **k: [], raising=False)
    with pytest.raises(VideoError) as info:
        learner.watch("https://www.youtube.com/watch?v=dQw4w9WgXcQ", max_frames=0)
    text = str(info.value).lower()
    assert "upload" in text or "cookies" in text or "transcript" in text

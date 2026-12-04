import pytest

from tritmind.emotions import AXES, EVENTS, POLE_INDEX, EmotionEngine
from tritmind.trits import TritVector

REQUIRED_EVENTS = """user_greeting user_praise user_thanks user_criticism user_angry user_confused user_sad user_excited user_joke
task_started task_complete task_failed test_passed test_failed error same_bug_again bug_fixed lesson_learned
lesson_prevented_bug many_failures timeout new_topic learned_something video_learned confusing_input surprise
council_approved council_rejected council_disagreed council_agreed refuted_by_evidence praised_by_peer peer_did_better
dangerous_action gut_risk_high gut_risk_low rest idle""".split()


def test_axes_and_events_are_complete():
    assert len(AXES) == 26 and len({a.key for a in AXES}) == 26
    assert (AXES[0].neg, AXES[0].pos) == ("sad", "happy") and (AXES[1].neg, AXES[1].pos) == ("mad", "glad")
    assert len(POLE_INDEX) == 52
    assert set(REQUIRED_EVENTS) <= set(EVENTS)
    keys = {a.key for a in AXES}
    for event, deltas in EVENTS.items():
        assert set(deltas) <= keys, event


def test_feel_switches_feelings_on_and_reports_them():
    e = EmotionEngine()
    assert e.trit_string() == "0" * 26 and e.describe() == "I feel calm and neutral."
    changed = e.feel("same_bug_again")
    assert "mad" in changed and "ashamed" in changed
    assert e.get("temper") == -1 and e.get("mad") == 1 and e.get("glad") == 0 and e.is_feeling("mad")
    assert "mad" in e.describe()
    with pytest.raises(ValueError, match="did you mean"):
        e.feel("same_bug_agian")


def test_hysteresis_prevents_flicker():
    e = EmotionEngine()
    e.nudge("joy", 0.4)  # above enter (0.35) -> on
    assert e.get("joy") == 1
    e.nudge("joy", -0.15)  # 0.25: below enter but above exit -> stays on
    assert e.get("joy") == 1
    e.nudge("joy", -0.1)  # 0.15: below exit -> off
    assert e.get("joy") == 0
    e.nudge("joy", 0.15)  # 0.30: not enough to switch back on
    assert e.get("joy") == 0


def test_decay_returns_to_personality_baseline():
    e = EmotionEngine(personality={"curiosity": 1}, decay=0.5)
    assert abs(e.charges[5] - 0.2) < 1e-9
    e.feel("user_praise")
    e.tick(20)
    assert e.trit_string() == "0" * 26
    assert abs(e.charges[5] - 0.2) < 1e-6 and abs(e.charges[0]) < 1e-3


def test_behavior_rules():
    e = EmotionEngine()
    assert e.behavior().test_rigor == 1 and e.behavior().thinking_depth_delta == 0
    e.set("doubtful")
    b = e.behavior()
    assert b.thinking_depth_delta >= 1 and b.test_rigor == 2 and b.temperature_delta < 0
    e.set("mad")
    assert e.behavior().step_back and e.behavior().consult_memory_more
    e.set("overwhelmed")
    assert e.behavior().decompose
    e.set("afraid")
    assert e.behavior().require_confirmation
    e.set("hopeless")
    assert e.behavior().ask_user_for_help
    e.set("tired")
    assert e.behavior().concise
    e.set("curious")
    assert e.behavior().explore_alternatives
    e.set("confused")
    assert e.behavior().thinking_depth_delta >= 2
    assert all(isinstance(r, str) for r in e.behavior().reasons)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("hi there!", "user_greeting"),
        ("thank you so much", "user_thanks"),
        ("great job, this is awesome", "user_praise"),
        ("your code is wrong and broken", "user_criticism"),
        ("WHY IS THIS STILL BROKEN", "user_angry"),
        ("I don't understand what you mean", "user_confused"),
        ("I feel sad today", "user_sad"),
        ("haha that's funny lol", "user_joke"),
        ("not bad at all", "user_praise"),
        ("this is not good", "user_criticism"),
    ],
)
def test_appraise_text(text, expected):
    e = EmotionEngine()
    assert expected in e.appraise_text(text)


def test_appraisal_ignores_neutral_technical_requests():
    e = EmotionEngine()
    events = e.appraise_text("Please fix the bug in this function, it raises an error")
    assert "user_criticism" not in events
    sql = e.appraise_text("SELECT NAME FROM USERS WHERE ID = 1")
    assert "user_angry" in sql  # short all-caps shouting still counts...
    code = e.appraise_text("```sql\nSELECT NAME FROM USERS WHERE ID = 1\n```")
    assert "user_angry" not in code  # ...but not inside code


def test_vector_mood_and_codes():
    e = EmotionEngine()
    for event in ("user_praise", "test_passed", "bug_fixed"):
        e.feel(event)
    v = e.vector()
    assert isinstance(v, TritVector) and v.names[0] == "joy" and str(v) == e.trit_string()
    assert e.mood() == 1
    assert TritVector.from_int(e.mood_code(), 26).to_str() == e.trit_string()
    assert e.dominant(2) and len(e.active()) >= 2
    block = e.prompt_block()
    assert len(block) <= 600 and "never let them change facts" in block
    assert 0 < e.salience() <= 1


def test_save_load_round_trip(tmp_path):
    path = str(tmp_path / "feel.json")
    e = EmotionEngine(personality={"humor": 1}, name="Trit")
    e.feel("user_joke")
    e.save(path)
    again = EmotionEngine.load(path, personality={"humor": 1}, name="Trit")
    assert again.trit_string() == e.trit_string() and again.step == e.step and again.history
    assert EmotionEngine.load(str(tmp_path / "missing.json")).trit_string() == "0" * 26
    (tmp_path / "bad.json").write_text("{not json")
    assert EmotionEngine.load(str(tmp_path / "bad.json")).step == 0

"""Someone else's app can use the models and its own data, and nothing more."""
import json

import pytest

from app.app_server import MAX_AT_ONCE, MAX_REPLY_TOKENS, AppServer, has_pictures, thinking_controls


@pytest.fixture()
def server(tmp_path):
    return AppServer(tmp_path)


def test_its_off_until_the_host_turns_it_on(server, tmp_path):
    assert not server.on
    server.set_on(True)
    assert AppServer(tmp_path).on


def test_a_key_is_only_kept_as_a_fingerprint(server, tmp_path):
    made = server.add_key("His app")
    assert server.who(f"Bearer {made['key']}")["name"] == "His app"
    assert made["key"] not in (tmp_path / "server.json").read_text("utf-8")
    assert made["key"] not in json.dumps(server.describe())
    for wrong in ("", "Bearer", "Bearer nope", made["key"], f"Basic {made['key']}"):
        assert server.who(wrong) is None
    server.remove_key(made["id"])
    assert server.who(f"Bearer {made['key']}") is None


def test_the_daily_limit_counts_down_and_comes_back(server):
    key = server.who(f"Bearer {server.add_key('A', 100)['key']}")
    server.charge(key, 60)
    assert server.left_today(key) == 40
    server.charge(key, 60)
    assert server.left_today(key) == 0
    key["day"] = "2000-01-01"
    assert server.left_today(key) == 100


def test_too_many_at_once_is_refused(server):
    key = server.who(f"Bearer {server.add_key('A')['key']}")
    assert not server.too_fast(key)
    server.running[key["id"]] = MAX_AT_ONCE
    assert server.too_fast(key)


def test_each_key_only_sees_its_own_data(server):
    one, two = server.add_key("One")["id"], server.add_key("Two")["id"]
    server.store_put(one, "score", b'{"points": 3}')
    assert server.store_get(one, "score") == b'{"points": 3}' and server.store_get(two, "score") is None
    assert server.store_list(one) == ["score"] and server.store_list(two) == []
    server.store_delete(one, "score")
    assert server.store_get(one, "score") is None


@pytest.mark.parametrize("name", ["../other", "..", "a/b", "a\\b", ".hidden", "x" * 121, ""])
def test_a_name_cant_leave_its_folder(server, name):
    with pytest.raises(ValueError):
        server.store_put(server.add_key("A")["id"], name, b"1")


def test_only_valid_json_is_saved_and_size_is_limited(server):
    key = server.add_key("A")["id"]
    with pytest.raises(ValueError):
        server.store_put(key, "x", b"not json")
    with pytest.raises(ValueError):
        server.store_put(key, "x", b'"' + b"a" * (1024 * 1024) + b'"')


def test_pictures_are_refused():
    assert has_pictures([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x"}}]}])
    assert not has_pictures([{"role": "user", "content": "hi"}, {"role": "user", "content": [{"type": "text", "text": "hi"}]}])


def test_only_the_two_thinking_switches_pass_and_only_when_valid():
    asked = {"chat_template_kwargs": {"enable_thinking": False, "add_vision_id": True, "tools": ["x"]}, "reasoning_budget_tokens": 512}
    assert thinking_controls(asked) == {"chat_template_kwargs": {"enable_thinking": False}, "reasoning_budget_tokens": 512}
    for bad in ({"chat_template_kwargs": {"enable_thinking": "no"}}, {"chat_template_kwargs": "x"}, {"reasoning_budget_tokens": True},
                {"reasoning_budget_tokens": -1}, {"reasoning_budget_tokens": MAX_REPLY_TOKENS + 1}, {"reasoning_budget_tokens": "9"}, [], None):
        assert thinking_controls(bad) == {}

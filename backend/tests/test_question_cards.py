import pytest

from app.questions import MAX_OPTIONS, clean_options, needs_website_brief, read_suggestion
from app.tasks import earlier_request


@pytest.mark.parametrize("prompt", ["Make me a website. And make it in HTML.", "Could you build a simple website?",
                                     "Create a basic HTML page for me"])
def test_website_with_no_brief_needs_a_question(prompt):
    assert needs_website_brief(prompt)


@pytest.mark.parametrize("prompt", ["Make a website for my bakery in HTML", "Find me a website", "Fix my website",
                                     "Create an HTML page with a list of hiking trails", "What is a website?"])
def test_specific_or_unrelated_website_requests_keep_the_direct_path(prompt):
    assert not needs_website_brief(prompt)


def test_question_options_keep_order_and_skip_duplicates_or_bad_items():
    assert clean_options([None, 5, " Portfolio ", "portfolio"]) == []
    options = clean_options([" Portfolio ", {"label": "PORTFOLIO"}, {}, *[f"Option {i}" for i in range(12)]])
    assert [o["label"] for o in options] == ["Portfolio", *[f"Option {i}" for i in range(MAX_OPTIONS - 1)]]
    assert read_suggestion('```json\n{"question":"For whom?","options":["Personal","Business"]}\n```')[0] == "For whom?"
    assert read_suggestion('{"question": ["missing text"], "options": []}') == ("", [])


def test_continue_keeps_the_original_request_and_its_clarifications():
    request = "Build a website in HTML."
    history = [{"role": "user", "content": request},
               {"role": "assistant", "content": "What for?"},
               {"role": "user", "content": "A photography portfolio", "clarification": "What for?"},
               {"role": "user", "content": "continue"}]
    assert earlier_request(history) == f"{request}\n\nQuestion: What for?\nUser's answer: A photography portfolio"

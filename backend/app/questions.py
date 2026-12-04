"""Clarification cards and the default question for a website with no brief."""
from __future__ import annotations

import json
import re

MAX_OPTIONS = 8
MAX_ANSWER = 2000
MAX_QUESTION = 1000

ASK_USER_TOOL = {
    "name": "ask_user",
    "description": "Pause for one necessary clarification, with clickable choices and a custom answer. "
                   "Use it when the user's answer would change the work. Ask before acting and only if the "
                   "answer is missing. Use the app's dedicated controls for approvals.",
    "parameters": {
        "type": "object",
        "properties": {
            "question": {"type": "string"},
            "options": {
                "type": "array", "minItems": 2, "maxItems": MAX_OPTIONS,
                "items": {"type": "object", "properties": {
                    "label": {"type": "string"}, "description": {"type": "string"},
                }, "required": ["label"]},
                "description": "Distinct useful answers in display order. Omit for an open-ended question.",
            },
        },
        "required": ["question"],
    },
}

QUESTION_GUIDANCE = ("\nIf a missing preference would substantially change the result, call ask_user with one short "
                     "question and 2 to 8 useful choices when there are clear alternatives. Wait for the person. "
                     "When the request gives enough detail, proceed.")

WEBSITE_QUESTION = "What should the website be for?"
WEBSITE_OPTIONS = (
    {"label": "Business or service", "description": "Introduce a business and help visitors get in touch."},
    {"label": "Personal portfolio", "description": "Show your projects, skills, and contact details."},
    {"label": "Product landing page", "description": "Explain a product and give visitors a clear next step."},
    {"label": "Blog or news site", "description": "Publish articles or updates."},
    {"label": "Event page", "description": "Share the date, venue, and event details."},
)
WEBSITE_BRIEF = re.compile(
    r"(?:(?:can|could|would) you )?(?:please )?(?:make|build|create|generate|write|design) "
    r"(?:me )?(?:(?:a|an) )?(?:simple |basic |static )?(?:(?:html )?web ?(?:site|page)|html page)"
    r"(?: (?:and )?(?:(?:make|write|build) it )?(?:in|with|using) (?:plain )?html(?: (?:and )?css)?)?"
    r"(?: (?:for me|please))?", re.I,
)


def needs_website_brief(text: str) -> bool:
    """Only step in automatically when the request supplies no purpose or design detail."""
    return bool(WEBSITE_BRIEF.fullmatch(" ".join(re.sub(r"[.!?,]", " ", text).split())))


def clean_options(value) -> list[dict[str, str]]:
    if not isinstance(value, (list, tuple)):
        return []
    options: list[dict[str, str]] = []
    seen = set()
    for item in value:
        if isinstance(item, str):
            item = {"label": item}
        if not isinstance(item, dict) or not isinstance(item.get("label"), str):
            continue
        label = " ".join(item["label"].split())[:120]
        if not label or label.casefold() in seen:
            continue
        description = item.get("description")
        options.append({"label": label, "description": " ".join(description.split())[:220] if isinstance(description, str) else ""})
        seen.add(label.casefold())
        if len(options) == MAX_OPTIONS:
            break
    return options if len(options) >= 2 else []


def read_suggestion(text: str) -> tuple[str, list[dict[str, str]]]:
    text = text.strip()
    if text.startswith("```"):
        text = text.partition("\n")[2].removesuffix("```").strip()
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return "", []
    if not isinstance(data, dict) or not isinstance(data.get("question"), str):
        return "", []
    return data["question"].strip()[:MAX_QUESTION], clean_options(data.get("options"))
